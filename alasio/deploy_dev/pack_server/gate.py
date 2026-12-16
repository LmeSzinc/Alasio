"""
Guard of the run directory of the pack server.

The pack server clones the repos to pack into its run directory and writes
the packs and the configs there, so it must run in a directory that belongs
to it:

- not the alasio library itself, the workspace, the packs and the configs
  would end up in the source tree of the library
- not a mod (a game script like AzurLaneAutoScript), the folder layout of
  the pack server would mix with the files of the script, and the config
  folder of the script would be reused by the pack configs

The pack server operates on several repos, so it needs a run directory of
its own instead of the project root of a mod.

The check runs once per process, see init_once: the run directory of the
pack server does not change while it runs, while the guard is called for
every config and every repo. Only the first call does the checks, a later
call is a no-op whatever root it passes, and a check that fails keeps the
next call checking again, see init_once. The undecorated check stays
reachable as ``check_run_dir.__wrapped__`` for a caller that needs every
scenario checked, e.g. the tests.

Usage:
    from alasio.deploy_dev.pack_server.gate import check_run_dir

    check_run_dir()              # the default, env.PROJECT_ROOT
    check_run_dir('D:/AlasPack') # an explicit run directory, the first call wins
"""

import os
import stat

from alasio.backport.once import init_once
from alasio.config.entry.mod_entry import ModEntry
from alasio.ext import env


class RunDirError(ValueError):
    """
    Raised when the run directory of the pack server is not usable
    """


def is_library_dir(root):
    """
    Check whether a folder is the alasio library itself, or inside the library

    Args:
        root (str): Absolute path of the folder

    Returns:
        bool:
    """
    root = os.path.normcase(os.path.realpath(root))
    library = os.path.normcase(os.path.realpath(env.ALASIO_ROOT))
    if root == library:
        return True
    # a folder inside the library
    return root.startswith(library + os.sep)


@init_once
def check_run_dir(root=''):
    """
    Check that the pack server runs in a run directory of its own

    Only the first call of the process does the checks, see the module
    docstring: a later call is a no-op, whatever root it passes.

    Args:
        root (str): Run directory, default to env.PROJECT_ROOT

    Raises:
        RunDirError: If the run directory is not set, does not exist, is the
            alasio library itself or inside it, or is a mod
    """
    if not root:
        root = env.PROJECT_ROOT
    if not root:
        raise RunDirError('Run directory is not set, call env.set_project_root() first')

    try:
        st = os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        raise RunDirError(f'Run directory does not exist: "{root}"')
    if not stat.S_ISDIR(st.st_mode):
        raise RunDirError(f'Run directory is not a folder: "{root}"')

    if is_library_dir(root):
        raise RunDirError(
            f'Cannot run in the alasio library: "{root}", '
            f'the pack server needs a run directory of its own'
        )

    if ModEntry.is_mod(root):
        raise RunDirError(
            f'Cannot run in a mod: "{root}" is a game script that declares a mod entry, '
            f'the pack server needs a run directory of its own'
        )


def _normalized_realpath(path):
    """
    The real path of a folder, normalized for comparison.

    Args:
        path (str): Path to normalize

    Returns:
        str: Case-normalized real path
    """
    return os.path.normcase(os.path.realpath(path))


def _paths_overlap(first, second):
    """
    Check whether two folders are equal or one contains the other.

    Args:
        first (str): First folder
        second (str): Second folder

    Returns:
        bool: True if the two paths overlap
    """
    first = _normalized_realpath(first)
    second = _normalized_realpath(second)
    if first == second:
        return True
    return first.startswith(second + os.sep) or second.startswith(first + os.sep)


def check_work_dir(root, repo_path=''):
    """
    Check that a work directory is usable for the CI entry.

    The work directory holds the generated workspaces, the channel locks and
    the logs of the CI entry. The source checkout and the configuration are
    inputs and must stay untouched, so the work directory may not overlap the
    source repository, may not be the alasio library, and may not be a mod.
    The source repository itself may be a mod: that is the folder CI checks
    out.

    Unlike check_run_dir this check is not cached: it takes the root as an
    argument and a process (or a test) may check more than one folder.

    Args:
        root (str): Work directory of the CI entry
        repo_path (str): Source checkout path, '' when there is none. Defaults
            to ''

    Raises:
        RunDirError: If the work directory is not usable
    """
    if not root:
        raise RunDirError('Work directory is not set')

    try:
        st = os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        # a work directory that does not exist yet is created by the entry
        st = None
    if st is not None and not stat.S_ISDIR(st.st_mode):
        raise RunDirError(f'Work directory is not a folder: "{root}"')

    if is_library_dir(root):
        raise RunDirError(
            f'Cannot use the alasio library as work directory: "{root}", '
            f'the work directory needs to be a folder of its own'
        )

    if ModEntry.is_mod(root):
        raise RunDirError(
            f'Cannot use a mod as work directory: "{root}" declares a mod entry, '
            f'the work directory needs to be a folder of its own'
        )

    if repo_path and _paths_overlap(root, repo_path):
        raise RunDirError(
            f'Work directory overlaps the source repository: "{root}" and "{repo_path}", '
            f'the source checkout must stay read-only'
        )
