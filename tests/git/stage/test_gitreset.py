import os
from types import SimpleNamespace

import pytest

from alasio.ext import env
from alasio.git.obj.objtree import EntryObject
from alasio.git.repo import GitRepo
from alasio.git.stage import gitreset as gitreset_module
from alasio.git.stage.gitreset import FileEntry, GitReset
from alasio.git.stage.hashobj import blob_hash
from alasio.testing.filesystem import fs  # noqa: F401

# the builtin .gitattributes of the library, copied into the fake filesystem by
# the tests that resolve attributes: the rules of a file start with it
BUILTIN_GITATTRIBUTES = env.ALASIO_ROOT.joinpath('.gitattributes').atomic_read_bytes()

# ── Test data: commit sha1s from the alasio repository itself ────────────

HEAD_SHA = 'a9bdf4080475ac7e9f314df1fb2ba1262216c512'

# Case 1: add + modify + delete
# Commit c7ba305 "Add: FutureMixin"
#   M	alasio/config/_index/config_generated.py
#   M	alasio/config/_index/nav.order.yaml
#   D	alasio/config/alasio/alasio.tasks.yaml
#   M	alasio/config/alasio/alasio_model.py
#   M	alasio/config/alasio/group_export.py
#   A	alasio/config/alasio/mixin.args.yaml
#   A	alasio/config/alasio/mixin_model.py
#   M	alasio/config_dev/gen/gen_config.py
#   M	alasio/config_dev/gen/gen_config_generated.py
C1_OLD = '092962003d5817e45c33356d7cb4266587af331a'
C1_NEW = 'c7ba305125bd9f80c2d8b9aab29afa0ed12c33df'

# Case 2: file move (rename) only
# Commit b500bbf "Fix: Typo suppress"
#   M	alasio/assets_dev/extract_alas.py
#   M	alasio/assets_dev/extract_src.py
#   R100	alasio/ext/backport/subpress.py	alasio/ext/backport/suppress.py
#   R099	tests/ext/backport/test_subpress.py	tests/ext/backport/test_suppress.py
# Both renames are detected as delete + add in tree comparison.
C2_OLD = '696bb16258b73a48e6362e9d9933cefeff522673'
C2_NEW = 'b500bbfd28ab9a9ed4550f9e85efe60c43986b0d'

# Case 3: file move + content modification
# Commit e3b28b2 "Chore: Move inflect to alasio.ext.inflect"
#   M	alasio/base/scheduler/scheduler.py
#   R098	alasio/base/scheduler/inflect.py	alasio/ext/inflect.py
#   R084	tests/base/scheduler/test_inflect.py	tests/ext/test_inflect.py
C3_OLD = '41d3be6676e7c0b5d89b211704008676a611be01'
C3_NEW = 'e3b28b24f413d3f0afc773fe3fe4f56458286f8d'

# Case 4: delete-heavy
# Commit 7d9f32a "Dep: use abstracted msgspecerror"
#   D	alasio/ext/msgspec_error/__init__.py
#   D	alasio/ext/msgspec_error/const.py
#   D	alasio/ext/msgspec_error/parse_anno.py
#   D	alasio/ext/msgspec_error/parse_ctx.py
#   D	alasio/ext/msgspec_error/parse_error.py
#   D	alasio/ext/msgspec_error/parse_path.py
#   D	alasio/ext/msgspec_error/parse_struct.py
#   D	alasio/ext/msgspec_error/parse_type.py
#   D	alasio/ext/msgspec_error/repair.py
#   M	pyproject.toml
#   D	tests/ext/msgspec_error/test_anno.py
#   D	tests/ext/msgspec_error/test_error.py
#   D	tests/ext/msgspec_error/test_parse_ctx.py
#   D	tests/ext/msgspec_error/test_parse_error.py
#   D	tests/ext/msgspec_error/test_parse_path.py
#   D	tests/ext/msgspec_error/test_repair_json.py
#   D	tests/ext/msgspec_error/test_repair_json_unicode.py
#   D	tests/ext/msgspec_error/test_struct.py
#   D	tests/ext/msgspec_error/test_type.py
C4_OLD = '5d0be4835887af152b3efa748a719569e1c84426'
C4_NEW = '7d9f32ae5c577101e1ae4607cc78264a4838cce0'


@pytest.fixture(scope='module')
def repo():
    """Provide a lazily-loaded GitRepo for the alasio repository."""
    r = GitRepo(str(env.ALASIO_ROOT))
    r.read_lazy()
    return r


# ── Tests for list_files ─────────────────────────────────────────────────


class TestListFiles:
    """Tests for GitReset.list_files using the alasio repository."""

    def test_list_files_count(self, repo):
        """list_files should return many files for HEAD."""
        files = repo.list_files(HEAD_SHA)
        assert len(files) > 200

    def test_list_files_known_paths(self, repo):
        """list_files should include well-known files."""
        files = repo.list_files(HEAD_SHA)
        assert 'alasio/git/stage/gitreset.py' in files
        assert 'README.md' in files
        assert 'pyproject.toml' in files

    def test_list_files_entry_structure(self, repo):
        """Each entry should be a FileEntry with valid fields."""
        files = repo.list_files(HEAD_SHA)
        entry = files['alasio/git/stage/gitreset.py']
        assert isinstance(entry, FileEntry)
        assert entry.path == 'alasio/git/stage/gitreset.py'
        assert len(entry.sha1) == 40
        assert entry.mode in (b'100644', b'100755')

    def test_list_files_subdirectory(self, repo):
        """Files in nested directories should have correct paths."""
        files = repo.list_files(HEAD_SHA)
        assert 'alasio/ext/env.py' in files
        assert 'alasio/git/stage/gitref.py' in files
        entry = files['alasio/ext/env.py']
        assert entry.path == 'alasio/ext/env.py'

    def test_list_files_non_existent_commit(self, repo):
        """list_files should raise KeyError for an unknown sha1."""
        with pytest.raises(KeyError):
            repo.list_files('0' * 40)

    def test_list_files_shared_subtree_is_listed_for_every_directory(self, repo):
        """
        Identical sub directories share one tree object, and every directory
        that reaches it is listed: the same tree under two names gives two
        paths carrying the same file sha1.

        a9bdf408: frontend/src/lib/components/ui/button and
        webapp/renderer/src/lib/components/ui/button hold the same tree
        (button.svelte, index.ts, byte identical).
        """
        files = repo.list_files(HEAD_SHA)
        frontend = files['frontend/src/lib/components/ui/button/button.svelte']
        webapp = files['webapp/renderer/src/lib/components/ui/button/button.svelte']
        assert frontend.sha1 == webapp.sha1
        assert frontend.path == 'frontend/src/lib/components/ui/button/button.svelte'
        assert webapp.path == 'webapp/renderer/src/lib/components/ui/button/button.svelte'
        assert 'frontend/src/lib/components/ui/button/index.ts' in files
        assert 'webapp/renderer/src/lib/components/ui/button/index.ts' in files


