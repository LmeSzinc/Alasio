"""
Warm one release and report it to the backend.

The warmup is the child side of PycWarmManager: the backend spawns one process
per start, that process compiles the pyc files the first import after an update
would otherwise compile, and answers what it did. The scan of the scope and the
compilation are the business of alasio.deploy.pyc_warm; this module is the
protocol between that run and the backend that spawned the process.

The report is a msgpack dict on the pipe: the report of the run, or an error
saying why the run produced none. The parent logs it and moves on, see
alasio.backend.pyc_warm.manager.log_report.

This module is imported by the entry of that process, after the project root is
set, so it imports what it needs at module level and is never part of the import
graph of the backend. `main()` is the whole runtime of that child; the entry
only prepares the process and calls it.
"""
import msgspec

from alasio.deploy.pyc_warm.runner import warm
from alasio.deploy.pyc_warm.scope import Scope
from alasio.logger.utils import stringify_event


def main(child_conn):
    """
    Warm the release and send the report to the backend.

    The caller has already prepared the process: root set, bytecode writing
    enabled, logger muted. A failure is reported, never raised: the warmup is an
    optimization, an environment that can not be warmed runs exactly like an
    environment that was never warmed.

    Args:
        child_conn (Connection): Pipe connection to the backend process
    """
    try:
        report = warm(Scope()).to_dict()
    except Exception as e:
        # Reported rather than raised: the parent logs it and moves on, the
        # release runs the way it ran before the warmup existed
        report = {'error': stringify_event(e)}

    try:
        child_conn.send_bytes(msgspec.msgpack.encode(report))
    except (EOFError, OSError):
        # The backend died while the warmup ran: the compilation it did still
        # serves the next start, there is only nobody left to read the report
        pass
    child_conn.close()
