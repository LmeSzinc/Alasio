"""
Tests for the entries and the run of the restart manager (restart_manager.py)

The flow bodies are fakes over the real slot: a fixture replaces ``Flow.run``
of the four classes (they signal the test instead of doing the work), the rest
of the manager -- the entries, the claim, the flow state machine and run() --
is the real one. Every fake body signals its start, holds until the test
releases it and signals its end, so the tests drive the slot from the outside.
"""
import datetime

import pytest
import trio
import trio.testing

from alasio.backend.app.restart import daily as daily_module
from alasio.backend.app.restart.daily import DailyState
from alasio.backend.app.restart.restart_base import FLOW_NAMES, INIT_FLOW, STARTING_UP, FlowRefused
from alasio.backend.app.restart.restart_flow import FlowDaily, FlowRestart, FlowStartup, FlowUpdate
from alasio.backend.app.restart.restart_manager import RestartManager
from alasio.logger import logger

NOW = datetime.datetime(2026, 10, 13, 4, 0)


@pytest.fixture(autouse=True)
def daily_target(monkeypatch):
    """
    The daily target of the manager tests: 03:50

    The manager builds its daily bookkeeping at construction and the state
    reads the target once: a test that needs a pending crossing moves the
    boundary of the state back (see TestDailyRequest).
    """
    monkeypatch.setattr(daily_module, 'scheduled_restart_time', lambda: (3, 50))


class FakeWorkerManager:
    """
    Worker manager stand-in: the manager only wakes its graceful wait on a cancel
    """

    def __init__(self):
        self.abort_calls = 0

    def restart_abort(self):
        self.abort_calls += 1


class FakeManager(RestartManager):
    """
    The manager under test with the Restart topic push recorded

    The slot, the entries, the claim, the flow state machine and run() are the
    real ones: only the flow bodies are replaced (the ``fake_bodies`` fixture)
    and the topic push is recorded instead of published.
    """

    def __init__(self, daily=None, worker_manager=None):
        self.records = []
        self.started = {name: trio.Event() for name in FLOW_NAMES}
        self.hold = {name: trio.Event() for name in FLOW_NAMES}
        self.finished = {name: trio.Event() for name in FLOW_NAMES}
        self.views = []
        # the slot state of every drain the manager spawned (the resume queue
        # is the manager's task, see _run_flow)
        self.drains = []
        super().__init__(worker_manager=worker_manager if worker_manager is not None else FakeWorkerManager(),
                         daily=daily if daily is not None else DailyState())

    async def push_view(self):
        """The Restart topic push, recorded instead of published"""
        self.views.append(self.view())

    async def resume_queue(self):
        """The drain the manager spawns when a flow released the slot"""
        self.drains.append(self.flow_running)


@pytest.fixture(autouse=True)
def fake_bodies(monkeypatch):
    """
    The body of every flow class replaced by one that signals the test

    The manager tests own the slot and the flow state machine, not the work of
    the flows: the fake body sets the start event of its flow, holds inside its
    cancellation window until the test releases it and records how the flow
    ended (a cancelled body never continues past the window: see the marker
    below).
    """

    async def fake_run(self):
        manager = self.manager
        manager.started[self.name].set()
        try:
            with self.cancel_window('the handover started'):
                await manager.hold[self.name].wait()
            if self.cancelled:
                # unreachable: the window raises FlowCancelled when a cancelled
                # body leaves it. A record here means the body continued past
                # its window (the assert of the tests compares the records)
                manager.records.append(('continued after a cancel', self.name))
        finally:
            manager.records.append(('cancelled' if self.cancelled else 'done', self.name))
            manager.finished[self.name].set()

    for flow_cls in (FlowStartup, FlowRestart, FlowUpdate, FlowDaily):
        monkeypatch.setattr(flow_cls, 'run', fake_run)


class Harness:
    """
    A running manager with fake flow bodies

    Attributes:
        manager (FakeManager): The manager under test
        nursery (trio.Nursery): The nursery run() was started in
    """

    def __init__(self, nursery, daily=None):
        self.nursery = nursery
        self.manager = FakeManager(daily=daily)

    @classmethod
    async def start(cls, nursery, daily=None):
        """
        Run the manager and wait for it to claim the startup flow
        """
        h = cls(nursery, daily=daily)
        nursery.start_soon(h.manager.run)
        await trio.testing.wait_all_tasks_blocked()
        return h

    @property
    def records(self):
        return self.manager.records

    def release(self, name):
        self.manager.hold[name].set()

    async def run_idle(self):
        """
        Let the startup flow end: the backend is idle afterwards
        """
        await self.manager.started['startup'].wait()
        self.release('startup')
        await self.manager.finished['startup'].wait()
        await trio.testing.wait_all_tasks_blocked()
        assert self.manager.flow_name == ''