class FakeObject:
    """An object with the type / decoded pair list_files reads."""

    def __init__(self, type, decoded):
        self.type = type
        self.decoded = decoded


class FakeRepo(GitReset):
    """
    GitReset with an in-memory object store.

    list_files reads objects through cat() only, so the tree walk can be driven
    with structures built by hand: no git repo and no real git objects needed.
    """

    def __init__(self, objects):
        """
        Args:
            objects (dict[str, FakeObject]): {sha1: object}
        """
        super().__init__('')
        self.objects = objects

    def cat(self, sha1):
        return self.objects[sha1]


class TestListFilesTreeWalk:
    """
    Tests for the tree walk of list_files on hand built trees.

    A tree object is the content of a directory: two directories with the same
    entries are the very same object, and the walk visits it once per directory,
    so its files are listed under every branch that reaches it. A gitlink
    (submodule) is not a file and is never looked into.
    """

    ROOT = '1' * 40
    SHARED = '2' * 40
    NESTED = '3' * 40
    # a gitlink points to a commit of another repo, the store has no such object
    GITLINK = 'f' * 40

    @classmethod
    def _tree(cls, *entries):
        """
        Build a tree object out of entries

        Args:
            *entries (tuple[bytes, str, str]): (mode, sha1, name) of every entry

        Returns:
            FakeObject: Object of git type 2
        """
        return FakeObject(2, [EntryObject(mode=mode, sha1=sha1, name=name) for mode, sha1, name in entries])

    @classmethod
    def _store(cls):
        """
        Objects of a root tree that holds one shared tree under two names

        ROOT: root.txt + the SHARED tree as a and b + the GITLINK as a submodule
        SHARED: same.txt + the NESTED tree as sub
        NESTED: deep.txt

        Returns:
            dict[str, FakeObject]:
        """
        return {
            cls.ROOT: cls._tree(
                (b'100644', 'a' * 40, 'root.txt'),
                (b'40000', cls.SHARED, 'a'),
                (b'40000', cls.SHARED, 'b'),
                (b'160000', cls.GITLINK, 'mod'),
            ),
            cls.SHARED: cls._tree(
                (b'100644', 'b' * 40, 'same.txt'),
                (b'40000', cls.NESTED, 'sub'),
            ),
            cls.NESTED: cls._tree((b'100644', 'c' * 40, 'deep.txt')),
        }

    def test_shared_tree_is_listed_for_every_directory(self):
        """Files of a tree shared by two directories are listed under both."""
        files = FakeRepo(self._store()).list_files(self.ROOT)

        assert files == {
            'root.txt': FileEntry(sha1='a' * 40, mode=b'100644', path='root.txt'),
            'a/same.txt': FileEntry(sha1='b' * 40, mode=b'100644', path='a/same.txt'),
            'a/sub/deep.txt': FileEntry(sha1='c' * 40, mode=b'100644', path='a/sub/deep.txt'),
            'b/same.txt': FileEntry(sha1='b' * 40, mode=b'100644', path='b/same.txt'),
            'b/sub/deep.txt': FileEntry(sha1='c' * 40, mode=b'100644', path='b/sub/deep.txt'),
        }

    def test_shared_tree_of_the_same_name_in_two_directories(self):
        """
        Two branches holding a directory of the same name list their own paths:
        the path of a file comes from the branch, not from the tree.
        """
        # x and y hold the very same entries, so they are the same object
        branch = self._tree((b'40000', self.SHARED, 'inner'))
        store = dict(self._store())
        store[self.ROOT] = self._tree(
            (b'40000', 'd' * 40, 'x'),
            (b'40000', 'd' * 40, 'y'),
        )
        store['d' * 40] = branch

        files = FakeRepo(store).list_files(self.ROOT)

        assert files == {
            'x/inner/same.txt': FileEntry(sha1='b' * 40, mode=b'100644', path='x/inner/same.txt'),
            'x/inner/sub/deep.txt': FileEntry(sha1='c' * 40, mode=b'100644', path='x/inner/sub/deep.txt'),
            'y/inner/same.txt': FileEntry(sha1='b' * 40, mode=b'100644', path='y/inner/same.txt'),
            'y/inner/sub/deep.txt': FileEntry(sha1='c' * 40, mode=b'100644', path='y/inner/sub/deep.txt'),
        }

    def test_submodule_is_not_a_file_and_is_not_read(self):
        """The gitlink of the store has no object, reading it would raise."""
        files = FakeRepo(self._store()).list_files(self.ROOT)

        assert 'mod' not in files
        assert not any(path.startswith('mod/') for path in files)

    def test_tree_sha1_input_is_relative_to_the_tree(self):
        """
        list_files() also takes a tree sha1: the tree itself is not a directory
        of any parent, the paths start at its entries.
        """
        files = FakeRepo(self._store()).list_files(self.SHARED)

        assert files == {
            'same.txt': FileEntry(sha1='b' * 40, mode=b'100644', path='same.txt'),
            'sub/deep.txt': FileEntry(sha1='c' * 40, mode=b'100644', path='sub/deep.txt'),
        }

    def test_commit_and_tag_are_resolved_to_their_tree(self):
        """A commit or tag sha1 is resolved before the walk, the paths start at its tree."""
        commit_sha, tag_sha = '4' * 40, '5' * 40
        store = dict(self._store())
        store[commit_sha] = FakeObject(1, SimpleNamespace(tree=self.ROOT))
        store[tag_sha] = FakeObject(4, SimpleNamespace(object=commit_sha))

        repo = FakeRepo(store)
        files = repo.list_files(tag_sha)

        assert files == repo.list_files(self.ROOT)
        assert 'a/same.txt' in files

    def test_blob_input_raises(self):
        """A file object can not be iterated for files."""
        with pytest.raises(ValueError, match='cannot iter files'):
            FakeRepo({self.ROOT: FakeObject(3, b'content')}).list_files(self.ROOT)


