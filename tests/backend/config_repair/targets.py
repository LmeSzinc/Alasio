"""
Spawn targets of the tests of the repair manager.

They live in their own module because multiprocessing spawn pickles a target by
its qualified name: the child re-imports the module, so the target has to be
importable from a module of the project, not a closure of a test.

Every target takes the arguments of the repair entry, see
ConfigRepairManager._spawn_process: the jobs, the pipe, and the project root.
"""
import time


def _result(config_name, mod='example', error='', events=()):
    """
    One result of a job, in the shape the manager decodes.

    Args:
        config_name (str): Config the job ran over
        mod (str): Mod the job resolved
        error (str): Why the job failed, '' for a job that ran
        events (tuple[ConfigRepairEvent, ...]): Events of the pass

    Returns:
        ConfigRepairResult: The result of the job
    """
    from alasio.config.repair.model import ConfigRepairResult

    if error:
        return ConfigRepairResult.failed_job(config_name, error, mod=mod)
    return ConfigRepairResult(
        config=config_name, mod=mod, seconds=0.1,
        scanned=2, checked=1, repaired=1 if events else 0, events=tuple(events))


def report_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Answer one result per job and exit, the shape of a run that finished.

    Args:
        jobs (tuple[str, ...]): Config names of the run
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    import msgspec

    for config_name in jobs:
        child_conn.send_bytes(msgspec.msgpack.encode(_result(config_name)))
    child_conn.close()


def error_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Answer the result of a job that could not run.

    Args:
        jobs (tuple[str, ...]): Config names of the run
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    import msgspec

    for config_name in jobs:
        child_conn.send_bytes(
            msgspec.msgpack.encode(_result(config_name, error='no such config file')))
    child_conn.close()


def garbage_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Answer bytes that are not a result.

    Args:
        jobs (tuple[str, ...]): Unused
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    child_conn.send_bytes(b'not a result')
    child_conn.close()


def silent_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Say nothing and stay alive, the shape of a run that is still going.

    Args:
        jobs (tuple[str, ...]): Unused
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    try:
        time.sleep(60)
    finally:
        child_conn.close()


def drip_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Answer one result, then stay alive: a run that moved and is still working.

    Args:
        jobs (tuple[str, ...]): Config names of the run, the first one answers
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    import msgspec

    child_conn.send_bytes(msgspec.msgpack.encode(_result(jobs[0])))
    try:
        time.sleep(60)
    finally:
        child_conn.close()


def failing_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Answer a result and leave with a non-zero code, a run that crashed.

    Args:
        jobs (tuple[str, ...]): Config names of the run
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    import os

    import msgspec

    for config_name in jobs:
        child_conn.send_bytes(msgspec.msgpack.encode(_result(config_name)))
    child_conn.close()
    os._exit(1)


def slow_exit_target(jobs, child_conn, project_root='', mod_root='', path_main=''):
    """
    Close the pipe, then take longer to exit than a worker is waited for.

    The shape of a child whose work ended and that is only slow to be reaped:
    its pipe is already closed, so the manager reads the end of the run and
    starts waiting for the exit status. The wait is longer than the budget of a
    worker (0.5s) and well inside the one of the repair.

    Args:
        jobs (tuple[str, ...]): Unused
        child_conn (Connection): Pipe connection to the parent
        project_root (str): Unused
        mod_root (str): Unused
        path_main (str): Unused
    """
    child_conn.close()
    time.sleep(0.8)