class TestRun:
    """The lifespan entry: the init slot and the manager nursery"""

    @pytest.mark.trio
    async def test_run_enters_init_and_claims_the_startup_flow(self):
        async with trio.open_nursery() as nursery:
            h = Harness(nursery)
            assert h.manager.flow_name == ''
            nursery.start_soon(h.manager.run)
            # run() enters its nursery, the init slot and the startup flow
            # claim in one synchronous section: the process is served from its
            # first instruction on
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.flow_name == 'startup'
            assert h.manager.current.name == 'startup'
            h.release('startup')
            await h.manager.finished['startup'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.flow_name == ''
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_run_ends_with_the_nursery(self):
        manager = FakeManager()
        async with trio.open_nursery() as nursery:
            nursery.start_soon(manager.run)
            await trio.testing.wait_all_tasks_blocked()
            assert manager.nursery is not None
            nursery.cancel_scope.cancel()
        # the manager released its state on the way out
        assert manager.nursery is None

    @pytest.mark.trio
    async def test_requests_before_run_are_refused(self):
        manager = FakeManager()
        # the backend does not serve flows yet: the user answer is the startup
        # window, an internal entry is an error
        with pytest.raises(FlowRefused) as e:
            manager.restart()
        assert str(e.value) == STARTING_UP
        with pytest.raises(FlowRefused) as e:
            manager.update_apply()
        assert str(e.value) == STARTING_UP
        assert manager.request_daily() is None
        with pytest.raises(RuntimeError, match='does not run'):
            manager.request_startup()
        with pytest.raises(RuntimeError, match='does not run'):
            manager.spawn(_never)

    @pytest.mark.trio
    async def test_spawn_runs_in_the_manager_nursery(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            started = trio.Event()

            async def task():
                started.set()

            h.manager.spawn(task)
            await started.wait()
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_the_resume_queue_drains_after_the_slot_release(self, monkeypatch):
        """The manager drains what was queued while a flow owned the backend:
        the resume queue is spawned once the slot is released, so its read
        happens when no flow owns the backend any more -- a start accepted
        while the flow ran is in that read, a start accepted after the release
        starts directly. A flow that handed over (frozen: the resume file owns
        the queue, the process is being replaced) drains nothing."""

        async def body_plain(self):
            await trio.sleep(0)

        async def body_handover(self):
            await trio.sleep(0)
            # what the handover of a flow leaves behind: the resume intent is
            # published and the process is being replaced
            self.manager.frozen = True

        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            # the startup flow released the slot: the queue ran with the slot
            # free (its read happens when no flow owns the backend any more)
            assert h.manager.drains == [False]
            monkeypatch.setattr(FlowRestart, 'run', body_plain)
            h.manager.restart()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.drains == [False, False]
            monkeypatch.setattr(FlowRestart, 'run', body_handover)
            h.manager.restart()
            await trio.testing.wait_all_tasks_blocked()
            # the handover left the resume file in charge: nothing is drained
            assert h.manager.drains == [False, False]
            assert h.manager.flow_name == ''
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_the_manager_serves_nothing_when_the_teardown_starts(self, monkeypatch):
        """
        The manager's nursery is cleared before the flows are cancelled and
        joined: a flow ending in that window (the shutdown) starts nothing --
        the release of the slot pushes no view and the drain spawns no queue,
        the tasks would only be swallowed by the cancellation
        """
        joining = trio.Event()

        async def body(self):
            try:
                await trio.sleep_forever()
            except trio.Cancelled:
                # hold the teardown open: the manager is joining this flow
                with trio.CancelScope(shield=True):
                    await joining.wait()
                raise

        monkeypatch.setattr(FlowStartup, 'run', body)
        manager = FakeManager()
        async with trio.open_nursery() as nursery:
            nursery.start_soon(manager.run)
            await trio.testing.wait_all_tasks_blocked()
            views = len(manager.views)
            nursery.cancel_scope.cancel()
            with trio.CancelScope(shield=True):
                try:
                    await trio.testing.wait_all_tasks_blocked()
                    # the teardown is in flight (the flow is being joined) and the
                    # manager already serves no task
                    assert manager.nursery is None
                    joining.set()
                    # the release of the slot and the drain both find no nursery
                    await trio.testing.wait_all_tasks_blocked()
                    assert len(manager.views) == views
                    assert manager.drains == []
                finally:
                    # never leave the held task waiting, even on a failure
                    joining.set()

    @pytest.mark.trio
    async def test_a_flow_ending_without_a_nursery_drains_nothing(self, monkeypatch):
        """
        The drain belongs to the running manager: a flow ending with the
        nursery cleared spawns no queue (it would raise into the flow's tail
        instead) -- the queued starts belong to the process that is going down
        """

        async def body(self):
            return

        monkeypatch.setattr(FlowRestart, 'run', body)
        manager = FakeManager()
        assert manager.nursery is None
        await manager._run_flow(FlowRestart(manager))
        assert manager.drains == []

    @pytest.mark.trio
    async def test_a_failing_body_releases_the_slot(self, monkeypatch):
        async def broken(self):
            raise ValueError('the body failed')

        # one body of the fixture replaced: the failure is reported and the
        # manager keeps serving the requests
        monkeypatch.setattr(FlowRestart, 'run', broken)
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.restart()
            assert h.manager.flow_name == 'restart'
            await trio.testing.wait_all_tasks_blocked()
            # the slot is free again and the next request is served as usual
            assert h.manager.flow_name == ''
            assert h.manager.restart() is not None
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_abandon_startup_releases_the_init_slot(self):
        manager = FakeManager()
        manager.enter_init()
        assert manager.flow_name == INIT_FLOW
        manager.abandon_startup()
        assert manager.flow_name == ''
        # a second call is a no-op
        manager.abandon_startup()
        assert manager.flow_name == ''


class TestStartupCompleted:
    """
    The event the startup announces its end with.

    The work that must not run before the configs of the install are settled
    waits on it (the startup repair): the event says "the startup ended and this
    process keeps running", so a startup that handed over never sets it.
    """

    @pytest.mark.trio
    async def test_a_startup_that_ended_sets_it(self):
        """The backend is idle: the work waiting for the startup may go on."""
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            assert h.manager.startup_completed.is_set() is False
            await h.run_idle()
            assert h.manager.startup_completed.is_set() is True
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_a_startup_that_restarts_never_sets_it(self, monkeypatch):
        """A handover replaces the process: the new one announces its own."""

        async def body_handover(self):
            await trio.sleep(0)
            # what the handover of the startup leaves behind: the resume intent
            # is published and the process is being replaced
            self.manager.frozen = True
            self.manager.finished[self.name].set()

        monkeypatch.setattr(FlowStartup, 'run', body_handover)
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.manager.finished['startup'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.startup_completed.is_set() is False
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_a_failed_startup_sets_it(self, monkeypatch):
        """The backend keeps running after a failed startup: nothing restarts."""

        async def broken(self):
            self.manager.finished[self.name].set()
            raise ValueError('the startup failed')

        monkeypatch.setattr(FlowStartup, 'run', broken)
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.manager.finished['startup'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.startup_completed.is_set() is True
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_an_abandoned_startup_sets_it(self):
        """No startup flow will ever run in this process."""
        manager = FakeManager()
        manager.enter_init()
        manager.abandon_startup()
        assert manager.startup_completed.is_set() is True


async def _never(*args):
    """Task that does nothing (the manager is not running in that test)"""


def flow_entries(manager):
    """
    The entry that claims each flow, by flow name

    The user entries are named after the rpc that drives them (restart /
    update_apply), the internal ones carry the request_ prefix (the lifespan,
    the daily task).
    """
    return {
        'restart': manager.restart,
        'update': manager.update_apply,
        'daily': manager.request_daily,
    }


class TestRefusals:
    """The refusal matrix of the user entries"""

    @pytest.mark.trio
    @pytest.mark.parametrize("current, requested, message", [
        ('startup', 'restart', STARTING_UP),
        ('startup', 'update', STARTING_UP),
        ('restart', 'restart', 'A restart is already in progress'),
        ('restart', 'update', 'A restart is in progress; the updates are checked and applied right after it'),
        ('update', 'update', 'An update is already in progress'),
        ('update', 'restart', 'An update is in progress; the backend restarts by itself when it finishes'),
        ('daily', 'restart', 'The daily maintenance is in progress (it includes the restart)'),
        ('daily', 'update', 'The daily maintenance is in progress (it includes the full update)'),
    ])
    async def test_refusal_matrix(self, current, requested, message):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            entries = flow_entries(h.manager)
            if current != 'startup':
                await h.run_idle()
                entries[current]()
            await h.manager.started[current].wait()
            with pytest.raises(FlowRefused) as e:
                entries[requested]()
            assert str(e.value) == message
            # the flow in flight is untouched by the refused request
            assert h.manager.flow_name == current
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_a_claimed_flow_keeps_the_slot_until_its_body_ends(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.update_apply()
            await h.manager.started['update'].wait()
            h.release('update')
            await h.manager.finished['update'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.flow_name == ''
            assert h.records == [('done', 'startup'), ('done', 'update')]
            nursery.cancel_scope.cancel()


class TestCancel:
    """The cancellation windows of the cancellable flows"""

    @pytest.mark.trio
    async def test_cancel_restart_interrupts_the_flow(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.restart()
            await h.manager.started['restart'].wait()
            assert h.manager.cancellable is True
            await h.manager.cancel_restart()
            await h.manager.finished['restart'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.records == [('done', 'startup'), ('cancelled', 'restart')]
            assert h.manager.flow_name == ''
            assert h.manager.cancellable is False
            assert h.manager.worker_manager.abort_calls == 1
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_before_the_window_opened_is_refused(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.restart()
            # no await since the claim: the body did not open its window yet
            assert h.manager.flow_name == 'restart'
            assert h.manager.cancellable is False
            with pytest.raises(FlowRefused) as e:
                await h.manager.cancel_restart()
            assert str(e.value) == 'The restart has no cancellable phase to interrupt'
            # the flow is untouched and runs to its end
            h.release('restart')
            await h.manager.finished['restart'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.records == [('done', 'startup'), ('done', 'restart')]
            assert h.manager.flow_name == ''
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_a_cancelled_flow_is_reported_as_cancelled(self):
        """
        An accepted cancel is an expected end of the flow, not a failure: the
        manager reports it as a cancellation and keeps serving the slot
        """
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.restart()
            await h.manager.started['restart'].wait()
            with logger.mock_capture_writer() as capture:
                await h.manager.cancel_restart()
                await h.manager.finished['restart'].wait()
            assert capture.fd.any_contains('The restart flow was cancelled')
            assert not capture.fd.any_contains('failed')
            assert h.manager.flow_name == ''
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_refused_without_a_flow(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            for cancel in (h.manager.cancel_restart, h.manager.cancel_apply):
                with pytest.raises(FlowRefused) as e:
                    await cancel()
                assert 'is in progress' in str(e.value)
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_refused_for_another_flow(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.update_apply()
            await h.manager.started['update'].wait()
            with pytest.raises(FlowRefused) as e:
                await h.manager.cancel_restart()
            assert str(e.value) == 'No restart is in progress'
            await h.manager.cancel_apply()
            await h.manager.finished['update'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert ('cancelled', 'update') in h.records
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_refused_twice(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            flow = h.manager.restart()
            await h.manager.started['restart'].wait()
            # the first cancel was accepted (the flow is winding down): the
            # second one is refused with the "already cancelled" message (the
            # flow is then gone and the refusal becomes "no restart")
            flow.cancelled = True
            with pytest.raises(FlowRefused) as e:
                await h.manager.cancel_restart()
            assert str(e.value) == 'The restart was already cancelled'
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_refused_after_the_upgrade(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            flow = h.manager.restart()
            flow.upgrade_to_daily()
            assert flow.upgraded is True
            assert h.manager.upgraded is True
            assert h.manager.cancellable is False
            with pytest.raises(FlowRefused) as e:
                await h.manager.cancel_restart()
            assert str(e.value) == 'The daily maintenance (upgraded from this flow) cannot be cancelled'
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_cancel_refused_past_the_point_of_no_return(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.update_apply()
            await h.manager.started['update'].wait()
            h.manager.current.close_window()
            with pytest.raises(FlowRefused) as e:
                await h.manager.cancel_apply()
            assert str(e.value) == ('The update is past its point of no return '
                                    '(the handover started) and cannot be cancelled')
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_interrupt_stops_any_flow(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            flow = h.manager.current
            await flow.interrupt()
            assert flow.cancelled is True
            assert flow.cancellable is False
            await h.manager.finished['startup'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert ('cancelled', 'startup') in h.records
            assert h.manager.flow_name == ''
            nursery.cancel_scope.cancel()


class TestDailyRequest:
    """The daily entry: claim an idle slot, serve the crossing of a starting backend"""

    @staticmethod
    def _cross(daily):
        """
        Make the clock of the state show a crossing (a process started before
        the target): the boundary moves back one day, the crossing of today is
        detected on the next judgment
        """
        daily.seen -= datetime.timedelta(days=1)

    @pytest.mark.trio
    async def test_daily_claims_an_idle_slot(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            flow = h.manager.request_daily()
            assert flow is not None and flow.name == 'daily'
            assert h.manager.cancellable is False
            await h.manager.started['daily'].wait()
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    @pytest.mark.parametrize("current, served", [
        ('restart', False),
        ('update', False),
        ('daily', False),
        ('startup', True),
    ])
    async def test_daily_skipped_while_a_flow_runs(self, current, served):
        """
        An occupied slot is not an error. A restart / update flow in flight
        serves the crossing itself (it upgrades into the daily maintenance),
        a daily flow is one already, and a starting backend serves it with its
        own startup (the process just started: its young workers are the
        restart half of the daily action)
        """
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            entries = flow_entries(h.manager)
            if current != 'startup':
                await h.run_idle()
                entries[current]()
            await h.manager.started[current].wait()
            self._cross(h.manager.daily)
            assert h.manager.request_daily() is None
            assert h.manager.daily.is_due() is not served
            assert h.manager.flow_name == current
            nursery.cancel_scope.cancel()


class TestView:
    """The flow view published on the Restart topic"""

    @pytest.mark.trio
    async def test_the_view_follows_the_slot(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            h.manager.restart()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.views[-1] == {'flow': 'restart', 'cancellable': True, 'upgraded': False}
            h.manager.current.upgrade_to_daily()
            h.release('restart')
            await h.manager.finished['restart'].wait()
            await trio.testing.wait_all_tasks_blocked()
            assert h.manager.views[-1] == {'flow': '', 'cancellable': False, 'upgraded': False}
            nursery.cancel_scope.cancel()


class TestFlowCreation:
    """The claim builds the object of the flow class the entry names"""

    @pytest.mark.parametrize("entry, flow_cls", [
        ('request_startup', FlowStartup),
        ('restart', FlowRestart),
        ('update_apply', FlowUpdate),
        ('request_daily', FlowDaily),
    ])
    def test_every_entry_claims_its_own_flow_class(self, entry, flow_cls):
        manager = RestartManager()
        # the daily entry claims an idle slot only while the manager runs
        manager.nursery = object()
        claimed = []
        manager._claim = lambda cls: claimed.append(cls)
        getattr(manager, entry)()
        assert claimed == [flow_cls]

    @pytest.mark.trio
    async def test_the_claim_builds_the_object_of_the_class(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            flow = h.manager.current
            assert type(flow) is FlowStartup
            assert flow.manager is h.manager
            nursery.cancel_scope.cancel()

    @pytest.mark.trio
    async def test_every_claim_creates_a_new_flow(self):
        async with trio.open_nursery() as nursery:
            h = await Harness.start(nursery)
            await h.run_idle()
            first = h.manager.restart()
            await h.manager.started['restart'].wait()
            h.release('restart')
            await h.manager.finished['restart'].wait()
            await trio.testing.wait_all_tasks_blocked()
            # a flow object belongs to one run: the next claim builds a new one
            second = h.manager.restart()
            assert second is not first
            assert second.cancelled is False
            nursery.cancel_scope.cancel()


class TestStates:
    """The plain state the sync world reads"""

    def test_fresh_manager_is_idle(self):
        manager = RestartManager()
        assert manager.current is None
        assert manager.frozen is False
        assert manager.nursery is None
        assert manager.flow_name == ''
        assert manager.flow_running is False

    def test_reset(self):
        manager = RestartManager()
        manager.current = FlowRestart(manager)
        manager.frozen = True
        manager.nursery = object()
        manager.reset()
        assert manager.current is None
        assert manager.frozen is False
        assert manager.nursery is None