# ── Tests for compare_commit ─────────────────────────────────────────────


class TestCompareCommit:
    """Tests for GitReset.compare_commit using real alasio commit pairs."""

    def test_compare_add_modify_delete(self, repo):
        """
        detect added, modified and deleted files simultaneously.

        c7ba305: 2 added, 6 modified, 1 deleted.
        """
        added, modified, deleted = repo.compare_commit(C1_OLD, C1_NEW)
        assert len(added) == 2
        assert len(modified) == 6
        assert len(deleted) == 1

        # Known added files
        assert 'alasio/config/alasio/mixin.args.yaml' in added
        assert 'alasio/config/alasio/mixin_model.py' in added

        # Known modified files
        assert 'alasio/config/_index/config_generated.py' in modified
        assert 'alasio/config/alasio/alasio_model.py' in modified

        # Known deleted file
        assert 'alasio/config/alasio/alasio.tasks.yaml' in deleted

    def test_compare_rename_only(self, repo):
        """
        detect renames (pure rename and rename+modify).

        b500bbf: R100 + R099 + 2 M.
        Both renames appear as delete + add in tree comparison.
        """
        added, modified, deleted = repo.compare_commit(C2_OLD, C2_NEW)
        # R100: subpress.py -> suppress.py (1 delete + 1 add)
        # R099: test_subpress -> test_suppress (1 delete + 1 add)
        # M:    2 files
        assert len(added) == 2
        assert len(modified) == 2
        assert len(deleted) == 2

        # Rename: old path deleted, new path added
        assert 'alasio/ext/backport/subpress.py' in deleted
        assert 'alasio/ext/backport/suppress.py' in added
        assert 'tests/ext/backport/test_subpress.py' in deleted
        assert 'tests/ext/backport/test_suppress.py' in added

    def test_compare_rename_with_modify(self, repo):
        """
        detect renames that also modify content.

        e3b28b2: R098 + R084 + 1 M.
        """
        added, modified, deleted = repo.compare_commit(C3_OLD, C3_NEW)
        # R098: inflect.py -> ext/inflect.py (1 delete + 1 add)
        # R084: test_inflect -> test_inflect (1 delete + 1 add)
        # M:    scheduler.py
        assert len(added) == 2
        assert len(modified) == 1
        assert len(deleted) == 2

        # Rename with modification: old path deleted, new path added
        assert 'alasio/base/scheduler/inflect.py' in deleted
        assert 'alasio/ext/inflect.py' in added
        assert 'tests/base/scheduler/test_inflect.py' in deleted
        assert 'tests/ext/test_inflect.py' in added

        assert 'alasio/base/scheduler/scheduler.py' in modified

    def test_compare_delete_heavy(self, repo):
        """
        detect bulk deletions.

        7d9f32a: 18 deleted, 1 modified, 0 added.
        """
        added, modified, deleted = repo.compare_commit(C4_OLD, C4_NEW)
        assert len(added) == 0
        assert len(modified) == 1
        assert len(deleted) == 18

        # All deleted files are under alasio/ext/msgspec_error/ or tests/
        for path in deleted:
            assert path.startswith('alasio/ext/msgspec_error/') or \
                   path.startswith('tests/ext/msgspec_error/')

        assert 'pyproject.toml' in modified

    def test_compare_identical_commits(self, repo):
        """comparing a commit to itself should yield three empty dicts."""
        added, modified, deleted = repo.compare_commit(HEAD_SHA, HEAD_SHA)
        assert len(added) == 0
        assert len(modified) == 0
        assert len(deleted) == 0

    def test_compare_swapped_order(self, repo):
        """
        swapping old and new inverts the result:
        additions become deletions and vice versa.
        """
        added_fwd, modified_fwd, deleted_fwd = repo.compare_commit(C1_OLD, C1_NEW)
        added_rev, modified_rev, deleted_rev = repo.compare_commit(C1_NEW, C1_OLD)

        assert len(added_fwd) == len(deleted_rev)
        assert len(deleted_fwd) == len(added_rev)
        assert len(modified_fwd) == len(modified_rev)

        # Specific path swaps
        assert 'alasio/config/alasio/mixin.args.yaml' in added_fwd
        assert 'alasio/config/alasio/mixin.args.yaml' not in deleted_fwd
        assert 'alasio/config/alasio/mixin.args.yaml' in deleted_rev
        assert 'alasio/config/alasio/mixin.args.yaml' not in added_rev

        assert 'alasio/config/alasio/alasio.tasks.yaml' in deleted_fwd
        assert 'alasio/config/alasio/alasio.tasks.yaml' not in added_fwd
        assert 'alasio/config/alasio/alasio.tasks.yaml' in added_rev
        assert 'alasio/config/alasio/alasio.tasks.yaml' not in deleted_rev

    def test_compare_file_entry_uses_new_tree(self, repo):
        """
        added and modified entries carry the sha1 from the new tree,
        while deleted entries carry the sha1 from the old tree.
        """
        added, modified, deleted = repo.compare_commit(C1_OLD, C1_NEW)

        # Added file
        entry = added['alasio/config/alasio/mixin.args.yaml']
        assert entry.path == 'alasio/config/alasio/mixin.args.yaml'
        assert len(entry.sha1) == 40
        assert entry.mode == b'100644'

        # Modified file — new sha1 differs from old
        mod_entry = modified['alasio/config/alasio/alasio_model.py']
        old_files = repo.list_files(C1_OLD)
        old_sha1 = old_files['alasio/config/alasio/alasio_model.py'].sha1
        assert mod_entry.sha1 != old_sha1

        # Deleted file — old sha1 is valid
        del_entry = deleted['alasio/config/alasio/alasio.tasks.yaml']
        assert len(del_entry.sha1) == 40


# ── Tests for _reset_task_iter ──────────────────────────────────────────────


