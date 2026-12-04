# =============================================================================
# PROCESS BOUNDARY -- the entry has no module-level import at all.
#
# This module is the repair spawn target: the backend imports it to spawn, and
# the spawn child imports it to resolve the pickled target. Every import the
# entry needs must stay a local import (inside config_repair_entry), or the
# backend would load the repair runtime and every model it needs just to be able
# to spawn it.
# =============================================================================

# Repair process entry point.
#
# A backend start repairs every config of the install once: the rows a reader
# would fall back on are written back, so the read path stops paying the repair
# of msgspecerror on every access, and the rows no task declares any more are
# deleted. The work is CPU bound (one decode per row) and it happens after the
# startup work of the backend, so it runs in a process of its own, at the lowest
# priority, one config at a time.
#
# This file only prepares the process -- its root, its role, its logger -- and
# hands over to the repair runtime: what a run does and what the pipe carries is
# the business of alasio.backend.config_repair.runner.


def config_repair_entry(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Prepare this process and repair every job, reporting each one as it ends.

    The arguments are the ones of every child the manager spawns, see
    WorkerManager._spawn_process: the jobs take the place of the mod and the
    config of a worker, and the last two are unused because a repair opens the
    config it is given instead of running an entry file.

    Args:
        jobs (tuple[str, ...]): Config names to repair, in order.
        child_conn (Connection): Pipe to the backend, one result per config.
        project_root (str): Root of the install, set as env.PROJECT_ROOT before
            the loader is imported.
        mod_root (str): Unused, the repair runs no mod entry file.
        path_main (str): Unused, the repair runs no mod entry file.
    """
    from alasio.ext import env

    if project_root:
        env.set_project_root(project_root)

    # The models are loaded the way the backend loads them (loadpy, never
    # sys.modules): this process validates stored rows, it never runs a game
    # script. A spawn child starts as 'worker', whose path would try to import
    # the model file as a package of the mod.
    env.PROCESS_ROLE = 'backend'

    from alasio.logger import logger

    # Same reason as the warmup: a spawn child inherits sys.argv from the
    # supervisor, so the log file it would derive is the one gui.py is writing
    # at this very moment. Muted before anything else runs, because every line
    # of the run is replayed by the parent instead.
    logger.mute(all=True)

    # Imported here, not at module level: only this child needs the repair, and
    # only once the root and the role above are set (the loader binds the root
    # when it is imported)
    from alasio.backend.config_repair.runner import main

    main(jobs, child_conn)
