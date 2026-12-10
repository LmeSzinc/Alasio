"""
Repair one config, in the process that owns the models.

A job is a config name and nothing else: which mod the config belongs to is
recorded in the config itself, and a pass covers every task of that mod, so the
caller does not have to know either. Everything else -- resolving the mod,
building the table, validating and writing the rows -- happens here.

This module is the child side of the repair: only the entry of that process
imports it, and only after the project root is set, so it imports what it needs
at module level and is never part of the import graph of the backend. `main()` is
the whole runtime of that child; the entry only prepares the process and calls
it.
"""
import os
import time

import msgspec
from msgspec.structs import replace

from alasio.config.entry.loader import MOD_LOADER
from alasio.config.repair.core import ConfigRepair
from alasio.config.repair.model import ConfigRepairResult
from alasio.config.table.base import AlasioConfigDB
from alasio.config.table.key import AlasioKeyTable
from alasio.logger import logger
from alasio.logger.utils import LOG_LEVELS, stringify_event

# Lowest level of a line that describes a problem rather than progress. The child
# mutes its logger, so these are the lines that have to cross the pipe with the
# result; progress is told by the events and the counts instead.
PROBLEM_LEVEL = LOG_LEVELS['WARNING']


def config_exists(config_name):
    """
    Whether the config file of a name is on disk.

    Opening a config table creates the file, so a stale row of gui.db would be
    resurrected by repairing it: the job stops before it opens anything.

    Args:
        config_name (str): Config database name.

    Returns:
        bool: False when the file is missing or unreadable.
    """
    try:
        os.stat(AlasioConfigDB.config_file(config_name))
    except OSError:
        return False
    return True


def _log_line(event):
    """
    The text of one captured log event, its exception included.

    Args:
        event (dict): A backend event of the capture, see CaptureBackend.

    Returns:
        str: The message, followed by the plain traceback when there is one.
    """
    message = event['m']
    exception = event.get('e')
    if exception:
        return f'{message}\n{exception.rstrip()}'
    return message


def _log_messages(capture):
    """
    The lines a job logged that describe a problem, with the level of each.

    The child of the repair mutes its logger: every line the pass writes dies
    with the process. The job runs under a capture writer instead, and the
    lines worth reading are attached to its result, so the backend writes them
    again at the level they were logged with.

    Args:
        capture (CaptureWriter): Writer the job ran under.

    Returns:
        tuple[tuple[str, str], ...]: (level, message) pairs, in the order they
            were logged.
    """
    return tuple(
        (event['l'], _log_line(event))
        for event in capture.backend.logs
        if LOG_LEVELS.get(event['l'], 0) >= PROBLEM_LEVEL)


def repair_config(config_name):
    """
    Repair one config and answer what the pass did.

    The job runs under a capture writer: this process mutes its logger, so a
    warning of the pass -- a row declared with two models -- would otherwise be
    lost. Those lines travel with the result, and the backend replays them.

    Args:
        config_name (str): Config database name.

    Returns:
        ConfigRepairResult: The result of the job. A config that cannot be
            repaired (no file, no mod, unreadable index) answers a result that
            says why instead of raising.
    """
    with logger.mock_capture_writer() as capture:
        try:
            result = _repair_config(config_name)
        except Exception as e:
            # The configs after this one still have to run, and the lines this
            # one logged before raising belong to its result
            result = ConfigRepairResult.failed_job(config_name, stringify_event(e))
    return replace(result, log_messages=_log_messages(capture))


def _repair_config(config_name):
    """
    Run the pass of one config, without the capture around it.

    Args:
        config_name (str): Config database name.

    Returns:
        ConfigRepairResult: The result of the job. A config that cannot be
            repaired (no file, no mod, unreadable index) answers a result that
            says why instead of raising.
    """
    if not config_exists(config_name):
        return ConfigRepairResult.failed_job(config_name, 'no such config file')

    try:
        # The key table is the record the config itself holds, which is older
        # than the one a gui.db scan row carries and new enough to be trusted
        mod_name = AlasioKeyTable(config_name).mod_get()
    except Exception as e:
        return ConfigRepairResult.failed_job(config_name, stringify_event(e))
    if not mod_name:
        return ConfigRepairResult.failed_job(config_name, 'config has no mod recorded')
    try:
        mod = MOD_LOADER.dict_mod[mod_name]
    except KeyError:
        return ConfigRepairResult.failed_job(config_name, f'no such mod: "{mod_name}"')

    start = time.perf_counter()
    try:
        repair_pass = ConfigRepair(mod, config_name).run()
    except Exception as e:
        # A mod whose index cannot be read fails as a whole: the result says so
        # instead of claiming a clean config
        return ConfigRepairResult.failed_job(config_name, stringify_event(e), mod=mod_name)
    return ConfigRepairResult.from_pass(
        config_name, repair_pass, mod=mod_name, seconds=time.perf_counter() - start)


