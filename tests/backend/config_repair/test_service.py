"""
Tests of the startup repair service, see alasio/backend/config_repair/service.py.

The service is the policy of the run: when it starts, which configs it hands to
the child, and what it does when the child never arrives. The repair itself is not
here, so a stand-in manager and a stand-in scan are enough to state that policy.
"""
import pytest
import trio

from alasio.backend.app.restart.restart_flow import FlowStartup
from alasio.backend.app.restart.restart_manager import RESTART_MANAGER
from alasio.backend.config_repair import service as service_module
from alasio.backend.config_repair.manager import CONFIG_REPAIR_MANAGER
from alasio.backend.config_repair.service import CONFIG_REPAIR, ConfigRepairService
from alasio.config.repair.model import ConfigRepairResult
from alasio.ext.path import PathStr
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]


class FakeManager:
    """
    The manager a run needs, answering what the test decided.

    Attributes:
        jobs (tuple[str, ...]): Jobs the service handed over
        force_killed (bool): Whether the service killed the child
        close_calls (int): How many times the service closed the child
        started (tuple[bool, str]): What repair_start answers
        raises (Exception | None): Raised by repair_start instead
        finished (bool): Whether the child ended in time
        finished_after (int | None): When set, the run ends on the nth wait
            instead of at once
        replies (list[tuple[int, bool]]): Scripted answers of wait_progress(),
            one per call; the script replaces finished / finished_after
        waits (list[float]): The timeouts the service waited with, in order
        seen (list[int]): The count each wait was told the caller had seen
        results (list[ConfigRepairResult]): What take_results answers
    """

    def __init__(self, started=(True, 'Success'), finished=True, results=(), raises=None,
                 finished_after=None, replies=()):
        self.started = started
        self.finished = finished
        self.finished_after = finished_after
        self.replies = list(replies)
        self.waits = []
        self.seen = []
        self.results = list(results)
        self.raises = raises
        self.jobs = None
        self.project_root = None
        self.force_killed = False
        self.close_calls = 0

    def repair_start(self, jobs, project_root=''):
        """
        Args:
            jobs (tuple[str, ...]): Config names of the run
            project_root (str): Root of the install handed to the child
        """
        self.jobs = tuple(jobs)
        self.project_root = project_root
        if self.raises is not None:
            raise self.raises
        return self.started

    def wait_progress(self, seen, timeout=None):
        """
        Args:
            seen (int): Results the caller had already accounted for
            timeout (float): Longest silence the service accepts, recorded

        Returns:
            tuple[int, bool]: Results answered so far, and whether the run ended
        """
        self.waits.append(timeout)
        self.seen.append(seen)
        if self.replies:
            return self.replies.pop(0)
        if self.finished_after is not None:
            return seen, len(self.waits) >= self.finished_after
        return seen, self.finished

    def worker_force_kill(self, config, restart_resume=False):
        """
        Args:
            config (str): Unused
            restart_resume (bool): Unused
        """
        self.force_killed = True
        return True, 'Success'

    def take_results(self):
        """
        Returns:
            list[ConfigRepairResult]: What the test decided the run answered
        """
        return list(self.results)

    def close(self):
        """Record that the service stopped the child"""
        self.close_calls += 1


@pytest.fixture
def configs(monkeypatch):
    """
    Stand in for the scan of the config folder.

    Returns:
        callable: Takes the config names the install has
    """
    def answer(names):
        async def _configs(self):
            return tuple(names)

        monkeypatch.setattr(ConfigRepairService, '_configs', _configs)

    return answer


class TestConfigs:
    """The configs a run repairs are the ones the backend scanned"""

    @pytest.mark.trio
    async def test_the_scan_is_refreshed_and_read(self, monkeypatch):
        """The service reuses the scan of the backend, it keeps no list of its own"""
        seen = []
        monkeypatch.setattr(
            service_module, 'ConfigScanSource', lambda: _Scan(['a', 'b'], seen))
        assert await ConfigRepairService(FakeManager())._configs() == ('a', 'b')
        # The refresh reuses a scan younger than its freshness window
        assert seen == ['reinit']


class TestRunOnce:
    """One pass of the service over the configs of the install"""

    @pytest.mark.trio
    async def test_a_config_that_was_repaired(self, configs, frozen_clock):
        """The configs go to the child in one job each, and the run is summed.

        The summary line carries the elapsed of the run, which the service reads
        off the wall clock, so the clock is frozen for it: the assertion is the
        whole line, and a real clock would put the speed of the runner in it.
        How `log_finished()` renders an elapsed is tested in
        tests/config/repair/test_model.py.
        """
        configs(['a', 'b'])
        manager = FakeManager(results=[
            ConfigRepairResult(config='a', scanned=2, checked=2, repaired=1),
            ConfigRepairResult(config='b', scanned=1, checked=1),
        ])
        service = ConfigRepairService(manager)
        with logger.mock_capture_writer() as capture:
            await service.run_once()
        assert manager.jobs == ('a', 'b')
        # The per-config line arrives with the result, the summary when the
        # child ended: the total here is what the results said
        assert capture.concat() == """\
INFO | [ConfigRepair] Finished: configs=2 rows=3 repaired=1 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    @pytest.mark.trio
    async def test_the_install_root_is_handed_to_the_child(self, configs, monkeypatch):
        """The child resolves the config folder against the install, not its cwd."""
        root = PathStr.new('/the/install')
        monkeypatch.setattr(service_module.env, 'PROJECT_ROOT', root)
        configs(['a'])
        manager = FakeManager()
        await ConfigRepairService(manager).run_once()
        assert manager.project_root == str(root)

    @pytest.mark.trio
    async def test_nothing_to_repair(self, configs):
        """No config means no child at all."""
        configs([])
        manager = FakeManager()
        service = ConfigRepairService(manager)
        with logger.mock_capture_writer() as capture:
            await service.run_once()
        assert manager.jobs is None
        assert capture.concat() == """\
