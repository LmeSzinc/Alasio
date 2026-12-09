"""
Tests of the repair manager, see alasio/backend/config_repair/manager.py.

The spawning is real: a stand-in target sends msgpack results through the pipe and
exits, so the whole lifecycle of the manager -- the pipe, the "starting" window,
the recv thread, the disconnect handler, close() -- is the one a repair process
meets in production.
"""
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from alasio.backend.app.restart.restart_flow import FlowStartup
from alasio.backend.app.restart.restart_manager import RESTART_MANAGER
from alasio.backend.config_repair.entry import config_repair_entry
from alasio.backend.config_repair.manager import REPAIR_NAME, ConfigRepairManager
from alasio.backend.worker.manager import WorkerManager
from alasio.config.table.config import AlasioConfigTable
from alasio.config.table.key import AlasioKeyTable
from alasio.ext.env import ALASIO_ROOT
from alasio.ext.path import PathStr
from alasio.logger import logger
from tests.backend.config_repair import targets as spawn_targets

pytestmark = [
    pytest.mark.parallel,
]

# The line the manager logs when the child of a run that finished exits
STOPPED = 'INFO | [WorkerManager] Worker stopped: config_repair, exitcode={}\n'
# The line of one config, as the manager replays the result it received
CONFIG_LINE = ('INFO | [ConfigRepair] "{}" (mod="example"): '
               'rows=2 checked=1 repaired=0 compacted=0 removed=0 skipped=0 failed=0 0.10s\n')


def wait_for(predicate, timeout=5):
    """
    Poll a predicate until it holds.

    Args:
        predicate (callable): The condition to wait for
        timeout (float): Seconds to wait

    Returns:
        bool: True when the predicate held before the timeout
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def wait_for_end(manager, timeout=5):
    """
    Wait for the run to end, and answer the state it was left in.

    The wait is the one the manager gives a worker (worker_wait_stopped): the
    stopped event of the entry is set by every state an entry stops in, so a
    child that crashed ends the wait at once instead of running the budget out.
    Reading the state dict alone cannot tell a crash from a child that is still
    on its way -- an entry the manager kept after a crash never leaves the dict
    -- so polling the dict reports every failure as a timeout.

    The budget only covers a child that never stops at all: every child of the
    suite ends in well under a second, and the run of the real entry, the one
    that imports the repair runtime first, in about a fifth of it.

    Args:
        manager (ConfigRepairManager): The manager of the test
        timeout (float): Seconds to wait for the run to end

    Returns:
        str: The state the entry was left in, '' when it ended cleanly (the
            manager removes that entry), and the state it is still in when the
            wait ran out
    """
    manager.worker_wait_stopped(REPAIR_NAME, timeout)
    state = manager.state.get(REPAIR_NAME, None)
    if state is not None and state.state == 'idle':
        # The stopped event is set before an idle entry is removed (see
        # WorkerManager._set_state), so a waiter that wakes on a clean end can
        # still see the entry. The removal is the same ending, a moment later:
        # wait for it, or a caller that reads the dict right after races it.
        wait_for(lambda: REPAIR_NAME not in manager.state, timeout=timeout)
        return ''
    return state.state if state is not None else ''


@pytest.fixture
def manager():
    """
    A fresh manager, closed on the way out.

    Yields:
        ConfigRepairManager: The manager of the test
    """
    ConfigRepairManager.singleton_clear()
    mgr = ConfigRepairManager()
    yield mgr
    mgr.close()


@pytest.fixture
def worker_manager():
    """
    A fresh worker manager, the base the seams live on.

    Yields:
        WorkerManager: The manager of the test
    """
    WorkerManager.singleton_clear()
    mgr = WorkerManager()
    yield mgr
    mgr.close()


@pytest.fixture
def capture():
    """
    Collect the lines the manager logs.

    Yields:
        CaptureWriter: The writer that holds the lines
    """
    with logger.mock_capture_writer() as capture:
        yield capture


def use_target(monkeypatch, target):
    """
    Make the manager spawn a stand-in target instead of the repair.

    Args:
        monkeypatch: The pytest monkeypatch fixture
        target (callable): The spawn target
    """
    def spawn_process(self, mod, config, child_conn, project_root='', mod_root='', path_main=''):
        return self._ctx.Process(
            target=target,
            args=(self._jobs, child_conn, project_root),
            name=REPAIR_NAME,
            daemon=True,
        )

    monkeypatch.setattr(ConfigRepairManager, '_spawn_process', spawn_process)


# A mod of one task and one group, the smallest install a repair can run on
E2E_MOD_ENTRY = """\
Mod:
  name: repair_e2e
