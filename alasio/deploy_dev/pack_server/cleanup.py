"""
The files one run used, and the removal of everything else in its workspace.

A server that stages a generation in a workspace keeps only what the run
declared: every step touches the files it read or wrote, and the cleanup
removes every other entry of the tree. The rule (a path relative to the
workspace, touched or gone) and the removal (CleanupByPreserved: a folder that
holds no touched file goes whole) live here, so every channel that stages a
generation shares one implementation instead of a copy.

Usage:
    from alasio.deploy_dev.pack_server.cleanup import WorkspaceCleanup

    cleanup = WorkspaceCleanup(workspace)
    cleanup.touch(zip_file)
    cleanup.run()
"""

import functools
import os

from alasio.deploy_dev.pack_server import progress
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_remove, folder_rmtree_empty
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.ext.path.cleanup import CleanupByPreserved
from alasio.ext.path.validate import validate_filepath
from alasio.logger import logger


class WorkspaceCleanup:
    """
    The files one run used, and the removal of everything else in its workspace.

    The record is keyed by the path relative to the workspace, so a channel is
    free to move its tree: the rule that decides what a run keeps is one rule,
    read from one place, and the removal (CleanupByPreserved, a folder that
    holds no touched file goes whole) cannot drift between the channels that
    stage a generation.
    """

    def __init__(self, workspace):
        """
        Args:
            workspace (str | PathStr): Folder of the channel. It does not have
                to exist yet: the first run creates it
        """
        # normalized once: touch() and run() compare and join paths in the '/'
        # form, and the name is used in the messages of both
        self.workspace = PathStr.new(workspace)
        # the paths of this run, relative to the workspace, see touch()
        self._touched = set()

    def touch(self, file):
        """
        Record a file this run uses, so run() keeps it.

        Every step touches what it reads or writes: a pack it built or kept, a
        wheel of a cache, an index page, the barrier. run() removes every file
        of the workspace that was not touched, so a step that forgets a file
        loses it on the next cleanup.

        Args:
            file (str | PathStr): Absolute path of the file, below the
                workspace or below a folder it names, e.g. the cache folder of
                a version

        Raises:
            ValueError: If the path is not a file of the workspace: the
                workspace itself, a path of another tree, a relative path, or a
                name the path rules of the project refuse (a '..' segment, a
                reserved name of another system, a character a mirror or a
                filesystem cannot carry). The check is
                validate_filepath() of alasio.ext.path, the rule the rest of the
                project validates a path with. A step that names such a path is
                broken, and the record of it would either keep a folder of the
                tree whole (the workspace itself is the preserved path of
                everything) or carry an entry a manifest cannot answer (a mirror
                resolves the entries relative to the workspace, '../other/x'
                would name a key outside the prefix of the channel). The error
                is raised rather than logged so the defect is fixed where it is
                introduced: the cleanup of the next run would otherwise hide it
        """
        # the paths of the flow are normalized ('/'), subpath_to() answers the
        # part below the workspace and None for a path that is not below it
        path = to_posix(str(file))
        relative = subpath_to(path, to_posix(str(self.workspace)))
        # None: not below the workspace. '': the workspace itself, which would
        # preserve every file of the tree from the cleanup. Neither is a file
        # of the run
        if not relative:
            raise ValueError(
                f'Touched path is not a file of the workspace of "{self.workspace.name}": '
                f'"{path}"'
            )
        # a string prefix is not enough: '../other/x' is below the workspace
        # by prefix and resolves outside of it, and a name a filesystem of
        # another system cannot carry has no key of its own on a mirror
        try:
            validate_filepath(relative)
        except ValueError as e:
            raise ValueError(
                f'Touched path is not a file of the workspace of "{self.workspace.name}": '
                f'"{path}": {e}'
            ) from e
        self._touched.add(relative)

    def touched(self):
        """
        The paths this run declared, relative to the workspace.

        Returns:
            set[str]: '/'-separated paths relative to the workspace, a copy, as
                run() reads them
        """
        return set(self._touched)

    def run(self):
        """
        Remove every file and folder of the workspace nobody touched.

        The set of touched files is the whole truth of a run: a version that
        slid out of a window, a wheel of a pin that left the provided set, the
        folder of a pack renamed away, the page of a version no step reads
        anymore. A folder that holds no touched file is removed as a whole,
        without walking it, see CleanupByPreserved: the parts of the cache and
        of the published folders the run did not use cost one removal and no
        per file IO.

        The removal runs once, after the version is published, so a failed run
        never deletes a file a client still needs. The workspace is the only
        tree of the run: the log folder lives in the run directory, next to the
        config, and is never part of it.

        The removal never raises: the version is published by the time it runs,
        so an entry the file system refuses to remove is a leftover of the
        workspace, not a failed publication. Such an entry is logged as a
        warning and left to the next run, see _remove_stale_entry.

        Returns:
            int: Number of files and folders removed. An entry that was already
                gone counts as removed: the target of the removal is that the
                path does not exist any more, whatever removed it
        """
        cleaner = CleanupByPreserved()
        # the tree first, then what the run preserves, see CleanupByPreserved:
        # a preserved path drops the registered entries of its own name
        files, folders, blocked = _read_tree(self.workspace)
        cleaner.register_file(files)
        cleaner.register_folder(folders)
        # a folder the walk could not list is preserved with its content: the
        # cleanup knows nothing about what it holds, and a folder that can not
        # be read is not a folder the run stopped using
        cleaner.register_preserved_folder(blocked)
        cleaner.register_preserved(
            {self.workspace.joinpath(path) for path in self._touched})
        # the answer is depth first, a file before its folder and a branch as
        # one unit: the removal runs in its order, a folder that still holds a
        # file is kept
        entries = list(cleaner.get_cleanup_entries())
        total = len(entries)
        removed = 0
        failed = 0
        # a file before its folder: the removal runs in the order of the
        # report, and a folder that still holds a file is kept
        for number, (path, is_dir) in enumerate(entries, start=1):
            # the line is written in on_progress right before the removal of the
            # entry starts, like a store delete reports its request, so a
            # failed removal is followed by its warning before the next entry
            on_progress = functools.partial(
                _report_entry, self.workspace, path, is_dir, 'DEL', number, total)
            if _remove_stale_entry(self.workspace, path, is_dir, on_progress=on_progress):
                removed += 1
            else:
                failed += 1
        summary = (
            f'Cleaned up "{self.workspace.name}": '
            f'{len(self._touched)} files kept, {removed} removed')
        if failed:
            summary += f', {failed} left to the next run'
        logger.info(summary)
        return removed

    def plan(self):
        """
        The entries run() would remove, without removing anything.

        The walk and the rule are the ones of run(), so the plan of a run cannot
        name a different set: only the removal is left out. It writes nothing,
        and a folder it could not list is reported the way run() reports it, as
        a warning, and preserved with its content.

        Returns:
            list[tuple[str, bool]]: (absolute path, is_dir), depth first
        """
        return list(self._entries())

    def _entries(self):
        """
        The entries of the cleanup, depth first.

        Returns:
            list[tuple[str, bool]]: (absolute path, is_dir), the files before
                the folders that hold them
        """
        cleaner = CleanupByPreserved()
        # the tree first, then what the run preserves, see CleanupByPreserved:
        # a preserved path drops the registered entries of its own name
        files, folders, blocked = _read_tree(self.workspace)
        cleaner.register_file(files)
        cleaner.register_folder(folders)
        # a folder the walk could not list is preserved with its content: the
        # cleanup knows nothing about what it holds, and a folder that can not
        # be read is not a folder the run stopped using
        cleaner.register_preserved_folder(blocked)
        cleaner.register_preserved(
            {self.workspace.joinpath(path) for path in self._touched})
        return list(cleaner.get_cleanup_entries())