class TestResetTaskIter:
    """Tests for GitReset._reset_task_iter."""

    @staticmethod
    def _dict_file(count):
        """
        Args:
            count (int): Amount of files, only the keys of dict_file are read

        Returns:
            dict[str, None]:
        """
        return {f'folder/f{index}.txt': None for index in range(count)}

    @pytest.mark.parametrize('count, expected', [
        (0, []),
        (1, [1]),
        (49, [49]),
        (50, [50]),
        (51, [50, 1]),
        (100, [50, 50]),
        (120, [50, 50, 20]),
    ])
    def test_batches_are_fifty(self, count, expected):
        """
        dict_file is split by every 50 files, and no empty task is yielded at
        the end (a task of 50 files must not be followed by a task of 0).
        """
        tasks = list(GitReset._reset_task_iter(self._dict_file(count)))
        assert [len(task) for task in tasks] == expected


# ── Tests for _reset_task_validate_files ────────────────────────────────────


class TestResetValidateFiles:
    """
    Tests for GitReset._reset_task_validate_files / reset_validate_files.

    dict_file is keyed by the file path (list_files()), while the content to
    write is looked up by the sha1 of the target version: the task must keep
    the two apart, one blob can be the content of several paths.
    """

    ROOT = '/repo'

    @classmethod
    def _make_repo(cls, fs, objects):
        """
        Args:
            fs (FakeFilesystem): Fake filesystem the repo is built in
            objects (dict[str, bytes]): sha1 -> blob content

        Returns:
            FakeRepo: Repo rooted at ROOT, its object store holds the contents
        """
        # the builtin .gitattributes of the library is the base rule of every
        # repo, the fake filesystem has to carry it before the rules are read
        fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
        repo = FakeRepo({sha1: FakeObject(3, content) for sha1, content in objects.items()})
        repo.path = cls.ROOT
        return repo

    @staticmethod
    def _run_task(repo, dict_file):
        """
        Args:
            repo (FakeRepo): Repo the task runs in
            dict_file (dict[str, FileEntry]): files that need validate

        Returns:
            dict[str, FileEntry]: files that reset, keyed by file path
        """
        return repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

    @staticmethod
    def _file(path, sha1, mode=b'100644'):
        """
        Args:
            path (str):
            sha1 (str):
            mode (bytes):

        Returns:
            FileEntry:
        """
        return FileEntry(sha1=sha1, mode=mode, path=path)

    def test_missing_file_is_written(self, fs):
        """A file that does not exist yet is written with the target content."""
        content = b'new content\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        dict_file = {'a.txt': self._file('a.txt', sha1)}

        need_reset = self._run_task(repo, dict_file)

        assert need_reset == dict_file
        with open(f'{self.ROOT}/a.txt', 'rb') as f:
            assert f.read() == content

    def test_modified_file_is_restored(self, fs):
        """A file whose content differs is written with the target content."""
        content = b'target content\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        fs.create_file(f'{self.ROOT}/a.txt', contents=b'local change\n')
        dict_file = {'a.txt': self._file('a.txt', sha1)}

        need_reset = self._run_task(repo, dict_file)

        assert set(need_reset) == {'a.txt'}
        with open(f'{self.ROOT}/a.txt', 'rb') as f:
            assert f.read() == content

    def test_unchanged_file_is_not_written(self, fs):
        """A file that already holds the target content is left as it is."""
        content = b'same content\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        fs.create_file(f'{self.ROOT}/a.txt', contents=content)
        dict_file = {'a.txt': self._file('a.txt', sha1)}

        need_reset = self._run_task(repo, dict_file)

        assert need_reset == {}

    def test_missing_paths_sharing_one_blob_are_all_written(self, fs):
        """
        One blob can be the content of several paths (the empty __init__.py of
        every folder for example): every missing path is written, the sha1 is
        not a key of need_reset.
        """
        content = b'\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        dict_file = {
            'a/__init__.py': self._file('a/__init__.py', sha1),
            'b/__init__.py': self._file('b/__init__.py', sha1),
        }

        need_reset = self._run_task(repo, dict_file)

        assert set(need_reset) == set(dict_file)
        for path in dict_file:
            with open(f'{self.ROOT}/{path}', 'rb') as f:
                assert f.read() == content

    def test_stale_paths_sharing_one_blob_are_all_written(self, fs):
        """
        Two paths holding the same stale content are both written: keying
        need_reset by the sha1 of the local file would collapse the two entries
        and write one path only.
        """
        content = b'target content\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        fs.create_file(f'{self.ROOT}/a.txt', contents=b'stale content\n')
        fs.create_file(f'{self.ROOT}/b.txt', contents=b'stale content\n')
        dict_file = {
            'a.txt': self._file('a.txt', sha1),
            'b.txt': self._file('b.txt', sha1),
        }

        need_reset = self._run_task(repo, dict_file)

        assert set(need_reset) == {'a.txt', 'b.txt'}
        for path in dict_file:
            with open(f'{self.ROOT}/{path}', 'rb') as f:
                assert f.read() == content

    def test_reset_validate_files_writes_every_file(self, fs):
        """More than 50 files are validated on the thread pool, all written."""
        content = b'content\n'
        sha1 = blob_hash(content)
        repo = self._make_repo(fs, {sha1: content})
        dict_file = {
            f'folder/f{index}.txt': self._file(f'folder/f{index}.txt', sha1)
            for index in range(120)
        }

        repo.reset_validate_files(dict_file)

        for path in dict_file:
            with open(f'{self.ROOT}/{path}', 'rb') as f:
                assert f.read() == content


# ── Tests for the checkout line ending ──────────────────────────────────────