"""
E2E_TASK_INDEX = """\
{
  "Main": {
    "group": {
      "Group": {"file": "main/main_model.py", "cls": "Group", "task": "Main"}
    },
    "config": {"task": ["Main"], "group": []}
  }
}
"""
E2E_MODEL_INDEX = """\
{
  "main/main_model.py": {}
}
"""
E2E_MODEL_PY = """\
from msgspec import Struct


class Group(Struct, omit_defaults=True, dict=True):
    Enable: bool = False
"""
# A value no msgpack decoder accepts, and what the pass writes back for it
E2E_GARBAGE = b'not_msgpack_data'
E2E_EMPTY_ROW = b'\x80'


def make_install(root):
    """
    Write a mod that declares one group, and the config folder next to it.

    Args:
        root (PathStr): Root of the install, empty before the call
    """
    config = root.joinpath('module/config')
    for folder in (config.joinpath('_index'), config.joinpath('main'), root.joinpath('config')):
        os.makedirs(str(folder), exist_ok=True)
    files = {
        config.joinpath('_index/mod_entry.yaml'): E2E_MOD_ENTRY,
        config.joinpath('_index/task.index.json'): E2E_TASK_INDEX,
        config.joinpath('_index/model.index.json'): E2E_MODEL_INDEX,
        config.joinpath('main/main_model.py'): E2E_MODEL_PY,
    }
    for file, text in files.items():
        with open(str(file), 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)


def make_config(root, config_name, value=E2E_GARBAGE):
    """
    Create the database of a config, recording the mod and one broken row.

    The tables are the ones the runtime creates, so a change of their schema is
    a change of this test too.

    Args:
        root (PathStr): Root of the install
        config_name (str): Name of the config, also the name of its file
        value (bytes): Stored value of the row

    Returns:
        PathStr: The database file
    """
    file = root.joinpath(f'config/{config_name}.db')
    conn = sqlite3.connect(str(file))
    try:
        for table in (AlasioKeyTable, AlasioConfigTable):
            conn.executescript(table.CREATE_TABLE.format(TABLE_NAME=table.TABLE_NAME))
        conn.execute(
            f'INSERT INTO "{AlasioKeyTable.TABLE_NAME}" ("key", "value") VALUES (?, ?)',
            ('Mod', b'repair_e2e'))
        conn.execute(
            f'INSERT INTO "{AlasioConfigTable.TABLE_NAME}" ("task", "group", "value") '
            'VALUES (?, ?, ?)',
            ('Main', 'Group', value))
        conn.commit()
    finally:
        conn.close()
    return file


def read_row(file):
    """
    The stored value of the row of the install.

    Args:
        file (PathStr): The database file

    Returns:
        tuple | None: The row, None when it is gone
    """
    conn = sqlite3.connect(str(file))
    try:
        return conn.execute(
            f'SELECT "value" FROM "{AlasioConfigTable.TABLE_NAME}" '
            'WHERE "task"=? AND "group"=?',
            ('Main', 'Group')).fetchone()
    finally:
        conn.close()


class TestStart:
    """
    Tests for ConfigRepairManager.repair_start().
    """

    def test_logs_the_result_of_every_config(self, manager, monkeypatch, capture):
        """One line per config while the run happens, then the end of the child."""
        use_target(monkeypatch, spawn_targets.report_target)
        started, reason = manager.repair_start(('a', 'b'))
        assert (started, reason) == (True, 'Success')
        assert wait_for_end(manager) == '', capture.concat()
        assert capture.concat() == (
            'INFO | [ConfigRepair] Starting repair: 2 configs\n'
            + CONFIG_LINE.format('a')
            + CONFIG_LINE.format('b')
            + STOPPED.format(0)
        )

    def test_the_jobs_are_not_kept_after_the_spawn(self, manager, monkeypatch, capture):
        """The names are the input of one spawn, not a state of the manager"""
        use_target(monkeypatch, spawn_targets.report_target)
        assert manager.repair_start(('a', 'b'))[0] is True
        # The child was built and started before repair_start returned
        assert manager._jobs == ()
        assert wait_for_end(manager) == '', capture.concat()
        assert manager._jobs == ()

    def test_the_results_are_kept_for_the_service(self, manager, monkeypatch, capture):
        """The manager holds the outcome of the run until it is taken once."""
        use_target(monkeypatch, spawn_targets.report_target)
        assert manager.repair_start(('a', 'b'))[0] is True
        assert wait_for_end(manager) == '', capture.concat()

        results = manager.take_results()
        assert [result.config for result in results] == ['a', 'b']
        assert results[0].mod == 'example'
        assert manager.take_results() == []

    def test_a_result_wakes_a_waiting_caller(self, manager, monkeypatch, capture):
        """The recv thread wakes the waiter, which is why no budget is polled."""
        use_target(monkeypatch, spawn_targets.drip_target)
        assert manager.repair_start(('a', 'b'))[0] is True

        # The first wait ends on the result the child sent, not on its budget:
        # without the wake of the recv thread it would take the whole timeout
        started = time.perf_counter()
        assert manager.wait_progress(0, timeout=10) == (1, False)
        assert time.perf_counter() - started < 5
        # The next one runs its whole budget: nothing else was sent
        assert manager.wait_progress(1, timeout=0.1) == (1, False)
        assert manager.take_results()[0].config == 'a'

    def test_the_end_of_the_run_wakes_the_wait(self, manager, monkeypatch, capture):
        """An entry that stops ends the wait, a crash and a clean end alike."""
        use_target(monkeypatch, spawn_targets.report_target)
        assert manager.repair_start(('a', 'b'))[0] is True
        assert wait_for_end(manager) == '', capture.concat()

        progress, ended = manager.wait_progress(0, timeout=10)
        assert (progress, ended) == (2, True)

    def test_close_wakes_the_wait(self, manager, monkeypatch, capture):
        """A backend that shuts down leaves no run for the waiter to wait for."""
        use_target(monkeypatch, spawn_targets.silent_target)
        assert manager.repair_start(('a',))[0] is True

        def shutdown():
            time.sleep(0.1)
            manager.close()

        closer = threading.Thread(target=shutdown)
        closer.start()
        try:
            # Without the wake this would wait the whole budget of the test
            started = time.perf_counter()
            assert manager.wait_progress(0, timeout=10)[1] is True
            assert time.perf_counter() - started < 5
        finally:
            closer.join(timeout=10)
        assert not closer.is_alive()

    def test_a_job_that_could_not_run(self, manager, monkeypatch, capture):
        """A config that failed says why, and is not counted as repaired."""
        use_target(monkeypatch, spawn_targets.error_target)
        assert manager.repair_start(('a',))[0] is True
        assert wait_for_end(manager) == '', capture.concat()
        assert capture.concat() == (
            'INFO | [ConfigRepair] Starting repair: 1 configs\n'
            'WARNING | [ConfigRepair] "a" failed: no such config file\n'
            + STOPPED.format(0)
        )
        result, = manager.take_results()
        assert (result.error, result.scanned, result.events) == ('no such config file', 0, ())

    def test_an_unreadable_result(self, manager, monkeypatch, capture):
        """Bytes that are not a result are a warning, never a crash."""
        use_target(monkeypatch, spawn_targets.garbage_target)
        assert manager.repair_start(('a',))[0] is True
        assert wait_for_end(manager) == '', capture.concat()
        lines = capture.concat().splitlines()
        assert lines[0] == 'INFO | [ConfigRepair] Starting repair: 1 configs'
        assert lines[1].startswith('WARNING | [ConfigRepair] Unreadable result: ')
        assert lines[2] == STOPPED.format(0).strip()
        assert manager.take_results() == []

    def test_a_second_start_is_refused_while_running(self, manager, monkeypatch):
        """The repair runs once per backend process."""
        use_target(monkeypatch, spawn_targets.silent_target)
        assert manager.repair_start(('a',))[0] is True
        started, reason = manager.repair_start(('b',))
        assert started is False
        assert reason == 'already running, state="starting"'
        # One child, not two
        names = [process.name for process in multiprocessing.active_children()]
        assert names.count(REPAIR_NAME) == 1

    def test_a_kill_in_the_spawn_window_leaves_the_run_to_finish(self, manager, monkeypatch, capture):
        """A repair child reads no command: the kill queued in its pipe is
        never consumed, and the run still answers every result"""
        entered = threading.Event()
        release = threading.Event()

        def spawn_process(self, mod, config, child_conn, project_root='', mod_root='', path_main=''):
            process = self._ctx.Process(
                target=spawn_targets.report_target,
                args=(self._jobs, child_conn, project_root),
                name=REPAIR_NAME,
                daemon=True,
            )
            entered.set()
            # Hold the spawn window open: no process is registered yet, so the
            # kill below takes the branch a "starting" entry always takes
            assert release.wait(timeout=5)
            return process

        monkeypatch.setattr(ConfigRepairManager, '_spawn_process', spawn_process)
        outcome = {}

        def start():
            try:
                outcome['started'] = manager.repair_start(('a',))
            except BaseException as e:
                outcome['error'] = e

        caller = threading.Thread(target=start)
        caller.start()
        try:
            assert entered.wait(timeout=5)
            state = manager.state[REPAIR_NAME]
            assert (state.state, state.process) == ('starting', None)

            assert manager.worker_force_kill(REPAIR_NAME) == (True, 'Success')
            assert state.state == 'force-killing'
        finally:
            release.set()
            caller.join(timeout=10)

        assert not caller.is_alive()
        assert outcome == {'started': (True, 'Success')}
        # The command sat in the pipe, the child never read it: it finished the
        # job and the entry ended cleanly with the result it sent
        assert wait_for_end(manager) == '', capture.concat()
        assert [result.config for result in manager.take_results()] == ['a']

    def test_a_start_while_restarting_is_refused(self, manager, monkeypatch, capture):
        """A repair started now would be killed by the restart and never resume."""
        use_target(monkeypatch, spawn_targets.report_target)
        monkeypatch.setattr(RESTART_MANAGER, 'frozen', True)
        started, reason = manager.repair_start(('a',))
        assert (started, reason) == (False, 'backend is restarting')
        assert capture.concat() == ''
        assert manager.state == {}

    def test_a_start_while_a_flow_owns_the_backend_is_refused(self, manager, monkeypatch, capture):
        """The startup flow owns the backend while it runs the update check."""
        use_target(monkeypatch, spawn_targets.report_target)
        monkeypatch.setattr(RESTART_MANAGER, 'current', FlowStartup())
        started, reason = manager.repair_start(('a',))
        assert (started, reason) == (False, 'backend is restarting')
        assert capture.concat() == ''
        assert manager.state == {}

    def test_a_spawn_that_fails_returns_the_entry(self, manager, monkeypatch, capture):
        """A backend that cannot spawn the repair starts anyway."""
        def spawn_process(self, mod, config, child_conn, project_root='', mod_root='', path_main=''):
            raise OSError('cannot create process')

        monkeypatch.setattr(ConfigRepairManager, '_spawn_process', spawn_process)
        started, reason = manager.repair_start(('a',))
        assert started is False
        assert reason == 'cannot create process'
        # The names went nowhere, so the manager does not keep them either
        assert manager._jobs == ()
        assert manager.state[REPAIR_NAME].state == 'error'
        assert capture.concat().endswith(
            'WARNING | [ConfigRepair] Failed to start: cannot create process\n')

    def test_a_crash_still_delivers_its_results(self, manager, monkeypatch, capture):
        """A child that exits non-zero already answered what it repaired."""
        use_target(monkeypatch, spawn_targets.failing_target)
        assert manager.repair_start(('a',))[0] is True
        assert wait_for_end(manager) == 'error', capture.concat()
        assert capture.concat().endswith(STOPPED.format(1))
        assert [result.config for result in manager.take_results()] == ['a']

    def test_the_real_entry_runs(self, manager, capture):
        """The target the manager spawns imports what it needs in the child.

        A run without a job still goes through the whole entry: the project
        root, the role, the muted logger, the lowered priority. It is the only
        place where the entry is imported the way a spawn child imports it.
        """
        assert manager.repair_start(()) == (True, 'Success')
        assert wait_for_end(manager) == '', capture.concat()
        assert capture.concat() == (
            'INFO | [ConfigRepair] Starting repair: 0 configs\n'
            + STOPPED.format(0)
        )
        assert manager.take_results() == []

    def test_a_child_slower_than_a_worker_to_exit_is_not_a_crash(self, manager, monkeypatch, capture):
        """
        The repair is waited for past the budget of a worker

        A child that closed its pipe has already answered what it repaired; the
        exit status that follows only says how it left. One that needs longer
        than the half second of a worker to be reaped is still a finished run,
        so the repair answers its own budget (see exit_wait_timeout).
        """
        use_target(monkeypatch, spawn_targets.slow_exit_target)
        assert manager.repair_start(()) == (True, 'Success')
        assert wait_for_end(manager, timeout=30) == '', capture.concat()
        assert capture.concat() == (
            'INFO | [ConfigRepair] Starting repair: 0 configs\n'
            + STOPPED.format(0)
        )


class TestOnDisk:
    """
    The real child, a real install and a real config file.

    Every other test of this module stands in for the spawn target or for the
    loader, so the path contract of the child -- the root the manager hands it,
    the config folder it opens under that root -- is only stated here. The
    install is built on the real disk because a spawn child is a second
    interpreter: the in-memory filesystem of the suite does not cross it.
    """

    def test_a_config_is_repaired_under_the_install_root(self, manager, capture):
        """The child repairs the config of the root it was handed, not the cwd."""
        root = PathStr.new(tempfile.mkdtemp(prefix='alasio_repair_e2e_'))
        # Unique in the cwd of the test process: a leftover of an earlier run
        # must not decide whether the child of this one used the right root
        config_name = f'e2e_demo_{os.getpid()}'
        try:
            make_install(root)
            db_file = make_config(root, config_name)
            # A child that ignores project_root resolves this relative path
            # against the cwd it inherited and finds no such config file
            cwd_file = PathStr.new(os.getcwd()).joinpath(f'config/{config_name}.db')
            assert cwd_file.exists() is False

            started, reason = manager.repair_start((config_name,), project_root=str(root))
            assert (started, reason) == (True, 'Success')
            assert wait_for_end(manager) == '', capture.concat()

            result, = manager.take_results()
            assert (result.config, result.mod, result.error) == (config_name, 'repair_e2e', '')
            assert (result.scanned, result.checked, result.repaired) == (1, 1, 1)
            assert [event.group for event in result.events] == ['Group']
            # The row of the user is the repaired one, in the file of the root
            assert read_row(db_file) == (E2E_EMPTY_ROW,)
            assert cwd_file.exists() is False
            assert f'INFO | [ConfigRepair] "{config_name}" (mod="repair_e2e"): ' \
                   'rows=1 checked=1 repaired=1' in capture.concat()
        finally:
            shutil.rmtree(str(root), ignore_errors=True)


class TestSpawnProcess:
    """
    Tests of the process the repair asks the manager for.
    """

    def test_the_repair_process_is_not_started(self, manager):
        """The seam answers a process, the manager starts it."""
        manager._jobs = ('a', 'b')
        process = manager._spawn_process(REPAIR_NAME, REPAIR_NAME, 'CONN', '/the/root')
        try:
            # Named after the run: a repair is not a mod of a config, its name
            # does not follow the Worker-{mod}-{config} format
            assert process.name == REPAIR_NAME
            assert process.daemon is True
            # Not started: no pid, and the target is never resolved yet
            assert process.pid is None
            assert process._target is config_repair_entry
            assert process._args == (('a', 'b'), 'CONN', '/the/root')
        finally:
            process.close()

    def test_the_repair_recv_thread(self, manager):
        """The recv thread of the repair is named after the run too."""
        assert manager._recv_thread_name(REPAIR_NAME) == REPAIR_NAME

    def test_a_manager_of_its_own(self, manager, worker_manager):
        """The manager keeps its own entries and its own singleton slot."""
        assert isinstance(manager, WorkerManager)
        assert manager is not worker_manager


class TestClose:
    """
    Tests of the inherited close() on the repair.
    """

    def test_close_stops_the_child(self, manager, monkeypatch):
        """A running repair does not outlive the backend."""
        use_target(monkeypatch, spawn_targets.silent_target)
        assert manager.repair_start(('a',))[0] is True
        assert wait_for(lambda: REPAIR_NAME in {p.name for p in multiprocessing.active_children()})
        manager.close()

        assert not [p for p in multiprocessing.active_children() if p.name == REPAIR_NAME]
        assert manager.state == {}
        assert wait_for(lambda: not [t for t in threading.enumerate() if t.name == REPAIR_NAME])

    def test_close_without_a_start(self, manager):
        """A backend that never repaired anything closes cleanly."""
        manager.close()
        assert manager.state == {}

    def test_close_drops_the_results_nobody_took(self, manager, monkeypatch, capture):
        """A backend that shuts down mid-run leaves no outcome behind"""
        use_target(monkeypatch, spawn_targets.report_target)
        assert manager.repair_start(('a', 'b'))[0] is True
        assert wait_for_end(manager) == '', capture.concat()
        # The run ended and the service never came for the results: the events
        # of two configs are still reachable from the manager
        assert len(manager._results) == 2

        manager.close()

        assert manager._results == []
        assert manager.take_results() == []


class TestSingleton:
    """
    Tests of the process-wide instance.
    """

    def test_one_instance(self):
        """The backend and every caller share one manager."""
        ConfigRepairManager.singleton_clear()
        assert ConfigRepairManager() is ConfigRepairManager()


class TestImportGraph:
    """
    The backend imports the spawn target and the result model, and nothing else.

    The manager imports the spawn target to be able to create the process, and
    the result model to log what comes back. The repair itself -- the runner, the
    pass, the config tables it opens -- must stay out of that graph: a module
    level import of it would load the whole runtime just to be able to spawn.
    """

    def test_a_fresh_interpreter_loads_no_repair_runtime(self):
        """Asked of a new interpreter: this test process imported it already."""
        code = (
            'import sys\n'
            'import alasio.backend.config_repair.manager\n'
            'loaded = [\n'
            '    name for name in (\n'
            '        "alasio.backend.config_repair.runner",\n'
            '        "alasio.config.repair.core",\n'
            '    ) if name in sys.modules\n'
            ']\n'
            'print("REPAIR_RUNTIME=" + ",".join(loaded))\n'
        )
        environ = dict(os.environ)
        # the interpreter of the test must import the repo copy of alasio
        environ['PYTHONPATH'] = str(ALASIO_ROOT) + (
            os.pathsep + environ['PYTHONPATH'] if environ.get('PYTHONPATH') else '')
        proc = subprocess.run(
            [sys.executable, '-c', code],
            cwd=str(ALASIO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding='utf-8',
            errors='replace',
            env=environ,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stdout
        assert proc.stdout.rstrip().endswith('REPAIR_RUNTIME='), proc.stdout
