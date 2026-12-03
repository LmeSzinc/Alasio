"""
The .dist-info directory of an installed distribution, PEP 376.

An uninstallation removes the files the RECORD lists, together with the
bytecode python wrote for their sources (see DistInfo.uninstall_paths), and
a directory only when it becomes empty, so the files of an other distribution
sharing a directory are never removed. The removal is best effort: a file that
can not be removed is left.

The removal is bounded by the environment of the distribution: a recorded
path outside of it is refused, the RECORD is not trusted. The installation
uses the same boundary check for the members of a wheel, a member named
"../../evil.py" would be installed outside of the install scheme
(assert_inside).

A RECORD that can not be read, not UTF-8 or not a csv file, is no file list
either: the uninstallation is refused and the distribution is left in place
(see DistInfo.uninstall).
"""
import csv
import os

from alasio.backport import removesuffix
from alasio.deploy.simple_pip.pyc import PYC_SUFFIX, PYCACHE
from alasio.deploy.simple_pip.python_probe import prefix_of
from alasio.deploy.simple_pip.whl_record import RecordEntry, RecordManager
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.logger import logger

# Bytecode of a source file: next to it (the layout of python 2) or below
# __pycache__ (PEP 3147)
PYC_SUFFIXES = (PYC_SUFFIX, '.pyo')


def is_inside(root, path):
    """
    Check that a path is inside a directory.

    The paths are normalized and compared at a separator boundary, so
    "/env/x2" is not inside "/env/x". The root "/" of POSIX holds every
    absolute path.

    Args:
        root (str): Directory the path has to be in
        path (str): Path to check

    Returns:
        bool: True if path is root or a path below it
    """
    root = to_posix(os.path.normpath(root))
    path = to_posix(os.path.normpath(path))
    return subpath_to(path, root) is not None


def assert_inside(root, path):
    """
    Check that a path is inside a directory.

    The members of a wheel are not trusted, a member named "../../evil.py"
    would be installed outside of the install scheme. pip rejects such wheels
    the same way (assert_no_path_traversal in pip's wheel.py).

    Args:
        root (str): Directory the files of the wheel may be installed to
        path (str): Target path of a wheel member

    Raises:
        ValueError: If path is not inside root
    """
    if not is_inside(root, path):
        path = to_posix(os.path.normpath(path))
        raise ValueError(f'File of the wheel is outside of the install directory: {path}')