def report_removal(workspace, entries, dry_run=False):
    """
    Log the entries of a removal plan, one line of the progress report each.

    The line is the one the publication writes for the keys it retires, so a
    run and its plan read the same way: `DEL     3/12              c1/stale.zip`,
    `WOULD DEL` for a plan, a folder carrying the folder mark. A local entry
    carries no size: the cleanup removes what the walk named and takes no stat
    per entry for its report, while the size column stays as blank placeholder
    spaces to keep the keys aligned.

    A run does not call this for its entries: WorkspaceCleanup.run() logs each
    line through the on_progress of the entry right before its removal starts,
    so a failed removal is reported after its own line, not after the plan.

    Args:
        workspace (str | PathStr): Folder the keys are relative to
        entries (Iterable[tuple[str, bool]]): (absolute path, is_dir), the
            order WorkspaceCleanup answers
        dry_run (bool): Report the removal without doing it. Defaults to False
    """
    action = 'WOULD DEL' if dry_run else 'DEL'
    entries = list(entries)
    total = len(entries)
    for number, (path, is_dir) in enumerate(entries, start=1):
        _report_entry(workspace, path, is_dir, action, number, total)


def _report_entry(workspace, path, is_dir, action, number, total):
    """
    Log one entry of a removal, as a line of the progress report.

    The line carries no size: the entry is already named by the walk and its
    removal is the work, a stat per entry for the report would be IO the
    removal does not need. progress.step() keeps the size column as blank
    placeholder spaces, so the key stays aligned with lines that carry a size.

    Args:
        workspace (str | PathStr): Folder the key is relative to
        path (str): Absolute path of the entry
        is_dir (bool): True for a folder, False for a file
        action (str): 'DEL' or 'WOULD DEL'
        number (int): Entry number, starting at 1
        total (int): Number of entries of the removal
    """
    progress.step(
        action, progress.key_of(workspace, path), None,
        note='folder' if is_dir else '', number=number, total=total)