class TestResetCheckoutEol:
    """
    The working tree form of a file: the .gitattributes of the version decides
    the line ending of a text file, a binary file is written byte for byte.

    The rules are the builtin .gitattributes of the library followed by the
    files of the version, the rules a pack export applies as well, and the
    validation hashes the local content in the form git stores it.
    """

    ROOT = '/repo'
    # a .cfg is checked out with CRLF, a .bat that the builtin rules check out
    # with CRLF is declared binary by the version
    GITATTRIBUTES = b'*.cfg text eol=crlf\n*.bat -text\n'

    @classmethod
    def _version(cls, fs, files, attrs=GITATTRIBUTES):
        """
        Args:
            fs (FakeFilesystem): The fake filesystem
            files (dict[str, bytes]): {path: blob content} of the version
            attrs (bytes): Content of the .gitattributes of the version.
                Defaults to GITATTRIBUTES, None to ship no .gitattributes

        Returns:
            tuple[FakeRepo, dict[str, FileEntry]]: Repo of the version and the
                files of it, keyed by path
        """
        fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
        if attrs is not None:
            files = {**files, '.gitattributes': attrs}
        objects = {}
        dict_file = {}
        for path, content in files.items():
            sha1 = blob_hash(content)
            objects[sha1] = content
            dict_file[path] = FileEntry(sha1=sha1, mode=b'100644', path=path)
        repo = FakeRepo({sha1: FakeObject(3, content) for sha1, content in objects.items()})
        repo.path = cls.ROOT
        return repo, dict_file

    def test_a_text_file_with_eol_crlf_is_written_with_crlf(self, fs):
        """The blob holds LF, the working tree file holds CRLF."""
        repo, dict_file = self._version(fs, {'a.cfg': b'one\ntwo\n'})

        need_reset = repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

        assert set(need_reset) == {'.gitattributes', 'a.cfg'}
        with open(f'{self.ROOT}/a.cfg', 'rb') as f:
            assert f.read() == b'one\r\ntwo\r\n'

    def test_a_text_file_that_holds_crlf_is_current(self, fs):
        """The local content is hashed without its CRLF, like git hashes it."""
        repo, dict_file = self._version(fs, {'a.cfg': b'one\ntwo\n'})
        fs.create_file(f'{self.ROOT}/.gitattributes', contents=self.GITATTRIBUTES)
        fs.create_file(f'{self.ROOT}/a.cfg', contents=b'one\r\ntwo\r\n')

        need_reset = repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

        assert need_reset == {}

    def test_a_crlf_file_that_holds_lf_is_reset(self, fs):
        """
        The version checks the file out with CRLF, so a local file holding LF
        is not the file of the version, whatever the two hash to once git
        normalizes them: the reset writes the line ending of the version.
        """
        repo, dict_file = self._version(fs, {'a.cfg': b'one\ntwo\n'})
        fs.create_file(f'{self.ROOT}/.gitattributes', contents=self.GITATTRIBUTES)
        fs.create_file(f'{self.ROOT}/a.cfg', contents=b'one\ntwo\n')

        need_reset = repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

        assert set(need_reset) == {'a.cfg'}
        with open(f'{self.ROOT}/a.cfg', 'rb') as f:
            assert f.read() == b'one\r\ntwo\r\n'

    def test_a_halfway_converted_file_is_reset(self, fs):
        """One line ending of a CRLF file in the wrong form is enough."""
        repo, dict_file = self._version(fs, {'a.cfg': b'one\ntwo\n'})
        fs.create_file(f'{self.ROOT}/.gitattributes', contents=self.GITATTRIBUTES)
        fs.create_file(f'{self.ROOT}/a.cfg', contents=b'one\r\ntwo\n')

        need_reset = repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

        assert set(need_reset) == {'a.cfg'}
        with open(f'{self.ROOT}/a.cfg', 'rb') as f:
            assert f.read() == b'one\r\ntwo\r\n'

    def test_a_text_file_that_holds_crlf_without_the_crlf_rule_is_reset(self, fs):
        """
        A version that checks the file out with LF replaces a local file that
        holds CRLF, like the pack module does: the same content in the other
        line ending is the content of the version, but not the file of it.
        """
        content = b'one\ntwo\n'
        repo, dict_file = self._version(fs, {'a.txt': content})
        fs.create_file(f'{self.ROOT}/.gitattributes', contents=self.GITATTRIBUTES)
        fs.create_file(f'{self.ROOT}/a.txt', contents=b'one\r\ntwo\r\n')

        need_reset = repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

        assert set(need_reset) == {'a.txt'}
        with open(f'{self.ROOT}/a.txt', 'rb') as f:
            assert f.read() == content

    def test_a_crlf_blob_of_a_text_file_is_not_rewritten(self, fs):
        """
        A blob git did not normalize (a CRLF committed under a text rule) is
        written back byte for byte, so the reset has to accept the file it
        wrote itself: hashing the local content in the form git stores it
        never matches such a blob, and every run would rewrite the file.
        """
        content = b'one\r\ntwo\r\n'
        repo, dict_file = self._version(fs, {'a.txt': content}, attrs=None)
        dict_attrs = repo.resolve_attrs(dict_file)
        repo._reset_task_validate_files(dict_file, dict_attrs)
        with open(f'{self.ROOT}/a.txt', 'rb') as f:
            assert f.read() == content

        assert repo._reset_task_validate_files(dict_file, dict_attrs) == {}

    def test_a_crlf_blob_of_a_crlf_file_is_not_rewritten(self, fs):
        """
        The same under a CRLF rule: the checkout of the blob is the blob, so
        the file the reset wrote is the file it keeps.
        """
        content = b'one\r\ntwo\r\n'
        repo, dict_file = self._version(fs, {'a.cfg': content})
        dict_attrs = repo.resolve_attrs(dict_file)
        repo._reset_task_validate_files(dict_file, dict_attrs)
        with open(f'{self.ROOT}/a.cfg', 'rb') as f:
            assert f.read() == content

        assert repo._reset_task_validate_files(dict_file, dict_attrs) == {}

    def test_a_second_reset_rewrites_nothing(self, fs):
        """The working tree form written by the reset is its own validation."""
        repo, dict_file = self._version(fs, {'a.cfg': b'one\ntwo\n', 'run.bat': b'@echo off\n'})
        dict_attrs = repo.resolve_attrs(dict_file)
        repo._reset_task_validate_files(dict_file, dict_attrs)

        assert repo._reset_task_validate_files(dict_file, dict_attrs) == {}

    def test_a_binary_file_is_written_byte_for_byte(self, fs):
        """
        The version declares the file binary, so the blob is the working tree
        file: the CRLF is kept and the next reset finds the file current.
        """
        content = b'@echo off\r\necho hi\r\n'
        repo, dict_file = self._version(fs, {'run.bat': content})
        dict_attrs = repo.resolve_attrs(dict_file)

        need_reset = repo._reset_task_validate_files(dict_file, dict_attrs)

        assert 'run.bat' in need_reset
        with open(f'{self.ROOT}/run.bat', 'rb') as f:
            assert f.read() == content
        assert repo._reset_task_validate_files(dict_file, dict_attrs) == {}

    def test_the_builtin_rule_checks_out_bat_with_crlf(self, fs):
        """A version without .gitattributes is checked out by the builtin rules."""
        repo, dict_file = self._version(fs, {'run.bat': b'@echo off\necho hi\n'}, attrs=None)
        dict_attrs = repo.resolve_attrs(dict_file)

        repo._reset_task_validate_files(dict_file, dict_attrs)

        with open(f'{self.ROOT}/run.bat', 'rb') as f:
            assert f.read() == b'@echo off\r\necho hi\r\n'

    def test_a_text_file_with_eol_lf_keeps_the_blob(self, fs):
        """A text file checked out with LF holds the blob bytes."""
        content = b'#!/bin/sh\necho hi\n'
        repo, dict_file = self._version(fs, {'run.sh': content}, attrs=None)
        dict_attrs = repo.resolve_attrs(dict_file)

        repo._reset_task_validate_files(dict_file, dict_attrs)

        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == content

    def test_rules_of_a_sub_directory(self, fs):
        """A .gitattributes in a folder applies to the files of that folder."""
        repo, dict_file = self._version(fs, {
            'sub/.gitattributes': b'*.cfg text eol=crlf\n',
            'sub/a.cfg': b'one\ntwo\n',
            'a.cfg': b'one\ntwo\n',
        }, attrs=None)
        dict_attrs = repo.resolve_attrs(dict_file)

        repo._reset_task_validate_files(dict_file, dict_attrs)

        with open(f'{self.ROOT}/sub/a.cfg', 'rb') as f:
            assert f.read() == b'one\r\ntwo\r\n'
        with open(f'{self.ROOT}/a.cfg', 'rb') as f:
            assert f.read() == b'one\ntwo\n'