def set_lowest_priority():
    """
    Lower the priority of this process for the run, and answer what to restore.

    The repair is maintenance: when something else wants the CPU -- the game
    script, the GUI, the video decode -- that something else runs first. The
    request is only made where it can be taken back, which is Windows:

    - Windows schedules by strict priority, so a process of the idle class gets
      no CPU at all while anything else is runnable. Lowering is what makes the
      repair yield there, and the class it had can be set again without
      privilege (restore_priority()).
    - A posix process cannot raise its own nice value back without privilege, so
      lowering it there is one-way. A repair left at nice 19 for the rest of its
      life is not only slower than it has to be: the manager reads the end of
      the pipe as the end of the run and stops a child that is still there half
      a second later, recording that stop as a failure, and a starved process
      cannot exit inside that window. The share based scheduler of posix
      interleaves the repair with everything else on its own, so it keeps the
      priority it inherited.

    Whether the platform applies the request is a question for the platform tests
    and the CI matrix, not for this process: a platform that refuses still
    repairs correctly, only at the priority it inherited, and there is nothing
    useful this process could do about it at runtime.

    The class the process is in is read before it is lowered, and a process that
    cannot read it is not lowered at all: the value read is the one to hand back,
    so taking the lowest class without it would leave the repair in a class it
    cannot leave, and a process of the idle class is not scheduled at all while
    the machine is busy -- its own exit included.

    Returns:
        "Optional[int]": The priority this process had before the call, to hand
            back to restore_priority(). None when it was not lowered, so there
            is nothing to restore.
    """
    try:
        import psutil

        from alasio.ext.proc.nice import nice_get, set_lowest_process_priority
    except Exception:
        # Importing the abstraction is what breaks on some platforms / psutil
        # versions, and that is not a reason not to repair
        return None
    if not psutil.WINDOWS:
        return None
    try:
        saved = nice_get(os.getpid())
    except Exception:
        # Nothing to hand back, so the class is not taken either (see above)
        return None
    lowered, _ = set_lowest_process_priority()
    return saved if lowered else None


def restore_priority(saved):
    """
    Give this process back the priority it had before the run, best effort.

    The lowest priority belongs to the repair itself, not to its end. The parent
    reads the end of the pipe as the end of the run and stops a child that is
    still there after a short grace, recording that stop as a failure (see
    WorkerManager._handle_disconnect), and a process of the idle priority class
    is not scheduled at all while the machine is busy: measured at 2.0s between
    the close of the pipe and the exit status of a child whose work had already
    ended, against 0.06s once the priority is handed back.

    Only Windows reaches this, see set_lowest_priority(). Nothing here is an
    error: the run already holds what it did, and the priority is not the run.

    Args:
        saved ("Optional[int]"): Priority answered by set_lowest_priority()
    """
    if saved is None:
        return
    try:
        from alasio.ext.proc.nice import nice_set
        nice_set(os.getpid(), saved)
    except Exception:
        pass


def main(jobs, child_conn):
    """
    Repair every job, and send each result as soon as the job ends.

    The caller has already prepared the process: root set, role set, logger
    muted. Everything the pipe carries is decided here.

    A job that raises is a result of its own instead of the end of the run: the
    configs are independent, and the ones after a broken config still have to be
    repaired.

    Args:
        jobs (tuple[str, ...]): Config names to repair, in order.
        child_conn (Connection): Pipe to the parent, one result per config.
    """
    # The repair is maintenance: it asks for the lowest priority the platform
    # allows, so a game script or the GUI never waits for a core it wants
    saved_priority = set_lowest_priority()

    for config_name in jobs:
        try:
            result = repair_config(config_name)
        except Exception as e:
            result = ConfigRepairResult.failed_job(config_name, stringify_event(e))
        try:
            child_conn.send_bytes(msgspec.msgpack.encode(result))
        except (EOFError, OSError):
            # The parent died while this ran: the repair it did still holds,
            # there is only nobody left to read the result
            break

    # The parent gives a child that closed its pipe a moment to be reaped, and
    # stops one that is still there afterwards as a failure: the priority goes
    # back before the pipe does, see restore_priority()
    restore_priority(saved_priority)
    child_conn.close()
