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

from alasio.config.entry.loader import MOD_LOADER
from alasio.config.repair.core import ConfigRepair
from alasio.config.repair.model import ConfigRepairResult
from alasio.config.table.base import AlasioConfigDB
from alasio.config.table.key import AlasioKeyTable
from alasio.logger.utils import stringify_event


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


def repair_config(config_name):
    """
    Repair one config and answer what the pass did.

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
    Lower the priority of this process, best effort.

    The repair is maintenance: when something else wants the CPU -- the game
    script, the GUI, the video decode -- that something else runs first. Whether
    a platform actually applies the request is a question for the platform tests
    and the CI matrix, not for this process: a platform that refuses still
    repairs correctly, only at the priority it inherited, and there is nothing
    useful this process could do about it at runtime.
    """
    try:
        from alasio.ext.proc.nice import set_lowest_process_priority
    except Exception:
        # Importing the abstraction is what breaks on some platforms / psutil
        # versions, and that is not a reason not to repair
        return
    set_lowest_process_priority()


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
    set_lowest_priority()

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

    child_conn.close()