# ── Tests for the current-file rule ─────────────────────────────────────────


class TestIsFileCurrent:
    """
    The rule of `_is_file_current`, case by case.

    A local content is current when the reset would write the very bytes it
    holds: the blob itself for a file the version does not check out with CRLF,
    the CRLF form of it for a file it does. The same content in the other line
    ending is the content of the version but not the file of it, so it is
    replaced; a blob git itself did not normalize is compared byte for byte.
    """

    # attributes of a file the version checks out with CRLF
    CRLF = {'text': 'set', 'eol': 'crlf'}
    # attributes of a text file the version checks out with LF
    LF = {'text': 'set', 'eol': 'lf'}
    # a version that declares nothing, the content decides
    AUTO = {}
    # a binary file, whatever eol the version declares
    BINARY = {'text': 'unset', 'eol': 'crlf'}

    @staticmethod
    def _check(attrs, blob, data):
        """
        Args:
            attrs (dict[str, str]): Attributes of the file
            blob (bytes): Content of the version
            data (bytes): Content of the working tree file

        Returns:
            bool: The verdict of _is_file_current
        """
        sha1 = blob_hash(blob)
        repo = FakeRepo({sha1: FakeObject(3, blob)})
        entry = FileEntry(sha1=sha1, mode=b'100644', path='f')
        return repo._is_file_current(entry, attrs, data)

    @pytest.mark.parametrize('attrs, blob, data, expected', [
        # a file the version checks out with CRLF is current in its CRLF form
        (CRLF, b'one\ntwo\n', b'one\r\ntwo\r\n', True),
        # the same content with LF is replaced
        (CRLF, b'one\ntwo\n', b'one\ntwo\n', False),
        (CRLF, b'one\ntwo\n', b'one\r\ntwo\n', False),
        # a file without a line ending has no line ending to convert
        (CRLF, b'one', b'one', True),
        (CRLF, b'one', b'two', False),
        # an empty file is current
        (CRLF, b'', b'', True),
        # a lone CR is not a line ending git converts
        (CRLF, b'one\rtwo\n', b'one\rtwo\r\n', True),
        # a file the version checks out with LF is the blob itself
        (LF, b'one\ntwo\n', b'one\ntwo\n', True),
        (LF, b'one\ntwo\n', b'one\r\ntwo\r\n', False),
        (LF, b'one\ntwo\n', b'one\ntwo', False),
        # a version that declares nothing checks the file out with LF
        (AUTO, b'one\ntwo\n', b'one\ntwo\n', True),
        (AUTO, b'one\ntwo\n', b'one\r\ntwo\r\n', False),
        # a binary file is written byte for byte, the eol does not apply
        (BINARY, b'one\r\ntwo\r\n', b'one\r\ntwo\r\n', True),
        (BINARY, b'one\ntwo\n', b'one\ntwo\n', True),
        (BINARY, b'one\ntwo\n', b'one\r\ntwo\n', False),
        # text="auto" decides by the content, a NUL byte makes it binary
        ({'text': 'auto', 'eol': 'crlf'}, b'one\ntwo\n', b'one\r\ntwo\r\n', True),
        ({'text': 'auto', 'eol': 'crlf'}, b'one\x00\ntwo\n', b'one\x00\ntwo\n', True),
        # a blob git did not normalize is written back as it is
        (LF, b'one\r\ntwo\r\n', b'one\r\ntwo\r\n', True),
        (CRLF, b'one\r\ntwo\r\n', b'one\r\ntwo\r\n', True),
        # a CRLF blob under a CRLF rule is checked out as CRLF: the same bytes
        # are current, the blob itself is not (its lone LF is converted)
        (CRLF, b'one\r\ntwo\n', b'one\r\ntwo\r\n', True),
        (CRLF, b'one\r\ntwo\n', b'one\r\ntwo\n', False),
        (CRLF, b'one\r\ntwo\n', b'one\ntwo\n', False),
    ])
    def test_rule(self, attrs, blob, data, expected):
        """Every case of the content rule, the line ending included."""
        assert self._check(attrs, blob, data) is expected

    def test_a_blob_of_another_line_ending_is_not_read(self, monkeypatch):
        """
        The blob is read only where the content has to be compared: a file
        settled by its own content never pays for the object of the version.
        """
        sha1 = blob_hash(b'one\ntwo\n')
        repo = FakeRepo({sha1: FakeObject(3, b'one\ntwo\n')})
        entry = FileEntry(sha1=sha1, mode=b'100644', path='f')

        def fail(sha1):
            raise AssertionError('the blob is read')

        monkeypatch.setattr(repo, 'cat', fail)
        assert repo._is_file_current(entry, self.LF, b'one\ntwo\n')
        assert repo._is_file_current(entry, self.CRLF, b'one\r\ntwo\r\n')
        assert not repo._is_file_current(entry, self.LF, b'one\r\ntwo\r\n')
        assert not repo._is_file_current(entry, self.CRLF, b'one\ntwo\n')