class DistInfo:
    """
    The .dist-info directory of an installed distribution, PEP 376.

    Files are deleted the way pip deletes them: the files recorded in the
    RECORD are removed, together with the bytecode python may have written
    for them (see uninstall_paths), and a directory is removed only when it
    becomes empty, so the files of an other distribution sharing a directory
    are never removed. The removal is best effort, a file that can not be
    removed is left.

    Attributes:
        dist_info (PathStr): Path of the .dist-info directory
        site_packages (PathStr): Path of the site-packages directory
        prefix (PathStr): Path of the environment root
    """

    def __init__(self, dist_info, prefix=None):
        """
        Args:
            dist_info (str | PathStr): Path of the .dist-info directory
            prefix (str | PathStr): Root of the python environment, the base
                of the install scheme. Defaults to None, derived from the
                layout of site-packages (see prefix_of)
        """
        self.dist_info = PathStr.new(dist_info)
        self.site_packages = self.dist_info.uppath()
        if prefix is None:
            self.prefix = prefix_of(self.site_packages)
        else:
            self.prefix = PathStr.new(prefix)

    @cached_property
    def top_level_list(self):
        """
        Top level names of the distribution, read from top_level.txt.

        Informational, the file is not written by all build backends, use
        the RECORD to know the files of the distribution.

        Returns:
            list[str]: Import names, top level only, posix style
        """
        file = self.dist_info / 'top_level.txt'
        try:
            content = file.atomic_read_text()
        except FileNotFoundError:
            return []

        out = []
        for row in content.splitlines():
            # adodbapi
            # win32\lib\afxres
            if not row:
                continue
            row = to_posix(row)
            out.append(row)
        return out

    @cached_property
    def record_list(self) -> "dict[str, RecordEntry]":
        """
        The recorded files of the distribution, PEP 376.

        A RECORD that can not be read is not swallowed here: the caller
        decides whether an unreadable file list is an error (see uninstall).

        Returns:
            dict[str, RecordEntry]: key is the path of the RECORD entry,
                relative to site-packages

        Raises:
            UnicodeDecodeError: If the RECORD is not UTF-8
            csv.Error: If the RECORD is not a csv file, e.g. it holds a NUL
                byte, which no path of an installation can hold
        """
        file = self.dist_info / 'RECORD'
        try:
            content = file.atomic_read_bytes()
        except FileNotFoundError:
            return {}

        record = RecordManager()
        record.load_bytes(content)
        return record.entries

    def resolve_path(self, path):
        """
        Resolve a path of a RECORD entry against site-packages.

        The paths of a RECORD are relative to site-packages, PEP 376, files
        installed outside of it, e.g. scripts, are recorded with "../..".

        Args:
            path (str): Path of a RECORD entry

        Returns:
            PathStr: Absolute posix path
        """
        return PathStr.new(os.path.abspath(os.path.join(self.site_packages, to_posix(path))))

    @cached_property
    def record_paths(self) -> "dict[str, PathStr]":
        """
        The recorded paths resolved against site-packages.

        The paths are not checked against the disk: a RECORD lists files,
        PEP 376, and removing a file that is already gone is cheaper than
        the stat() of every entry.

        Returns:
            dict[str, PathStr]: key is the path of the RECORD entry,
                value is the absolute path of the file
        """
        return {path: self.resolve_path(path) for path in self.record_list}

    @cached_property
    def uninstall_paths(self) -> "list[PathStr]":
        """
        The files an uninstallation removes: the recorded files and the
        bytecode python wrote for their sources.

        The RECORD lists the files of the installation (PEP 376), the .pyc
        of a source is not always among them: a source left uncompiled by
        the installation is compiled by the interpreter reading it, and a
        RECORD written by an other tool may not list bytecode at all.
        Removing the sources leaves the bytecode stale, it is removed too:

            demo/core.py -> demo/core.pyc, demo/core.pyo (next to the source)
            demo/core.py -> demo/__pycache__/core.<anything>.pyc (PEP 3147)

        The __pycache__ files are matched by the name of the source, not by
        the cache tag of an interpreter: the whole distribution goes away,
        the bytecode of every interpreter it was imported by is stale. A
        file of an other source sharing the folder is not matched and is
        kept, e.g. "other.cpython-311.pyc" stays for a "demo/other.py".

        A file next to the source is listed only when it exists: the
        directories to remove are derived from this list too (see
        folder_to_delete), a directory holding no file to remove would be
        probed for nothing. Each folder is listed once, through the folder
        itself (see PathStr.iter_files): the sources of a distribution share
        their folders, and a folder of a large package holds many of them,
        so the listing answers the bytecode next to every source and the
        bytecode cached below its __pycache__ without a stat() per
        candidate.

        Returns:
            list[PathStr]: Absolute paths of the files to remove, the
                recorded files first
        """
        out = list(self.record_paths.values())
        known = set(out)
        sources = [path for path in out if path.suffix == '.py']

        # One listing per folder: the files of a folder of sources answer
        # the bytecode next to each of them, the files of its __pycache__
        # answer the bytecode cached below. A symlink is followed like
        # os.path.exists() does, the removal unlinks the link itself and
        # keeps its target. The listings are sorted, the removal order and
        # the RECORD derived from it do not depend on the order of the disk.
        folders = {path.uppath() for path in sources}
        siblings = {
            folder: sorted(folder.iter_files(follow_symlinks=True))
            for folder in folders
        }
        caches = {
            folder: sorted((folder / PYCACHE).iter_files(follow_symlinks=True))
            for folder in folders
        }

        for path in sources:
            stem = path.stem
            # A file named ".py" of the wheel has no module name, it has no bytecode
            if not stem:
                continue
            folder = path.uppath()
            # Bytecode next to the source, the layout before PEP 3147
            candidates = [
                sibling
                for sibling in siblings[folder]
                if sibling.stem == stem and sibling.suffix in PYC_SUFFIXES
            ]
            # Bytecode cached below __pycache__, of any interpreter and of
            # any optimization level, the source it was compiled from goes
            # away
            candidates += [
                cached
                for cached in caches[folder]
                if cached.name.startswith(f'{stem}.') and cached.suffix in PYC_SUFFIXES
            ]
            for candidate in candidates:
                if candidate in known:
                    continue
                known.add(candidate)
                out.append(candidate)
        return out

    @cached_property
    def folder_to_delete(self) -> "list[PathStr]":
        """
        The directories of the distribution, the deepest first.

        Every directory holding a file to remove is listed (see
        uninstall_paths), the removal of the files empties the deepest
        directories first, os.rmdir() then removes them from the deepest to
        the shallowest. A directory that is not empty, e.g. one holding a
        file of an other distribution or a file created after the
        installation, is left as is, the removal is best effort.

        The directories outside of site-packages holding the files
        installed outside of it, e.g. Scripts, are listed too. site-packages
        itself and the root of the environment are never removed.

        Returns:
            list[PathStr]: Paths of the directories
        """
        site_packages = self.site_packages
        prefix = self.prefix
        out = set()
        for path in self.uninstall_paths:
            folder = path.uppath()
            # The prefix is a directory of the environment, the root "/" of a
            # POSIX environment included: subpath_to() checks the boundary at
            # a separator, a plain f'{prefix}/' would build "//" for the root
            # and then no directory would be inside of it
            while (
                folder != site_packages
                and folder != prefix
                and subpath_to(folder, prefix) is not None
            ):
                out.add(folder)
                folder = folder.uppath()
        # The longest path is the deepest directory, it has to be removed first
        return sorted(out, key=len, reverse=True)

    @property
    def name(self):
        """
        Name of the distribution of the .dist-info directory.

        "demo-1.0.dist-info" gives "demo", PEP 427 replaces the hyphens of
        a name with underscores in the directory name.

        Returns:
            str: Name of the distribution
        """
        return removesuffix(self.dist_info.name, '.dist-info').rpartition('-')[0]

    def uninstall(self):
        """
        Remove the files of the distribution.

        The files to remove are the recorded ones and the bytecode python
        wrote for their sources, see uninstall_paths. The removal is best
        effort: a file that can not be removed, e.g. a file held by a
        running process, is left, and a directory is only removed when it
        is empty, so the files of an other distribution sharing a directory
        are never removed.

        A recorded path outside of the environment is refused: the RECORD is
        not trusted, a damaged or modified one may hold "../../../x" and
        removing it would delete a file that does not belong to the
        distribution. pip bounds the removal the same way (the _permitted()
        check of UninstallPathSet).

        A RECORD that can not be read, not UTF-8 or not a csv file, is no
        file list: the distribution can not name its files, so it is left in
        place and the removal is refused, like a distribution without a
        RECORD. Removing the files of a list that failed to parse would be
        guessing.

        Returns:
            tuple[int, int] | None: Number of files and directories removed,
                None if the distribution has no RECORD of its files or the
                RECORD can not be read, pip refuses to uninstall such a
                distribution as well ("no RECORD file was found")
        """
        try:
            record_list = self.record_list
        except (UnicodeDecodeError, csv.Error) as e:
            logger.warning(f'Cannot uninstall {self.name}: the RECORD can not be read, {e}')
            return None

        if not record_list:
            if (self.dist_info / 'RECORD').exists():
                logger.warning(f'Cannot uninstall {self.name}: the RECORD lists no file')
            else:
                logger.warning(f'Cannot uninstall {self.name}: no RECORD file, unknown files of the package')
            return None

        files = 0
        for path in self.uninstall_paths:
            if not is_inside(self.prefix, path):
                logger.warning(
                    f'Not removing {path} of {self.name}: '
                    f'outside of the environment {self.prefix}')
                continue
            try:
                if path.file_remove():
                    files += 1
            except OSError:
                # A file that can not be removed is left, the removal is best effort
                continue
        folders = 0
        for folder in self.folder_to_delete:
            if folder.folder_rmtree_empty():
                folders += 1
        return files, folders
