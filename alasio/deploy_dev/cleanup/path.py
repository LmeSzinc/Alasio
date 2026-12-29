"""
The tree a cleanup rule works on.

A cleanup rule is a function of one root, and the root is a path: the rule
joins paths below it (`root / 'idlelib/idle_test'`), asks whether one exists,
removes what the runtime never reads and declares with must_exist() the files
the runtime does read. The same rule runs on the two trees the project cleans:

- FolderRoot: a folder of the file system, e.g. the Lib folder of the bundled
  python or the site-packages folder of a release
- TreeRoot: the install tree of a wheel in memory (PackWheel.tree), the tree a
  pack is built from

Usage:
    from alasio.deploy_dev.cleanup.path import FolderRoot

    root = FolderRoot(toolkit / 'Lib')
    (root.path / 'ensurepip').folder_rmtree()
    (root.path / 'os.py').must_exist()
    root.removed  # the paths removed
    root.missing  # the required paths that are not there
"""

import os

from alasio.deploy.simple_pip.pip_list import DIST_INFO_SUFFIX, EGG_INFO_SUFFIX, normalize_name
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_remove, folder_rmtree
from alasio.ext.path.calc import joinnormpath, normpath, subpath as _subpath
from alasio.ext.path.iter import iter_files as _iter_files, iter_folders as _iter_folders


def rm(path):
    """
    Remove a file and print the removal.

    Args:
        path (str | PathStr): Path of the file

    Returns:
        bool: True when the file was removed
    """
    if file_remove(path):
        print(f'remove {path}')
        return True
    return False


def rmtree(path):
    """
    Remove a folder and its content, and print the removal.

    Args:
        path (str | PathStr): Path of the folder

    Returns:
        bool: True when the folder was removed
    """
    if folder_rmtree(path):
        print(f'rmtree {path}')
        return True
    return False


def installed_distributions(folder):
    """
    The distributions installed in a site-packages folder, with their version.

    The name and the version are read from the metadata entry an installation
    writes: the folder of a .dist-info is "{escaped name}-{version}.dist-info"
    (PEP 427 escapes every separator of the name), an .egg-info is
    "{name}-{version}-pyX.Y.egg-info" or "{name}.egg-info" of a legacy
    setuptools installation. The metadata itself is not read: the entry names
    the distribution and its version, and that is the whole question.

    Args:
        folder (str | PathStr): Path of the site-packages folder

    Returns:
        dict[str, str]: PEP 503 name -> version, e.g. {'numpy': '2.1.0'}.
            Empty when the folder does not exist
    """
    try:
        entries = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    out = {}
    for entry in entries:
        if entry.endswith(DIST_INFO_SUFFIX):
            stem = entry[: -len(DIST_INFO_SUFFIX)]
        elif entry.endswith(EGG_INFO_SUFFIX):
            stem = entry[: -len(EGG_INFO_SUFFIX)]
        else:
            continue
        name, sep, version = stem.partition('-')
        if not name:
            continue
        # the version of an .egg-info is followed by the python tag, e.g.
        # "zope.interface-7.2-py3.11"
        version = version.partition('-py')[0] if sep else ''
        out[normalize_name(name)] = version
    return out