# ── Tests for the file mode of the version ───────────────────────────────────


class TestIsFileModeCurrent:
    """
    The executable bit rule of `_is_file_mode_current`, case by case.

    Git records no permission bits but the executable one: a 100755 file has
    to carry the exec bits, a 100644 (and every other regular mode) none. The
    rule is the one the pack module compares a working tree file with, so a
    tree this class writes carries the modes a pack unpack writes. Windows has
    no exec bit, the mode always matches there.
    """

    @staticmethod
    def _check(file_mode, st_mode):
        """
        Args:
            file_mode (bytes): Mode of the version
            st_mode (int): st_mode of the working tree file, None when missing

        Returns:
            bool: The verdict of _is_file_mode_current
        """
        file = FileEntry(sha1='0' * 40, mode=file_mode, path='f')
        return GitReset._is_file_mode_current(file, st_mode)

    @pytest.mark.parametrize('st_mode', [0o755, 0o777, 0o757, 0o775])
    def test_755_record_accepts_exec_bits(self, monkeypatch, st_mode):
        """A 100755 file accepts every mode that carries the exec bits."""
        monkeypatch.setattr(env, 'POSIX', True)
        assert self._check(b'100755', st_mode)

    @pytest.mark.parametrize('st_mode', [0o644, 0o666, 0o646, 0o664, 0o744])
    def test_755_record_rejects_no_exec_bits(self, monkeypatch, st_mode):
        """A 100755 file rejects every mode without all exec bits."""
        monkeypatch.setattr(env, 'POSIX', True)
        assert not self._check(b'100755', st_mode)

    @pytest.mark.parametrize('st_mode', [0o644, 0o666, 0o646, 0o664])
    def test_644_record_accepts_no_exec_bits(self, monkeypatch, st_mode):
        """A 100644 file accepts any mode without exec bits."""
        monkeypatch.setattr(env, 'POSIX', True)
        assert self._check(b'100644', st_mode)

    @pytest.mark.parametrize('st_mode', [0o755, 0o777, 0o757, 0o775])
    def test_644_record_rejects_exec_bits(self, monkeypatch, st_mode):
        """A 100644 file rejects any mode with exec bits."""
        monkeypatch.setattr(env, 'POSIX', True)
        assert not self._check(b'100644', st_mode)

    def test_a_missing_file_is_created_without_exec_bits(self, monkeypatch):
        """file_write() creates a file without an exec bit."""
        monkeypatch.setattr(env, 'POSIX', True)
        assert self._check(b'100644', None)
        assert not self._check(b'100755', None)

    def test_mode_is_ignored_on_windows(self, monkeypatch):
        """Windows cannot set the exec bits, the mode always matches."""
        monkeypatch.setattr(env, 'POSIX', False)
        assert self._check(b'100644', 0o755)
        assert self._check(b'100755', 0o644)
        assert self._check(b'100755', None)


class TestResetFileMode:
    """
    The mode of the working tree file, next to its content.

    The mode is read in the same open as the content (atomic_read_stat), so a
    file that is already current pays no extra IO; a file whose content is
    current and whose mode is not is fixed by chmod, never rewritten; a file
    that is written gets the mode of the version after the write.
    """

    ROOT = '/repo'

    @classmethod
    def _run_task(cls, fs, monkeypatch, content, mode, local_content=None, local_mode=None, posix=True):
        """
        Args:
            fs (FakeFilesystem): The fake filesystem
            monkeypatch (MonkeyPatch): Pytest monkeypatch
            content (bytes): Content of the version
            mode (bytes): Mode of the version
            local_content (bytes, optional): Content of the local file, None
                for a missing file
            local_mode (int, optional): st_mode of the local file, None for
                the fake filesystem default (0o666)
            posix (bool): Whether the platform has POSIX modes. Defaults to True

        Returns:
            dict[str, FileEntry]: Files whose content reset
        """
        monkeypatch.setattr(env, 'POSIX', posix)
        fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
        sha1 = blob_hash(content)
        repo = FakeRepo({sha1: FakeObject(3, content)})
        repo.path = cls.ROOT
        if local_content is not None:
            fs.create_file(f'{cls.ROOT}/run.sh', contents=local_content, st_mode=local_mode)
        dict_file = {'run.sh': FileEntry(sha1=sha1, mode=mode, path='run.sh')}
        return repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

    @staticmethod
    def _mode():
        """
        Returns:
            int: Permission bits of the working tree file
        """
        return os.stat(f'{TestResetFileMode.ROOT}/run.sh').st_mode & 0o777

    def test_a_current_file_is_read_once_and_not_written(self, fs, monkeypatch):
        """The content and the mode come from one read, a current file pays nothing else."""
        content = b'content\n'
        reads = []
        writes = []
        real_read = gitreset_module.atomic_read_stat
        monkeypatch.setattr(
            gitreset_module, 'atomic_read_stat',
            lambda file: (reads.append(file), real_read(file))[1])
        monkeypatch.setattr(gitreset_module, 'file_write', lambda file, data: writes.append(file))

        need_reset = self._run_task(fs, monkeypatch, content, b'100644', content, 0o664)

        assert need_reset == {}
        assert reads == [f'{self.ROOT}/run.sh']
        assert writes == []

    def test_a_current_755_file_keeps_its_mode(self, fs, monkeypatch):
        """A 100755 file that carries the exec bits is not touched."""
        content = b'#!/bin/sh\necho hi\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100755', content, 0o775)

        assert need_reset == {}
        assert self._mode() == 0o775

    def test_a_755_file_that_lost_the_exec_bit_is_chmod_ed(self, fs, monkeypatch):
        """The content is current, one chmod restores the mode."""
        content = b'#!/bin/sh\necho hi\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100755', content, 0o644)

        assert need_reset == {}
        assert self._mode() == 0o755

    def test_a_current_644_file_keeps_its_mode(self, fs, monkeypatch):
        """A 100644 file without exec bits is not touched."""
        content = b'content\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100644', content, 0o664)

        assert need_reset == {}
        assert self._mode() == 0o664

    def test_a_644_file_with_exec_bits_is_chmod_ed(self, fs, monkeypatch):
        """The content is current, one chmod removes the exec bits."""
        content = b'content\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100644', content, 0o755)

        assert need_reset == {}
        assert self._mode() == 0o644

    def test_a_missing_755_file_is_written_and_chmod_ed(self, fs, monkeypatch):
        """A file file_write() creates has no exec bit, the mode is fixed."""
        content = b'#!/bin/sh\necho hi\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100755')

        assert set(need_reset) == {'run.sh'}
        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == content
        assert self._mode() == 0o755

    def test_a_stale_755_file_is_written_and_chmod_ed(self, fs, monkeypatch):
        """A written file keeps the mode it had, the mode is fixed after."""
        content = b'#!/bin/sh\necho hi\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100755', b'stale\n', 0o644)

        assert set(need_reset) == {'run.sh'}
        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == content
        assert self._mode() == 0o755

    def test_a_stale_644_file_loses_the_exec_bits(self, fs, monkeypatch):
        """The write keeps the old mode, the 644 mode is set after it."""
        content = b'content\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100644', b'stale\n', 0o755)

        assert set(need_reset) == {'run.sh'}
        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == content
        assert self._mode() == 0o644

    def test_mode_is_ignored_on_windows(self, fs, monkeypatch):
        """Windows keeps the mode of the file, the content decides alone."""
        content = b'#!/bin/sh\necho hi\n'

        need_reset = self._run_task(fs, monkeypatch, content, b'100755', content, 0o644, posix=False)

        assert need_reset == {}
        assert self._mode() == 0o644


