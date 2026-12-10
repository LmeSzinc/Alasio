import os
from collections import deque

import msgspec

from alasio.backport import removesuffix
from alasio.ext import env
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.ext.path.atomic import atomic_read_stat, file_write
from alasio.git.attr.attr import GitAttributes
from alasio.git.eol import eol_convert_checkout, eol_is_text
from alasio.git.file.gitobject import GitObjectManager
from alasio.git.stage.hashobj import blob_hash


class FileEntry(msgspec.Struct):
    sha1: str
    mode: bytes
    path: str


class GitReset(GitObjectManager):
    def list_files(self, sha1):
        """
        List all files under the tree of given sha1

        Two directories with the same content share one tree object: a file is
        listed under every directory that reaches its tree (its path is the
        branch it is reached through). Submodules are skipped, they hold files
        of another repo.

        Args:
            sha1 (str): commit sha1, or tree sha1, or tag sha1

        Returns:
            dict[str, FileEntry]:
        """
        # list of (tree sha1, directory path) to iterate
        # A tree object is the content of a directory: two directories that hold
        # the same entries are the very same tree object, so a tree carries no
        # directory path of its own. The path of a tree is the one of the branch
        # it is reached through, and a tree shared by several directories is
        # visited once per directory, like git lists it. The root tree, or the
        # tree passed in, has no directory path.
        cat = self.cat
        queue = deque([(sha1, '')])

        # key: file path, value: FileEntry
        # The path of a file is unique and the records are needed in walk order,
        # so the dict is built on the fly: the walk collects no intermediate
        # list (an earlier version appended (path, entry) tuples and built the
        # records in a second pass, which cost more than the walk itself). The
        # key is the path, not the sha1, so the files that share a blob (e.g.
        # the many empty __init__.py) keep one record each.
        dict_entry = {}

        while 1:
            new_queue = deque()
            append_dir = new_queue.append
            # iter tree objects
            for sha, prefix in queue:
                obj = cat(sha)
                typ = obj.type
                # tree
                if typ == 2:
                    # hoisted out of the entry loop, one join per directory
                    prefix_join = prefix + '/' if prefix else ''
                    for entry in obj.decoded:
                        mode = entry.mode
                        # directory
                        if mode == b'40000':
                            append_dir((entry.sha1, prefix_join + entry.name))
                        # submodule
                        elif mode == b'160000':
                            # a gitlink is a commit of another repo, it can't be
                            # looked into and is not a file of this repo
                            continue
                        # file
                        else:
                            file_path = prefix_join + entry.name
                            # positional: the fields are sha1 / mode / path, this
                            # is the hot loop of the walk
                            dict_entry[file_path] = FileEntry(entry.sha1, mode, file_path)
                    continue
                # commit
                if typ == 1:
                    commit = obj.decoded
                    new_queue.append((commit.tree, prefix))
                    continue
                # tag
                if typ == 4:
                    tag = obj.decoded
                    new_queue.append((tag.object, prefix))
                    continue
                # file
                if typ == 3:
                    raise ValueError('Object is a file, cannot iter files in it')
            # End, no more tree to iter
            queue = new_queue
            if not queue:
                break

        return dict_entry

    def get_file(self, sha1, filepath):
        """
        Get a single FileEntry by filepath from the given commit/tree/tag sha1.
        Only traverses the specific path, avoiding full tree enumeration.

        Args:
            sha1 (str): commit sha1, or tree sha1, or tag sha1
            filepath (str): file path relative to repo root, e.g. 'alasio/git/stage/gitreset.py'

        Returns:
            FileEntry | None: FileEntry if found, None otherwise
        """
        # Resolve commit/tag to tree sha1
        while 1:
            obj = self.cat(sha1)
            typ = obj.type
            if typ == 1:
                # commit -> tree
                sha1 = obj.decoded.tree
            elif typ == 4:
                # tag -> object
                sha1 = obj.decoded.object
            else:
                break

        # Now sha1 should be a tree sha1 (type 2)
        if typ == 3:
            raise ValueError('Object is a file, cannot get file in it')
        if typ != 2:
            return None

        parts = filepath.split('/')
        if not parts:
            return None

        # Walk down the tree hierarchy along the specific path
        for idx, name in enumerate(parts):
            obj = self.cat(sha1)
            if obj.type != 2:
                return None
            tree = obj.decoded

            # Find the entry matching the current path component
            found = None
            for entry in tree:
                if entry.name == name:
                    found = entry
                    break

            if found is None:
                return None

            is_last = idx == len(parts) - 1

            if is_last:
                # We reached the target file
                if found.mode in (b'40000', b'160000'):
                    # path points to a directory or submodule, not a file
                    return None
                return FileEntry(sha1=found.sha1, mode=found.mode, path=filepath)

            # Not the last component, must be a directory to continue
            if found.mode != b'40000':
                # Not a directory, can't descend
                return None
            sha1 = found.sha1

        # Should not reach here
        return None

    def compare_commit(self, old, new):
        """
        Compare two commits and return added, modified, and deleted files.

        Walks the commit trees side-by-side to find differences.
        A file is considered modified when it exists in both commits but
        has a different sha1 or mode.  Renamed files are detected as a
        deletion at the old path plus an addition at the new path.

        Args:
            old (str): Old commit sha1 (or tree / tag sha1).
            new (str): New commit sha1 (or tree / tag sha1).

        Returns:
            tuple[dict[str, FileEntry], dict[str, FileEntry], dict[str, FileEntry]]:
                (added, modified, deleted).
        """
        # Resolve commit/tag to tree sha1
        def _resolve_tree(sha1):
            while True:
                obj = self.cat(sha1)
                if obj.type == 1:  # commit
                    sha1 = obj.decoded.tree
                elif obj.type == 4:  # tag
                    sha1 = obj.decoded.object
                else:
                    return sha1

        old_tree = _resolve_tree(old)
        new_tree = _resolve_tree(new)
        added, modified, deleted = self._compare_trees(old_tree, new_tree, '')
        return added, modified, deleted

    def _compare_trees(self, old_tree_sha1, new_tree_sha1, prefix):
        """
        Recursively compare two git tree objects.

        Args:
            old_tree_sha1 (str | None): Old tree sha1, or None when the
                entire tree is absent (all entries are additions).
            new_tree_sha1 (str | None): New tree sha1, or None when the
                entire tree is absent (all entries are deletions).
            prefix (str): Path prefix accumulated from parent trees.

        Returns:
            tuple[dict[str, FileEntry], dict[str, FileEntry], dict[str, FileEntry]]:
                (added, modified, deleted).
        """
        added = {}
        modified = {}
        deleted = {}

        old_entries = {}
        new_entries = {}
        all_names = set()

        if old_tree_sha1 is not None:
            for entry in self.cat(old_tree_sha1).decoded:
                old_entries[entry.name] = entry
                all_names.add(entry.name)

        if new_tree_sha1 is not None:
            for entry in self.cat(new_tree_sha1).decoded:
                new_entries[entry.name] = entry
                all_names.add(entry.name)

        for name in all_names:
            path = f'{prefix}/{name}' if prefix else name
            old_entry = old_entries.get(name)
            new_entry = new_entries.get(name)

            if old_entry is None:
                # Entry exists only in the new tree → added
                if new_entry.mode == b'40000':
                    sub_added, _, _ = self._compare_trees(new_entry.sha1, None, path)
                    added.update(sub_added)
                else:
                    added[path] = FileEntry(sha1=new_entry.sha1, mode=new_entry.mode, path=path)

            elif new_entry is None:
                # Entry exists only in the old tree → deleted
                if old_entry.mode == b'40000':
                    _, _, sub_deleted = self._compare_trees(old_entry.sha1, None, path)
                    deleted.update(sub_deleted)
                else:
                    deleted[path] = FileEntry(sha1=old_entry.sha1, mode=old_entry.mode, path=path)

            elif old_entry.mode == b'40000' and new_entry.mode == b'40000':
                # Both are directories
                if old_entry.sha1 == new_entry.sha1:
                    # Entire subtree unchanged
                    continue
                sub_added, sub_modified, sub_deleted = self._compare_trees(
                    old_entry.sha1, new_entry.sha1, path,
                )
                added.update(sub_added)
                modified.update(sub_modified)
                deleted.update(sub_deleted)

            elif old_entry.mode == b'40000' and new_entry.mode != b'40000':
                # Directory became a file / submodule / symlink:
                # all old directory contents are deleted, the new entry is added.
                _, _, sub_deleted = self._compare_trees(old_entry.sha1, None, path)
                deleted.update(sub_deleted)
                added[path] = FileEntry(sha1=new_entry.sha1, mode=new_entry.mode, path=path)

            elif old_entry.mode != b'40000' and new_entry.mode == b'40000':
                # File / submodule / symlink became a directory:
                # the old entry is deleted, all new directory contents are added.
                deleted[path] = FileEntry(sha1=old_entry.sha1, mode=old_entry.mode, path=path)
                sub_added, _, _ = self._compare_trees(None, new_entry.sha1, path)
                added.update(sub_added)

            elif old_entry.sha1 != new_entry.sha1 or old_entry.mode != new_entry.mode:
                # Both are non-directories but differ in content or mode → modified
                modified[path] = FileEntry(sha1=new_entry.sha1, mode=new_entry.mode, path=path)

            # else: both are non-directories and identical → skip

        return added, modified, deleted

    def version_attrs(self, dict_file):
        """
        Rule engine of a version, built from the .gitattributes files of it

        The builtin .gitattributes of the library is the base of the rules and
        the files of the version override it: the same rules a pack export
        resolves the eol of a record with, so a tree this class writes matches
        the working tree a pack decodes to.

        Args:
            dict_file (dict[str, FileEntry]): Files of the version

        Returns:
            GitAttributes:
        """
        attr = GitAttributes()
        for path, entry in dict_file.items():
            if path == '.gitattributes':
                root = ''
            elif path.endswith('/.gitattributes'):
                # "src/.gitattributes" holds the rules of "src/"
                root = removesuffix(path, '.gitattributes')
            else:
                continue
            attr.register(root=root, content=self.cat(entry.sha1).decoded)
        return attr

    def resolve_attrs(self, dict_file):
        """
        Resolve the attributes of every file of a version

        Args:
            dict_file (dict[str, FileEntry]): Files of the version

        Returns:
            dict[str, dict[str, str]]: {file path: attributes}, see
                parse_gitattributes_line()
        """
        attr = self.version_attrs(dict_file)
        # the keys of dict_file are the paths of the version, already unique
        return {file.path: file.attrs_dict for file in attr.apply_files(dict_file)}

    @staticmethod
    def _reset_task_iter(dict_file):
        """
        Split dict_file by every 50 files.
        50 is the magic number, ALAS has average file size 23.6KB and SRC is 22.8KB,
        so 50 files are about 1MB for each task to read.

        Args:
            dict_file (dict[str, FileEntry]): files that need validate

        Yields:
            ict[str, FileEntry]:
        """
        count = 0
        dict_task = {}
        for path, file in dict_file.items():
            dict_task[path] = file
            count += 1
            if count >= 50:
                yield dict_task
                dict_task = {}
                count = 0

        if dict_task:
            yield dict_task

    def _is_file_current(self, file, attrs, data):
        """
        Check a working tree file holds the file of the version

        The check converts nothing it does not need: a file the version does
        not check out with CRLF is written as the blob, so its content is
        hashed as it is; a file that holds no CR at all cannot be in the CRLF
        form, so a lone LF of it is stale without a hash. The blob is read only
        where the content itself has to be compared.

        A file the check rejects is compared with the content the reset writes
        before it is written: that is the only exact test for a blob git itself
        did not normalize (a CRLF committed under a text rule, a lone CR of the
        content), and without it the reset would write the very bytes such a
        file already holds on every run.

        Args:
            file (FileEntry): File of the version
            attrs (dict[str, str]): Attributes of it, see resolve_attrs()
            data (bytes): Content of the working tree file

        Returns:
            bool: True if the working tree file is the file of the version
        """
        if file.mode == b'120000':
            # a symbolic link is checked out as its target, byte for byte: the
            # line ending rules of a text file apply to no link (the content is
            # a plain file only where the platform checks no link out)
            return blob_hash(data) == file.sha1
        if attrs.get('eol') != 'crlf' or not eol_is_text(attrs, data):
            # the reset writes the blob as it is: a file in the other line
            # ending is replaced by it, so only the blob itself is current
            return blob_hash(data) == file.sha1
        if b'\r' not in data:
            # no CRLF pair, so the LF form of the content is the content: a
            # lone LF is the LF form, which the CRLF rule replaces, and a
            # content without a line ending is written as it is
            if b'\n' in data:
                return False
            return blob_hash(data) == file.sha1
        blob = data.replace(b'\r\n', b'\n')
        if blob_hash(blob) != file.sha1:
            # the blob may be the unnormalized content itself, see above
            return self._is_file_written(file, attrs, data)
        # every LF of the file has to be the LF of a CRLF: the LF form of a
        # clean CRLF file has lost exactly one byte per line
        return data.count(b'\n') == len(data) - len(blob)

    def _is_file_written(self, file, attrs, data):
        """
        Check a local content is the content the reset writes

        Args:
            file (FileEntry): File of the version
            attrs (dict[str, str]): Attributes of it, see resolve_attrs()
            data (bytes): Content of the working tree file

        Returns:
            bool: True if the reset would write the very bytes of the file
        """
        obj = self.cat(file.sha1)
        if obj.type != 3:
            # This shouldn't happen
            return False
        return data == eol_convert_checkout(attrs, obj.decoded)

    @staticmethod
    def _is_file_mode_current(file, mode):
        """
        Check whether the local mode of a file is the mode of the version

        Git records no permission bits but the executable one: a 100755 file
        has to carry the exec bits, a 100644 file none. The rule is the one the
        pack module compares a working tree file with (JobBase._mode_matches),
        so a tree this class writes carries the modes a pack unpack writes.
        Windows determines executability by the file extension and cannot set
        the exec bits, the mode always matches there.

        Args:
            file (FileEntry): File of the version
            mode (int): st_mode of the working tree file, None when the file
                does not exist and the reset writes it

        Returns:
            bool: True if the local mode is the mode of the version
        """
        if not env.POSIX:
            return True
        if mode is None:
            # a file created by file_write() has no exec bit
            return file.mode != b'100755'
        if file.mode == b'100755':
            return mode & 0o111 == 0o111
        return mode & 0o111 == 0

    @staticmethod
    def _read_symlink(filepath):
        """
        Read the target of a symbolic link, without following it

        Args:
            filepath (str): Path to read

        Returns:
            str | None: Target of the link, None when the path is not a
                symbolic link (a missing path or a file of another kind)
        """
        try:
            return os.readlink(filepath)
        except OSError:
            # FileNotFoundError names a missing path, OSError(EINVAL) a path
            # of another kind: the caller reads the path as a plain file
            return None

    @staticmethod
    def _write_symlink(filepath, target):
        """
        Replace a path with a symbolic link of the given target

        The path is unlinked first, a file or a link of another target in the
        way is replaced and a missing path is no error. The parent folder is
        created when it is missing, like file_write() does for a file.

        Args:
            filepath (str): Path of the link
            target (bytes): Target of the link, the blob of the version
        """
        try:
            os.unlink(filepath)
        except FileNotFoundError:
            # a missing path, or a missing parent folder
            pass
        target = os.fsdecode(target)
        try:
            os.symlink(target, filepath)
        except FileNotFoundError:
            # only a missing parent folder makes symlink() fail this way
            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            os.symlink(target, filepath)

    def _reset_task_validate_files(self, dict_file, dict_attrs, target=None):
        """
        Args:
            dict_file (dict[str, FileEntry]): files that need validate
            dict_attrs (dict[str, dict[str, str]]): attributes of every file,
                see resolve_attrs()
            target (str, optional): Folder the tree is written into. Defaults
                to None, the folder of the repo

        Returns:
            dict[str, FileEntry]: files whose content reset, keyed by file
                path: a file that holds the content of the version and only
                needs its mode fixed is not written and not returned
        """
        root = self.path if target is None else target
        # validate files
        # need_reset is keyed by the file path: one blob can be the content of
        # several paths (the empty __init__.py of every folder for example),
        # every path needs its own write, so the sha1 is not a key
        need_reset = {}
        # a file whose content is current and whose mode is not needs one
        # chmod, never a write of the content it already holds
        need_chmod = {}
        # st_mode of every file that exists, read with its content in one open
        local_modes = {}
        for path, file in dict_file.items():
            filepath = f'{root}/{file.path}'
            if file.mode == b'120000':
                link_target = self._read_symlink(filepath)
                if link_target is not None:
                    if blob_hash(os.fsencode(link_target)) == file.sha1:
                        # the link already holds the target of the version
                        continue
                    # a link of another target is stale, whatever the
                    # platform writes
                    need_reset[path] = file
                    continue
                if env.POSIX:
                    # POSIX checks the file out as a symbolic link: a path
                    # that is not a link is not the file of the version
                    need_reset[path] = file
                    continue
                # Windows without a link: git writes the target to a plain
                # file (core.symlinks=false), the content is checked below
            try:
                data, mode = atomic_read_stat(filepath)
            except FileNotFoundError:
                # need to write new file
                need_reset[path] = file
                continue
            local_modes[path] = mode
            if not self._is_file_current(file, dict_attrs[path], data):
                # need to reset file
                need_reset[path] = file
            elif file.mode != b'120000' and not self._is_file_mode_current(file, mode):
                # the content is current, only the mode is not
                need_chmod[path] = file

        # write files
        for path, file in need_reset.items():
            filepath = f'{root}/{file.path}'
            # the content of the target version, not of the local file
            obj = self.cat(file.sha1)
            if obj.type != 3:
                # This shouldn't happen
                continue
            if file.mode == b'120000':
                if env.POSIX:
                    self._write_symlink(filepath, obj.decoded)
                else:
                    # git checks a symlink out as a plain file on Windows
                    # (core.symlinks=false), the target is its content
                    try:
                        os.unlink(filepath)
                    except FileNotFoundError:
                        pass
                    file_write(filepath, obj.decoded)
                continue
            # write, no need to be atomic
            file_write(filepath, eol_convert_checkout(dict_attrs[path], obj.decoded))
            # file_write() keeps the mode of an existing file and creates a
            # new one without an exec bit: fix the mode after the write
            if not self._is_file_mode_current(file, local_modes.get(path)):
                os.chmod(filepath, 0o755 if file.mode == b'100755' else 0o644)

        # fix modes only, the content of these files is already current
        for path, file in need_chmod.items():
            os.chmod(f'{root}/{file.path}', 0o755 if file.mode == b'100755' else 0o644)

        return need_reset

    def reset_validate_files(self, dict_file, target=None):
        """
        Validate local files by given `dict_file`

        Args:
            dict_file (dict[str, FileEntry]): files that need validate
            target (str, optional): Folder the tree is written into. Defaults
                to None, the folder of the repo
        """
        tasks = list(self._reset_task_iter(dict_file))
        if not tasks:
            return
        # the attributes of the version decide the line ending a checkout
        # writes and the form the local content is hashed in
        dict_attrs = self.resolve_attrs(dict_file)
        if len(tasks) == 1:
            self._reset_task_validate_files(tasks[0], dict_attrs, target)
        else:
            with THREAD_POOL.wait_jobs() as pool:
                for task in tasks:
                    pool.start_thread_soon(self._reset_task_validate_files, task, dict_attrs, target)

    def git_reset_hard(self, sha1, target=None):
        """
        Equivalent to `git reset --hard {sha1}`

        Args:
            sha1 (str): commit sha1, or tree sha1, or tag sha1
            target (str, optional): Folder the tree is written into. Defaults
                to None, the folder of the working tree of the repo. A caller
                that exports a version into another folder passes it: the
                objects are still read from this repo, and the folder does not
                have to be a repo of its own
        """
        self.read_lazy()
        dict_file = self.list_files(sha1)
        self.reset_validate_files(dict_file, target=target)