class CleanupPath(PathStr):
    """
    A path inside the root of a cleanup.

    The path is a PathStr: joining and reading a path is the code of a folder
    (`root / 'idlelib/idle_test'`, `.name`, `.suffix`). The operations that
    touch the tree (exists, the removals, the iterations) are answered by the
    root the path belongs to, so one rule runs on a folder of the file system
    and on the install tree of a wheel alike.

    Attributes:
        root (CleanupRoot | None): The root that answers the operations of the
            path, None for a path that belongs to no tree
    """

    def __new__(cls, path, root=None):
        """
        Args:
            path (str): Path of the entry, relative to the root or absolute
            root (CleanupRoot, optional): The root of the cleanup the path
                belongs to. Defaults to None
        """
        self = super().__new__(cls, normpath(path))
        self.root = root
        return self

    def __repr__(self):
        """
        Returns:
            str: Representation of the path
        """
        return f'{type(self).__name__}({str(self)!r})'

    def __truediv__(self, other):
        """
        Args:
            other (str): Path to join

        Returns:
            CleanupPath: Joined path, of the same root
        """
        return self.__class__(joinnormpath(self, other), self.root)

    def joinpath(self, path):
        """
        Args:
            path (str): Path to join

        Returns:
            CleanupPath: Joined path, of the same root
        """
        return self.__class__(joinnormpath(self, path), self.root)

    def subpath(self, root):
        """
        Args:
            root (str): Root of the sub-path

        Returns:
            CleanupPath: Path relative to `root`, of the same root
        """
        return self.__class__(_subpath(self, root), self.root)

    def exists(self):
        """
        Whether the path is an entry of the tree: a file, or a folder that
        holds one.

        Returns:
            bool: True when the path exists in the tree
        """
        return self.root.exists(self)

    def file_remove(self):
        """
        Remove the file from the tree, see CleanupRoot.remove_file().

        Returns:
            bool: True when the file was removed
        """
        return self.root.remove_file(self)

    def folder_rmtree(self, may_symlinks=True):
        """
        Remove the folder and every file below it, see
        CleanupRoot.remove_folder().

        Args:
            may_symlinks (bool): Whether the folder may be a symlink, the
                argument of PathStr.folder_rmtree(). Defaults to True

        Returns:
            bool: True when something of the folder was removed
        """
        return self.root.remove_folder(self, may_symlinks=may_symlinks)

    def iter_files(self, ext='', recursive=False):
        """
        The files below the folder, as a list.

        The list is materialized rather than yielded: a rule removes the files
        it reads, and a walk that meets a file it has just removed is IO a rule
        should not pay.

        Args:
            ext (str): Only the files with this extension, every file when it
                is empty. Defaults to ''
            recursive (bool): True to descend into the subfolders. Defaults to
                False

        Returns:
            list[CleanupPath]: Files below the folder, of the same root
        """
        return self.root.iter_files(self, ext=ext, recursive=recursive)

    def iter_folders(self, recursive=False):
        """
        The folders below the folder, as a list.

        Args:
            recursive (bool): True to descend into the subfolders. Defaults to
                False

        Returns:
            list[CleanupPath]: Folders below the folder, of the same root, a
                folder before its subfolders
        """
        return self.root.iter_folders(self, recursive=recursive)

    def must_exist(self):
        """
        Declare the file as one the runtime reads.

        The cleanup must not remove it: a path the tree does not hold after the
        rules ran is reported in CleanupRoot.missing and the caller decides
        what a missing file means (the release build prints the report, the
        pack server logs a warning).

        Returns:
            CleanupPath: Self
        """
        self.root.must_exist(self)
        return self


