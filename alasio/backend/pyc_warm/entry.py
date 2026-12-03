# =============================================================================
# PROCESS BOUNDARY -- module-level imports must stay stdlib-only.
#
# This module is the warmup spawn target: the backend process imports it at
# startup (pyc_warm.manager holds the target here) and the warmup process
# imports it to deserialize the pickled target. Every alasio import here must
# be a local import (inside pyc_warm_entry), or the backend would load the
# warmup runtime just to be able to spawn it.
# =============================================================================

# Warmup process entry point.
#
# The warmup compiles the pyc files that the first import after an update would
# otherwise compile, see alasio.deploy.pyc_warm. It runs in a process of its own,
# spawned the way a worker is, and a failure of the run is a report rather than
# an error of the backend: an environment that can not be warmed runs exactly
# like an environment that was never warmed.
#
# This file only prepares the process -- its root, its bytecode writing, its
# logger -- and hands over to the warmup runtime: what a run does and what the
# pipe carries is the business of alasio.backend.pyc_warm.runner.

import sys


def pyc_warm_entry(mod_name, config_name, child_conn, project_root='', mod_root='', path_main=''):
    """
    Prepare this process and warm the release it is given.

    The arguments are the ones of every child the manager spawns, see
    WorkerManager._spawn_process: a warmup is not a mod of a config, so it takes
    the two names of the run and the project root, and leaves the mod folder and
    the entry file empty.

    The interpreter is the one of the backend, and a spawn child keeps the
    optimization level of its parent, see multiprocessing.spawn: the pyc files
    written here are named for the interpreter the workers run, which is the
    whole point of running the warmup inside this chain.

    Args:
        mod_name (str): Name of the entry, the name of the warmup run
        config_name (str): Unused, the warmup has no config
        child_conn (Connection): Pipe connection to the backend process
        project_root (str): Project root, set as env.PROJECT_ROOT, where the
            mods of the release declare themselves
        mod_root (str): Unused, the warmup scans every mod of the root
        path_main (str): Unused, the warmup runs no mod entry file
    """
    from alasio.ext import env

    if project_root:
        env.set_project_root(project_root)

    if sys.dont_write_bytecode:
        # py_compile writes the files whatever this flag says, it is the
        # modules the run imports itself that would be compiled again
        sys.dont_write_bytecode = False

    from alasio.logger import logger

    # The warmup is a background optimization and writes no line of its own.
    # It must above all not open the log file of the release: a spawn child
    # inherits sys.argv from the supervisor, so the file it would derive is
    # the one gui.py is writing at this very moment
    logger.mute(all=True)

    # Imported here, not at module level: only this child needs the runtime,
    # and only once the root above is set (the scope reads the mods from
    # env.PROJECT_ROOT, so the root must be in force before any of it loads)
    from alasio.backend.pyc_warm.runner import main

    main(child_conn)