def _remove_stale_entry(workspace, path, is_dir, on_progress=None):
    """
    Remove one entry of the cleanup plan, without raising.

    The cleanup runs after the version is published, so a removal that fails
    must not fail the run: the pack of the new version is already on the disk
    and the barrier serves it, the entry is a leftover of the workspace that
    the next run retries. The filesystem is the one source of failures here:
    Windows refuses to unlink a file another process opened (WinError 32, a
    local server reading the pack, an antivirus, an editor), a folder may be
    filled by a concurrent writer after the scan, a mount may disappear.

    An entry that is already gone is not a failure: the target of the removal
    is that the path does not exist any more, not that this call is the one
    that unlinked it. That is the difference between the two `False` answers
    the helpers of alasio.ext.path.atomic give — `folder_rmtree_empty()`
    answers False both for a folder that is not empty and for one it could not
    remove — so the entry is looked up once after a `False`.

    Args:
        workspace (str | PathStr): Folder the entry is relative to, the key a
            message names it by
        path (str): Absolute path of the entry
        is_dir (bool): True to remove an empty folder, False for a file
        on_progress (Callable[[], None]): Called once immediately before the
            removal of the entry is attempted. None when the caller needs no
            progress. Defaults to None

    Returns:
        bool: True when the path is gone, False when it is still there, which
            is logged as a warning and left to the next run
    """
    kind = 'folder' if is_dir else 'file'
    key = progress.key_of(workspace, path)
    if on_progress is not None:
        on_progress()
    try:
        if is_dir:
            removed = folder_rmtree_empty(path)
        else:
            removed = file_remove(path)
    except FileNotFoundError:
        # the entry vanished between the scan and the removal: the target of
        # the removal is reached, whoever removed it
        return True
    except OSError as e:
        # a file a process of Windows still holds open, a folder that does not
        # allow the removal, a broken mount
        logger.warning(f'Failed to remove stale {kind} "{key}": {e}')
        return False
    if removed:
        return True
    # False means "nothing was removed", not "the path is still there": the
    # entry is either gone (a concurrent writer removed it) or it was kept (a
    # folder a concurrent writer filled, a removal the filesystem refused)
    if _is_missing(path):
        return True
    logger.warning(f'Failed to remove stale {kind} "{key}"')
    return False


def _is_missing(path):
    """
    Whether a path has no entry any more, after a removal answered False.

    lstat() is used rather than stat(): the question is whether the directory
    entry exists, not whether the file it points to does. A path that cannot be
    looked up at all is reported as present, so the caller logs the removal as
    a failure and the next run retries it.

    Args:
        path (str): Absolute path

    Returns:
        bool: True when the path is gone
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _read_tree(root):
    """
    Read the paths of the files and of the folders of a tree, in one walk.

    The paths are absolute and '/'-separated, the form CleanupByPreserved
    registers and answers. One os.scandir per folder, with the DirEntry objects
    it already carries, so the kind of an entry costs no call of its own.

    The walk never raises: it runs after the version is published, so a folder
    the file system refuses to list (an access control list, a scanner holding
    the folder, a network mount that went away) must not undo the publication.
    The folders to read are a stack rather than a recursion, so the failure of
    one folder is answered where it happens and the other folders are still
    read: an error inside a generator like iter_entry() unwinds the whole walk
    with it.

    Args:
        root (str): Root folder of the tree

    Returns:
        tuple[list[str], list[str], list[str]]: Absolute paths of the files, of
            the folders, and of the folders that could not be listed. The
            content of a blocked folder is unknown: the caller keeps the folder
            with everything below it
    """
    files = []
    folders = []
    blocked = []
    pending = [str(root)]
    while pending:
        folder = pending.pop()
        try:
            entries = os.scandir(folder)
        except (FileNotFoundError, NotADirectoryError):
            # the folder vanished between its listing and this walk, or the
            # entry is not a folder any more: nothing of it is left to read. A
            # vanished folder is the tree of a previous run, and its parent is
            # removed if the removal left it empty
            continue
        except OSError as e:
            logger.warning(
                f'Failed to list the folder of the workspace "{progress.key_of(root, folder)}": {e}')
            blocked.append(folder.replace(os.sep, '/'))
            continue
        # os.scandir() holds an OS level directory handle, close it before the
        # next folder is read
        with entries:
            for entry in entries:
                path = entry.path.replace(os.sep, '/')
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    # the entry vanished, or its kind cannot be read: it is not
                    # a file of the tree this run knows, and a path that cannot
                    # be read is not a path the removal can act on
                    continue
                if is_dir:
                    folders.append(path)
                    pending.append(entry.path)
                else:
                    files.append(path)
    return files, folders, blocked