class CleanupRoot:
    """
    The tree a cleanup rule runs on.

    The root owns the state of one cleanup and the path the rules are called
    with; a subclass answers the operations on the tree itself.

    Attributes:
        path (CleanupPath): The root path of the tree
        installed (dict[str, str]): PEP 503 name -> version of the
            distributions the tree holds, empty for a tree that is not a
            site-packages folder
        removed (list[str]): Paths the rules removed, in the order removed
        missing (list[str]): Paths a rule declared with must_exist() that the
            tree does not hold
    """

    def __init__(self, path=''):
        """
        Args:
            path (str | PathStr): Path of the root
        """
        self.path = CleanupPath(path, self)
        self.installed = {}
        self.removed = []
        self.missing = []

    def exists(self, path):
        """
        Args:
            path (CleanupPath): Path inside the tree

        Returns:
            bool: True when the path is an entry of the tree
        """
        raise NotImplementedError

    def remove_file(self, path):
        """
        Args:
            path (CleanupPath): Path of the file, inside the tree

        Returns:
            bool: True when the file was removed
        """
        raise NotImplementedError

    def remove_folder(self, path, may_symlinks=True):
        """
        Args:
            path (CleanupPath): Path of the folder, inside the tree
            may_symlinks (bool): Whether the folder may be a symlink

        Returns:
            bool: True when something of the folder was removed
        """
        raise NotImplementedError

    def iter_files(self, folder, ext='', recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate
            ext (str): Only the files with this extension
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Files below the folder
        """
        raise NotImplementedError

    def iter_folders(self, folder, recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Folders below the folder
        """
        raise NotImplementedError

    def must_exist(self, path):
        """
        Args:
            path (CleanupPath): Path the rule requires
        """
        raise NotImplementedError


class FolderRoot(CleanupRoot):
    """
    A folder of the file system as the root of a cleanup.

    A removal is the removal of the file system and prints the line the
    release build has always printed (`rmtree ...` / `remove ...`), so the log
    of a build is the record of what the rules took out of it.

    With dry_run the rules run as a plan: nothing is removed, the paths are
    still checked and recorded, and the caller reports them. A plan is how the
    rules are verified against a reference installation (a python of
    py38deps, a release folder) without touching it.

    Attributes:
        dry_run (bool): True when nothing is removed from the folder
    """

    def __init__(self, root, dry_run=False):
        """
        Args:
            root (str | PathStr): Path of the folder. It does not have to
                exist: a rule of a distribution that is not installed finds
                nothing and removes nothing
            dry_run (bool): True to record the removals without doing them.
                Defaults to False
        """
        super().__init__(PathStr.new(root))
        self.dry_run = dry_run
        # the distributions of the folder, read on the first access. The
        # mapping CleanupRoot.__init__ set is the one of a root that holds no
        # distribution: the read is deferred to the first question about it
        self._installed = None

    @property
    def installed(self):
        """
        The distributions installed in the folder, see
        installed_distributions().

        Returns:
            dict[str, str]: PEP 503 name -> version
        """
        if self._installed is None:
            self._installed = installed_distributions(self.path)
        return self._installed

    @installed.setter
    def installed(self, installed):
        """
        Args:
            installed (dict[str, str] | None): Distributions of the folder,
                None to read them from the folder on the next access
        """
        # CleanupRoot.__init__ assigns the empty mapping of a root that holds
        # no distribution: keeping it would skip the read of the folder
        self._installed = installed

    def exists(self, path):
        """
        Args:
            path (CleanupPath): Path of the entry

        Returns:
            bool: True when the path exists on the file system
        """
        return os.path.exists(path)

    def remove_file(self, path):
        """
        Args:
            path (CleanupPath): Path of the file

        Returns:
            bool: True when the file is (or would be) removed
        """
        if self.dry_run:
            if not os.path.isfile(path):
                return False
            print(f'remove {path}')
            self.removed.append(str(path))
            return True
        if rm(path):
            self.removed.append(str(path))
            return True
        return False

    def remove_folder(self, path, may_symlinks=True):
        """
        Args:
            path (CleanupPath): Path of the folder
            may_symlinks (bool): Whether the folder may be a symlink

        Returns:
            bool: True when the folder is (or would be) removed
        """
        if self.dry_run:
            if not os.path.isdir(path):
                return False
            print(f'rmtree {path}')
            self.removed.append(str(path))
            return True
        if folder_rmtree(path, may_symlinks=may_symlinks):
            print(f'rmtree {path}')
            self.removed.append(str(path))
            return True
        return False

    def iter_files(self, folder, ext='', recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate
            ext (str): Only the files with this extension
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Files below the folder
        """
        return [
            CleanupPath(path, self)
            for path in _iter_files(folder, ext=ext, recursive=recursive)
        ]

    def iter_folders(self, folder, recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Folders below the folder, a folder before its
                subfolders
        """
        return [
            CleanupPath(path, self)
            for path in _iter_folders(folder, recursive=recursive)
        ]

    def must_exist(self, path):
        """
        Record the path when it is not in the folder.

        Args:
            path (CleanupPath): Path the rule requires
        """
        if not os.path.exists(path):
            self.missing.append(str(path))


class TreeRoot(CleanupRoot):
    """
    The install tree of a wheel as the root of a cleanup.

    The tree is the mapping the pack of a distribution is built from
    (PackWheel.tree), {path relative to site-packages: file}: a removal drops
    the entries and the pack never carries them. The paths are the relative
    paths of the pack records, the root itself is the empty path.

    Attributes:
        tree (dict[str, Any]): The install tree, mutated in place by the
            removals
    """

    def __init__(self, tree, name='', version=''):
        """
        Args:
            tree (dict[str, Any]): Install tree of a wheel, {path: file}
            name (str): Name of the distribution the tree belongs to, any case
                and separator style. Defaults to ''
            version (str): Version of the distribution. Defaults to ''
        """
        super().__init__('')
        self.tree = tree
        if name:
            self.installed = {normalize_name(name): version}

    def exists(self, path):
        """
        Args:
            path (CleanupPath): Path inside the tree

        Returns:
            bool: True when a file of the tree is at the path or below it
        """
        path = str(path)
        if not path:
            return True
        if path in self.tree:
            return True
        prefix = f'{path}/'
        return any(key.startswith(prefix) for key in self.tree)

    def remove_file(self, path):
        """
        Args:
            path (CleanupPath): Path of the file

        Returns:
            bool: True when the file was in the tree
        """
        path = str(path)
        if path not in self.tree:
            return False
        del self.tree[path]
        self.removed.append(path)
        return True

    def remove_folder(self, path, may_symlinks=True):
        """
        Args:
            path (CleanupPath): Path of the folder
            may_symlinks (bool): Ignored, an install tree holds no link

        Returns:
            bool: True when at least one file was below the folder
        """
        prefix = f'{path}/'
        keys = [key for key in self.tree if key.startswith(prefix)]
        for key in keys:
            del self.tree[key]
        self.removed.extend(keys)
        return bool(keys)

    def iter_files(self, folder, ext='', recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate, the root for the whole
                tree
            ext (str): Only the files with this extension
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Files below the folder, in the order of the
                tree
        """
        # the prefix and its length are the same for every key: the keys are
        # cut at a fixed offset, no slice of the prefix is built per file
        folder = str(folder)
        prefix = f'{folder}/' if folder else ''
        start = len(prefix)
        out = []
        for key in self.tree:
            if prefix and not key.startswith(prefix):
                continue
            # a direct file of the folder has no separator behind the prefix:
            # the check reads the key at a fixed offset, it builds no slice of
            # the prefix for every key of the tree
            if not recursive and key.find('/', start) != -1:
                continue
            if ext and not key.endswith(ext):
                continue
            out.append(CleanupPath(key, self))
        return out

    def iter_folders(self, folder, recursive=False):
        """
        Args:
            folder (CleanupPath): Folder to iterate, the root for the whole
                tree
            recursive (bool): True to descend into the subfolders

        Returns:
            list[CleanupPath]: Folders below the folder, in the order of the
                tree, a folder before its subfolders
        """
        # the folders of a key are its path cut at the separators: the scan
        # finds the separators of the key itself, no split and no join per
        # level
        folder = str(folder)
        prefix = f'{folder}/' if folder else ''
        start = len(prefix)
        out = []
        seen = set()
        for key in self.tree:
            if prefix and not key.startswith(prefix):
                continue
            # the deepest separator of the key is the folder the file lies
            # in: a direct file of the folder has none behind the prefix
            end = key.rfind('/')
            if end < start:
                continue
            if not recursive:
                # the immediate folder below, the separator behind the prefix
                candidate = key[:key.find('/', start)]
                if candidate not in seen:
                    seen.add(candidate)
                    out.append(candidate)
                continue
            # the folders of the tree are added from the shallowest one down,
            # so a folder already recorded means every folder above it is
            # recorded too and the key has nothing left to add
            if key[:end] in seen:
                continue
            index = key.find('/', start)
            while index != -1:
                candidate = key[:index]
                if candidate not in seen:
                    seen.add(candidate)
                    out.append(candidate)
                index = key.find('/', index + 1)
        return [CleanupPath(path, self) for path in out]

    def must_exist(self, path):
        """
        Record the path when the tree does not hold it.

        Args:
            path (CleanupPath): Path the rule requires
        """
        path = str(path)
        if path in self.tree:
            return
        prefix = f'{path}/'
        if any(key.startswith(prefix) for key in self.tree):
            return
        self.missing.append(path)