# ── Tests for the symbolic links of a version ────────────────────────────────


class TestResetSymlink:
    """
    A 120000 file is a symbolic link of the target it holds.

    POSIX checks the file out as a link; Windows has no reliable link for a
    release tree and keeps the form git writes without core.symlinks: a plain
    file holding the target. A link of the version target is current on both,
    no read of the file it points to and no write.
    """

    ROOT = '/repo'
    TARGET = b'scripts/tool.py'

    @classmethod
    def _run_task(cls, fs, monkeypatch, posix=True, local=None, local_is_link=False):
        """
        Args:
            fs (FakeFilesystem): The fake filesystem
            monkeypatch (MonkeyPatch): Pytest monkeypatch
            posix (bool): Whether the platform has POSIX links. Defaults to True
            local (str | bytes, optional): Local link target or file content,
                None for a missing path
            local_is_link (bool): Whether local is the target of a local link.
                Defaults to False, a plain file

        Returns:
            dict[str, FileEntry]: Files whose content reset
        """
        monkeypatch.setattr(env, 'POSIX', posix)
        try:
            fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
        except FileExistsError:
            # the second run of a test keeps the rules of the first one
            pass
        sha1 = blob_hash(cls.TARGET)
        repo = FakeRepo({sha1: FakeObject(3, cls.TARGET)})
        repo.path = cls.ROOT
        filepath = f'{cls.ROOT}/run.sh'
        if local_is_link:
            fs.makedirs(cls.ROOT, exist_ok=True)
            os.symlink(local, filepath)
        elif local is not None:
            fs.create_file(filepath, contents=local)
        dict_file = {'run.sh': FileEntry(sha1=sha1, mode=b'120000', path='run.sh')}
        return repo._reset_task_validate_files(dict_file, repo.resolve_attrs(dict_file))

    def test_a_missing_link_is_created(self, fs, monkeypatch):
        """A 120000 file is written as a link of its target."""
        need_reset = self._run_task(fs, monkeypatch)

        assert set(need_reset) == {'run.sh'}
        assert os.readlink(f'{self.ROOT}/run.sh') == 'scripts/tool.py'

    def test_a_link_of_the_version_target_is_current(self, fs, monkeypatch):
        """The link target is hashed, the file it points to is not read."""
        need_reset = self._run_task(fs, monkeypatch, local='scripts/tool.py', local_is_link=True)

        assert need_reset == {}
        assert os.readlink(f'{self.ROOT}/run.sh') == 'scripts/tool.py'

    def test_a_link_of_another_target_is_replaced(self, fs, monkeypatch):
        """A stale link is unlinked and created again."""
        need_reset = self._run_task(fs, monkeypatch, local='old/tool.py', local_is_link=True)

        assert set(need_reset) == {'run.sh'}
        assert os.readlink(f'{self.ROOT}/run.sh') == 'scripts/tool.py'

    def test_a_plain_file_in_the_way_is_replaced(self, fs, monkeypatch):
        """POSIX checks the path out as a link, a plain file is not current."""
        need_reset = self._run_task(fs, monkeypatch, local=self.TARGET)

        assert set(need_reset) == {'run.sh'}
        assert os.readlink(f'{self.ROOT}/run.sh') == 'scripts/tool.py'

    def test_a_second_reset_writes_nothing(self, fs, monkeypatch):
        """The link the reset wrote is current for the next run."""
        self._run_task(fs, monkeypatch)

        assert self._run_task(fs, monkeypatch) == {}
        assert os.readlink(f'{self.ROOT}/run.sh') == 'scripts/tool.py'

    def test_a_missing_link_is_a_plain_file_on_windows(self, fs, monkeypatch):
        """Without a reliable link, the target is written as the content."""
        need_reset = self._run_task(fs, monkeypatch, posix=False)

        assert set(need_reset) == {'run.sh'}
        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == self.TARGET
        with pytest.raises(OSError):
            os.readlink(f'{self.ROOT}/run.sh')

    def test_a_plain_file_holding_the_target_is_current_on_windows(self, fs, monkeypatch):
        """The plain file of a link entry is compared by its content."""
        need_reset = self._run_task(fs, monkeypatch, posix=False, local=self.TARGET)

        assert need_reset == {}
        with open(f'{self.ROOT}/run.sh', 'rb') as f:
            assert f.read() == self.TARGET
        with pytest.raises(OSError):
            os.readlink(f'{self.ROOT}/run.sh')