INFO | [ConfigRepair] No config to repair
"""

    @pytest.mark.trio
    async def test_a_run_that_was_refused(self, configs):
        """A backend that is restarting says so, and claims no summary."""
        configs(['a'])
        manager = FakeManager(started=(False, 'backend is restarting'))
        service = ConfigRepairService(manager)
        with logger.mock_capture_writer() as capture:
            await service.run_once()
        assert capture.concat() == """\
INFO | [ConfigRepair] Skip this run: backend is restarting
"""

    @pytest.mark.trio
    async def test_a_spawn_that_raised(self, configs):
        """A child that could not be created is a warning, not a failed run."""
        configs(['a'])
        manager = FakeManager(raises=OSError('cannot create process'))
        service = ConfigRepairService(manager)
        with logger.mock_capture_writer() as capture:
            await service.run_once()
        assert capture.concat() == """\
WARNING | [ConfigRepair] Failed to start: cannot create process
"""

    @pytest.mark.trio
    async def test_a_child_that_never_ended(self, configs, frozen_clock):
        """The budget bounds silence: the child is killed and what it answered
        before is still the outcome of the run"""
        configs(['a', 'b'])
        manager = FakeManager(finished=False, results=[
            ConfigRepairResult(config='a', scanned=1)])
        service = ConfigRepairService(manager)
        with logger.mock_capture_writer() as capture:
            await service.run_once()
        assert manager.force_killed is True
        assert capture.concat() == """\
WARNING | [ConfigRepair] No result for 30s, killed
WARNING | [ConfigRepair] Process ended without a result for 1 of 2 configs
INFO | [ConfigRepair] Finished: configs=1 rows=1 repaired=0 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    @pytest.mark.trio
    async def test_a_silent_run_is_killed_after_one_wait(self, configs, frozen_clock):
        """The budget is one wait on the run, not a look at it every second"""
        configs(['a'])
        manager = FakeManager(finished=False)
        with logger.mock_capture_writer() as capture:
            await ConfigRepairService(manager).run_once()
        # One blocking wait of the whole budget: the wait ends on the silence
        # itself, so there is nothing to look at in between
        assert (manager.force_killed, manager.waits) == (True, [30.0])
        assert manager.seen == [0]
        assert capture.concat() == """\
WARNING | [ConfigRepair] No result for 30s, killed
WARNING | [ConfigRepair] Process ended without a result for 1 of 1 configs
INFO | [ConfigRepair] Finished: configs=0 rows=0 repaired=0 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    @pytest.mark.trio
    async def test_a_result_restarts_the_budget(self, configs, frozen_clock):
        """A run that keeps answering is never killed for taking long.

        Each wait ends with the result the recv thread pushed, and the next one
        asks about the count that result produced: the silence that would be a
        stall starts again, so a config that takes minutes is still moving.
        """
        configs(['a', 'b'])
        manager = FakeManager(
            replies=[(1, False), (2, False), (2, True)],
            results=[
                ConfigRepairResult(config='a', scanned=1),
                ConfigRepairResult(config='b', scanned=1),
            ])
        with logger.mock_capture_writer() as capture:
            await ConfigRepairService(manager).run_once()
        assert manager.force_killed is False
        # Every wait is the whole budget, and each asks about the last result
        assert manager.waits == [30.0, 30.0, 30.0]
        assert manager.seen == [0, 1, 2]
        assert capture.concat() == """\
INFO | [ConfigRepair] Finished: configs=2 rows=2 repaired=0 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""


class TestWaitIdle:
    """The repair yields the CPU of a fresh start to the startup work"""

    @pytest.mark.trio
    async def test_waits_for_the_warmups(self, monkeypatch):
        """The bytecode warmup to its end, then the models of every mod."""
        seen = []
        warmup = _WarmUp()
        monkeypatch.setattr(service_module, 'PYC_WARM_MANAGER', warmup)
        monkeypatch.setattr(service_module, 'MOD_PRELOAD', _Preload(seen))
        with logger.mock_capture_writer() as capture:
            await ConfigRepairService(FakeManager())._wait_idle()
        assert capture.concat() == ''
        # The warmup is waited for without a deadline: it is the heaviest thing
        # a fresh start does
        assert warmup.timeouts == [None]
        assert seen == ['waited']

    @pytest.mark.trio
    async def test_the_preload_has_a_ceiling(self, monkeypatch, autojump_clock):
        """A warmup of the models that is stuck must not hold the repair forever"""
        monkeypatch.setattr(service_module, 'PYC_WARM_MANAGER', _WarmUp())
        monkeypatch.setattr(service_module, 'MOD_PRELOAD', _Preload([], hang=True))
        started = service_module.trio.current_time()
        # Returns instead of hanging, and says nothing: the timeout is not a fault
        with logger.mock_capture_writer() as capture:
            await ConfigRepairService(FakeManager())._wait_idle()
        assert capture.concat() == ''
        # The ceiling of that wait is written where the wait is made
        assert service_module.trio.current_time() - started == 30


class TestRun:
    """The task of the lifespan"""

    @pytest.mark.trio
    async def test_the_startup_work_is_waited_for_first(self, monkeypatch):
        """The repair must not compete with the warmups of a fresh start."""
        order = []

        async def wait_idle(self):
            order.append('idle')

        async def wait_startup(self):
            order.append('startup')

        async def run_once(self):
            order.append('run')

        monkeypatch.setattr(ConfigRepairService, '_wait_idle', wait_idle)
        monkeypatch.setattr(ConfigRepairService, '_wait_startup', wait_startup)
        monkeypatch.setattr(ConfigRepairService, 'run_once', run_once)
        await ConfigRepairService(FakeManager()).run()
        assert order == ['idle', 'startup', 'run']

    @pytest.mark.trio
    async def test_a_failed_run_never_reaches_the_lifespan(self, monkeypatch):
        """Maintenance that broke is a warning of this task, and only of it."""
        async def breaking(self):
            raise RuntimeError('boom')

        monkeypatch.setattr(ConfigRepairService, '_wait_idle', breaking)
        with logger.mock_capture_writer() as capture:
            await ConfigRepairService(FakeManager()).run()
        lines = capture.concat().splitlines()
        assert lines[0] == 'WARNING | [ConfigRepair] Run failed: boom'
        # The traceback follows, and a repair that failed leaves the configs as
        # they were
        assert len(lines) > 1


class TestWaitStartup:
    """The repair follows the startup flow, the update check included"""

    @pytest.mark.trio
    async def test_the_startup_event_wakes_the_repair(self, autojump_clock):
        """The wait ends on the event of the startup, not on a timer."""
        async def finish():
            await trio.sleep(5)
            RESTART_MANAGER.startup_completed.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(finish)
            started = trio.current_time()
            assert await ConfigRepairService(FakeManager())._wait_startup() is None
            assert trio.current_time() - started == 5

    @pytest.mark.trio
    async def test_an_already_finished_startup_starts_the_repair(self):
        """A startup that ended before the repair asked does not hold it."""
        RESTART_MANAGER.startup_completed.set()
        assert await ConfigRepairService(FakeManager())._wait_startup() is None

    @pytest.mark.trio
    async def test_a_startup_that_restarts_never_wakes_it(self, autojump_clock):
        """The event stays unset: this process is replaced, the wait has no end."""
        RESTART_MANAGER.claim(FlowStartup())
        started = trio.current_time()
        with trio.move_on_after(3600) as scope:
            await ConfigRepairService(FakeManager())._wait_startup()
        # No timeout of its own: only the end of the process (the cancellation
        # of the task) ends the wait
        assert scope.cancelled_caught is True
        assert trio.current_time() - started == 3600


class TestClose:
    """The lifespan holds the service, and the service holds the child"""

    def test_it_stops_the_child(self):
        """A backend that shuts down mid-run does not leave the process behind"""
        manager = FakeManager()
        ConfigRepairService(manager).close()
        assert manager.close_calls == 1

    def test_the_service_is_the_entry_point(self):
        """One object of the repair reaches the lifespan, not the manager too"""
        assert isinstance(CONFIG_REPAIR, ConfigRepairService)
        assert CONFIG_REPAIR.manager is CONFIG_REPAIR_MANAGER


class _Scan:
    """The scan the backend holds, recording that it was asked for a refresh"""

    def __init__(self, names, seen):
        self.data = {name: None for name in names}
        self.seen = seen

    async def reinit(self, force=False):
        """
        Args:
            force (bool): Unused
        """
        self.seen.append('reinit')


class _WarmUp:
    """The warmup manager, recording how long it was waited for"""

    def __init__(self):
        self.timeouts = []

    def worker_wait_stopped(self, config, timeout=None):
        """
        Args:
            config (str): Unused
            timeout (float): Unused, the service waits for the end
        """
        self.timeouts.append(timeout)
        return True


class _Preload:
    """
    The warmup of every mod, recording that the service waited on it.

    Attributes:
        seen (list[str]): What the service asked for
        hang (bool): True to answer only when the caller gives up on the wait
    """

    def __init__(self, seen, hang=False):
        self.seen = seen
        self.hang = hang

    async def wait_all(self):
        """Mark the wait of the service"""
        self.seen.append('waited')
        if self.hang:
            await service_module.trio.sleep_forever()
