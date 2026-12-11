"""
Tests for the flow classes (restart_flow.py)

The steps and the check module are stand-ins: the flows only sequence them, the
order (pause, stop, update, hand over / wrap up) and the states they drive are
what these tests pin.
"""
import datetime
import time

import pytest
import trio

from alasio.backend.app.restart import daily as daily_module, restart_flow as flow_module
from alasio.backend.app.restart.daily import DailyState
from alasio.backend.app.restart.restart_base import FLOW_NAMES, INIT_FLOW, STARTING_UP, FlowCancelled
from alasio.backend.app.restart.restart_flow import FlowDaily, FlowRestart, FlowStartup, FlowUpdate
from alasio.backend.app.restart.restart_step import HandoverFailed, UpdateResult
from alasio.backend.app.restart.resume_file import ResumeRecord

NOW = datetime.datetime.now()


@pytest.fixture(autouse=True)
def daily_target(monkeypatch):
    """
    The daily target of the flow tests: 00:00

    The clock of the test process is already after it, so the crossings of the
    process under test belong to the past (a state that lived through one is
    built by the step tests, see test_restart_step.make_daily).
    """
    monkeypatch.setattr(daily_module, 'scheduled_restart_time', lambda: (0, 0))


async def run_expecting_cancel(coro):
    """
    Run the body of an interrupted flow: it must end with FlowCancelled

    The window of a cancelled flow never lets the body continue past it, so the
    tail of the flow (the handover) is unreachable after an accepted cancel.

    Args:
        coro (Coroutine): The body coroutine
    """
    with pytest.raises(FlowCancelled):
        await coro


class FakeWorkerManager:
    """The worker manager side the cancel wakes (Flow.interrupt)"""

    def __init__(self):
        self.aborts = 0

    def restart_abort(self):
        self.aborts += 1


class FakeCheck:
    """The verdict of one DeployJob.check() request"""

    def __init__(self, uptodate, local='v1', latest='v2'):
        self._uptodate = uptodate
        self.local = local
        self.latest = latest

    def uptodate(self):
        return self._uptodate


class FakeJob:
    def __init__(self, uptodate):
        self.uptodate_result = uptodate

    async def check(self):
        return FakeCheck(self.uptodate_result)


class FakePerMod:
    """The per-mod entry the pre-check of the update flow reads"""

    def __init__(self, uptodate=False):
        self.uptodate = uptodate
        self.states = []
        # a usable update source: the pre-check skips the mods without one
        self.mirrors = object()

    async def job(self):
        return FakeJob(self.uptodate)

    def set_state(self, state, **kwargs):
        self.states.append(state)


class FakeUpdateCheck:
    """
    The check module, recorded instead of executed
    """

    def __init__(self, available=('m',), uptodate=False):
        self.calls = []
        self.required = []
        self.mods = {'m': FakePerMod(uptodate)}
        self._available = list(available)
        # the master switch of the mod updates (Deploy.Update.AutoUpdate)
        self.auto = True

    def bind(self, mods=None):
        self.calls.append('bind')
        return self.mods

    def set_initial_states(self):
        self.calls.append('set_initial_states')

    def names(self, managed=True):
        return ['m']

    def start(self, names=None):
        self.calls.append('start')

    def pause(self, names=None):
        self.calls.append('pause')

    def restore(self, names=None):
        self.calls.append('restore')

    def available(self):
        return list(self._available)

    def set_state(self, name, state, error=''):
        self.calls.append(('set_state', name, state))

    def mark_restart_required(self, names, error=''):
        self.required.extend(names)


class FakeShell:
    """The shell update surface the flows ask (the archive of the package)"""

    def __init__(self, pending=False):
        """
        Args:
            pending (bool): Whether the electron archive of the package is
                pending
        """
        self.pending = pending

    async def pending_async(self):
        """The archive question, not recorded (it is not a flow step)"""
        return self.pending


class FakeManager:
    """
    The manager surface the flows drive (the single steps), recorded instead of
    executed
    """

    def __init__(self, record=None, stop_result=(True, ['cfg_a']), changed=(), failed=(),
                 handover_error=None, available=('m',), uptodate=False, shell=False):
        """
        Args:
            record (ResumeRecord): The resume intent the startup flow reads
            stop_result (tuple[bool, list[str]]): The result of stop_all
            changed (list[str]): The mods the update steps report as changed
            failed (list[str]): The mods the update steps report as failed
            handover_error (Exception): Raised by the handover step
            available (list[str]): The mods with an available update
            uptodate (bool): The pre-check verdict of the available mods
            shell (bool): Whether the electron archive of the package is
                pending
        """
        self.calls = []
        self.record = record
        self.stop_result = stop_result
        self.changed = list(changed)
        self.failed = list(failed)
        self.handover_error = handover_error
        self.handed_over = []
        self.shell = FakeShell(pending=shell)
        self.views = 0
        self.worker_manager = FakeWorkerManager()
        self.update_check = FakeUpdateCheck(available=available, uptodate=uptodate)
        daily = DailyState()
        daily.note_full_update(NOW.timestamp())
        # a full update of this process covers the crossing of the day
        self.daily = daily

    # ------------------------------------------------------------------
    # The steps: recorded instead of executed
    # ------------------------------------------------------------------

    async def read_resume_intent(self):
        self.calls.append('read_resume_intent')
        return self.record

    async def queued_resume_list(self):
        self.calls.append('queued_resume_list')
        return ['cfg_q']

    async def full_update(self, flow=None):
        self.calls.append('full_update')
        return list(self.changed)

    async def update_mods(self, names, flow=None):
        self.calls.append(('update_mods', list(names)))
        return UpdateResult(list(self.changed), list(self.failed))

    async def stop_all(self, flow=None, timeout=None):
        self.calls.append(('stop_all', flow.name if flow is not None else ''))
        return self.stop_result

    async def maybe_upgrade_to_daily(self, flow):
        self.calls.append('maybe_upgrade_to_daily')
        return False

    async def handover(self, flow, reason, resume_list=None, actions=None):
        if resume_list is None:
            # the real manager reads the queued starts inside its frozen section
            # when a flow stopped no worker (see RestartStep.handover)
            resume_list = await self.queued_resume_list()
        self.calls.append(('handover', reason, list(resume_list)))
        if self.handover_error is not None:
            raise self.handover_error
        self.handed_over.append(flow.name)

    async def wrap_up(self, flow, resume_list=None):
        self.calls.append(('wrap_up', sorted(resume_list or ())))

    def publish_view(self):
        """The flow view push of the manager (the window announces itself)"""
        self.views += 1

    async def push_view(self):
        """The async view push the cancel of a flow triggers"""
        self.views += 1


@pytest.fixture
def migration(monkeypatch):
    """
    The config migration of the startup, recorded instead of executed

    The pass needs nothing of the manager, so the flow calls it where it lives
    (``config_migration.gate``) and the test replaces it there, the way
    ``has_supervisor`` is replaced for the flows without a supervisor.

    Returns:
        list: One marker per call
    """
    calls = []

    async def migrate_scanned_configs():
        calls.append(True)

    monkeypatch.setattr(flow_module.config_migration, 'migrate_scanned_configs', migrate_scanned_configs)
    return calls


class TestFlowRestart:
    """The user restart flow"""

    @pytest.mark.trio
    async def test_happy_path(self):
        manager = FakeManager()
        await FlowRestart(manager).run()
        assert manager.calls == [
            ('stop_all', 'restart'), 'maybe_upgrade_to_daily', ('handover', 'user request', ['cfg_a'])]
        assert manager.update_check.calls == ['pause']
        assert manager.handed_over == ['restart']

    @pytest.mark.trio
    async def test_cancelled_stop_wraps_up(self):
        manager = FakeManager(stop_result=(False, []))
        await FlowRestart(manager).run()
        assert manager.calls == [('stop_all', 'restart'), ('wrap_up', [])]
        assert manager.handed_over == []

    @pytest.mark.trio
    async def test_a_cancel_inside_the_window_never_hands_over(self):
        """
        An accepted cancel ends the flow: the window raises FlowCancelled out
        of the body, the handover is never reached and the wrap-up resumes what
        the flow stopped
        """
        manager = FakeManager()
        entered = trio.Event()
        release = trio.Event()

        async def stop_all(one=None, timeout=None):
            manager.calls.append(('stop_all', one.name))
            entered.set()
            await release.wait()
            return True, ['cfg_a']

        manager.stop_all = stop_all
        flow = FlowRestart(manager)
        async with trio.open_nursery() as nursery:
            nursery.start_soon(run_expecting_cancel, flow.run())
            await entered.wait()
            assert flow.cancellable is True
            # exactly what the rpc layer does (cancel_restart)
            await flow.cancel()
        assert manager.handed_over == []
        assert manager.calls == [('stop_all', 'restart'), ('wrap_up', [])]
        assert manager.update_check.calls == ['pause']

    @pytest.mark.trio
    async def test_handover_failure_wraps_up_the_workers(self):
        manager = FakeManager(handover_error=HandoverFailed('no supervisor'))
        await FlowRestart(manager).run()
        assert manager.calls == [
            ('stop_all', 'restart'), 'maybe_upgrade_to_daily',
            ('handover', 'user request', ['cfg_a']), ('wrap_up', ['cfg_a'])]
        assert manager.handed_over == []

    @pytest.mark.trio
    async def test_the_window_closes_at_the_point_of_no_return(self):
        manager = FakeManager()
        flow = FlowRestart(manager)
        inside = []

        async def stop_all(one=None, timeout=None):
            inside.append(flow.cancellable)
            return True, ['cfg_a']

        manager.stop_all = stop_all
        await flow.run()
        # the wait for the workers is cancellable, the handover is not
        assert inside == [True]
        assert flow.cancellable is False
        assert manager.views == 2

    @pytest.mark.trio
    async def test_the_cancel_window_is_closed_before_the_handover(self):
        manager = FakeManager()
        flow = FlowUpdate(manager)
        seen = []

        async def handover(one, reason, resume_list, actions=None):
            seen.append(one.cancellable)

        manager.handover = handover
        await flow.run()
        assert seen == [False]

    @pytest.mark.trio
    async def test_the_upgrade_closes_the_window(self):
        manager = FakeManager()

        async def upgrade(flow):
            flow.upgrade_to_daily()
            return True

        manager.maybe_upgrade_to_daily = upgrade
        flow = FlowRestart(manager)
        await flow.run()
        assert flow.upgraded is True
        assert flow.cancellable is False


class TestFlowUpdate:
    """The user update flow"""

    @pytest.mark.trio
    async def test_noop_when_the_pre_check_finds_everything_up_to_date(self):
        manager = FakeManager(uptodate=True)
        await FlowUpdate(manager).run()
        assert manager.calls == [('wrap_up', [])]
        assert ('set_state', 'm', 'uptodate') in manager.update_check.calls
        assert manager.handed_over == []

    @pytest.mark.trio
    async def test_a_cancel_during_the_pre_check_never_hands_over(self):
        """
        The read-only pre-check is inside the cancellable window: an accepted
        cancel must end the flow there (nothing stopped, nothing written, no
        handover)
        """
        manager = FakeManager()
        entered = trio.Event()
        release = trio.Event()

        async def gated_job():
            entered.set()
            await release.wait()
            return FakeJob(True)

        manager.update_check.mods['m'].job = gated_job
        flow = FlowUpdate(manager)
        async with trio.open_nursery() as nursery:
            nursery.start_soon(run_expecting_cancel, flow.run())
            await entered.wait()
            assert flow.cancellable is True
            await flow.cancel()
        assert manager.handed_over == []
        assert manager.calls == [('wrap_up', [])]
        assert manager.update_check.calls == ['pause', ('set_state', 'm', 'queued')]

    @pytest.mark.trio
    async def test_applies_and_hands_over(self):
        manager = FakeManager(changed=['m'])
        await FlowUpdate(manager).run()
        assert manager.calls == [
            ('stop_all', 'update'), ('update_mods', ['m']),
            'maybe_upgrade_to_daily', ('handover', 'update', ['cfg_a'])]
        assert ('set_state', 'm', 'queued') in manager.update_check.calls
        assert ('set_state', 'm', 'stopping') in manager.update_check.calls
        assert manager.handed_over == ['update']

    @pytest.mark.trio
    async def test_a_failed_update_keeps_the_backend_running_and_resumes_the_configs(self):
        """
        A failed update is reported without a handover: the backend keeps
        running, and every config the flow stopped is resumed, including the
        config that belongs to the failed mod (a file that still works must not
        lose its running state; a broken one reports its own error on start)
        """
        manager = FakeManager(changed=['m'], failed=['m'])
        await FlowUpdate(manager).run()
        assert manager.calls == [
            ('stop_all', 'update'), ('update_mods', ['m']),
            'maybe_upgrade_to_daily', ('wrap_up', ['cfg_a'])]
        assert manager.handed_over == []
        assert manager.update_check.required == []

    @pytest.mark.trio
    async def test_a_failed_update_upgraded_to_daily_still_hands_over(self):
        """
        A user update crossing the daily target becomes the daily maintenance:
        its restart is not blocked by the failed mod
        """
        manager = FakeManager(changed=['m'], failed=['m'])

        async def upgrade(flow):
            flow.upgrade_to_daily()
            return True

        manager.maybe_upgrade_to_daily = upgrade
        await FlowUpdate(manager).run()
        assert manager.calls[-1] == ('handover', 'update', ['cfg_a'])
        assert manager.handed_over == ['update']

    @pytest.mark.trio
    async def test_noop_without_an_available_update(self):
        manager = FakeManager(available=())
        await FlowUpdate(manager).run()
        # no mod of the scope: no pre-check, the maintenance degenerates into
        # the stop + handover of a plain restart
        assert manager.calls == [
            ('stop_all', 'update'), ('update_mods', []),
            'maybe_upgrade_to_daily', ('handover', 'update', ['cfg_a'])]

    @pytest.mark.trio
    async def test_handover_failure_marks_the_written_mods(self):
        manager = FakeManager(changed=['m'], handover_error=HandoverFailed('no supervisor'))
        await FlowUpdate(manager).run()
        assert manager.update_check.required == ['m']
        assert manager.calls[-1] == ('wrap_up', ['cfg_a'])

    @pytest.mark.trio
    async def test_the_pre_check_failure_does_not_stop_the_update(self):
        manager = FakeManager()

        class BrokenJob(FakeJob):
            async def check(self):
                raise OSError('mirror is down')

        async def broken_job():
            return BrokenJob(False)

        manager.update_check.mods['m'] = FakePerMod()
        manager.update_check.mods['m'].job = broken_job
        await FlowUpdate(manager).run()
        assert ('stop_all', 'update') in manager.calls


class TestFlowDaily:
    """The daily maintenance flow"""

    @pytest.mark.trio
    async def test_stops_updates_and_hands_over(self):
        manager = FakeManager(changed=['m'])
        await FlowDaily(manager).run()
        assert manager.calls == [
            ('stop_all', 'daily'), 'full_update', ('handover', 'daily', ['cfg_a'])]
        assert manager.update_check.calls == ['pause']
        assert manager.handed_over == ['daily']

    @pytest.mark.trio
    async def test_stop_cancelled_wraps_up(self):
        manager = FakeManager(stop_result=(False, []))
        await FlowDaily(manager).run()
        assert manager.calls == [('stop_all', 'daily'), ('wrap_up', [])]


@pytest.mark.usefixtures('migration')
class TestFlowStartup:
    """The process startup flow"""

    @pytest.mark.trio
    async def test_without_a_record_runs_the_full_update_and_starts_the_checks(self):
        manager = FakeManager()
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent', 'full_update']
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_the_mod_updates_off_skip_the_full_update(self):
        """
        Deploy.Update.AutoUpdate = false: with every mod 'disabled' the startup
        applies nothing -- it does not call the full update at all (the step
        would be empty) and is never handed over for an update. The startup
        marks nothing either: the crossings before this process started belong
        to the past (its own restart is their restart half), and a crossing it
        lived through is served by the daily flow
        """
        manager = FakeManager(changed=['m'])
        manager.update_check.auto = False
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent']
        assert manager.handed_over == []
        assert manager.daily.is_due() is False
        # the checks start all the same (a disabled mod starts no sequence, but
        # the call is part of the startup)
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_a_fresh_record_skips_the_full_update(self):
        """
        The process this one replaces checked a moment ago (the daily restart
        checks right before its handover, a convergence handover follows the
        update it applied): the new backend does not repeat the check, and the
        completion time is carried into this process so the window is always
        measured from the last real check
        """
        checked_at = time.time()
        record = ResumeRecord(ts=0.0, owner='restart', configs=['cfg_a'], actions=[],
                              updated_all_at=checked_at)
        manager = FakeManager(record=record)
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent']
        assert manager.daily.updated_all_at == checked_at
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_an_old_record_runs_the_full_update(self):
        """A record older than the window is stale: the tree is converged now"""
        record = ResumeRecord(ts=0.0, owner='restart', configs=['cfg_a'], actions=[],
                              updated_all_at=time.time() - 3600.0)
        manager = FakeManager(record=record)
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent', 'full_update']
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_without_a_supervisor_the_startup_applies_nothing(self, monkeypatch):
        """
        The backend cannot replace itself without a parent process: an applied
        update could only take effect in the new process, so nothing is checked
        and nothing is applied
        """
        monkeypatch.setattr(flow_module, 'has_supervisor', lambda: False)
        manager = FakeManager(changed=['m'])
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent']
        assert manager.handed_over == []
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_the_configs_are_migrated_before_the_checks_start(self, monkeypatch):
        """
        The stored config data follows the files in this process before any
        config is served: the migration runs once the handover branch was
        passed, and before the check sequences (which start the workers)
        """
        manager = FakeManager()
        seen = []

        async def migrate_scanned_configs():
            seen.append(list(manager.update_check.calls))

        monkeypatch.setattr(flow_module.config_migration, 'migrate_scanned_configs', migrate_scanned_configs)
        await FlowStartup(manager).run()
        assert seen == [['bind', 'set_initial_states']]
        assert manager.update_check.calls == ['bind', 'set_initial_states', 'start']

    @pytest.mark.trio
    async def test_a_convergence_does_not_migrate(self, migration):
        """
        The changed tree hands the process over: the new process serves the new
        files and runs the migration itself, so this one leaves the data to it
        """
        manager = FakeManager(changed=['m'])
        await FlowStartup(manager).run()
        assert manager.handed_over == ['startup']
        assert migration == []

    @pytest.mark.trio
    async def test_a_convergence_hands_the_process_over(self):
        manager = FakeManager(changed=['m'])
        await FlowStartup(manager).run()
        assert manager.calls == ['read_resume_intent', 'full_update', 'queued_resume_list',
                                 ('handover', 'startup convergence', ['cfg_q'])]
        # nothing is started before the handover: the new process owns the checks
        assert manager.update_check.calls == ['bind', 'set_initial_states']

    @pytest.mark.trio
    async def test_a_failed_convergence_marks_and_wraps_up(self):
        manager = FakeManager(changed=['m'], handover_error=HandoverFailed('no supervisor'))
        await FlowStartup(manager).run()
        assert manager.update_check.required == ['m']
        assert manager.calls[-1] == ('wrap_up', [])

    @pytest.mark.trio
    async def test_a_failed_flow_wraps_up(self):
        manager = FakeManager()

        async def broken(flow=None):
            raise OSError('the disk is gone')

        manager.full_update = broken
        await FlowStartup(manager).run()
        assert manager.calls[-1] == ('wrap_up', [])


class TestFlowClasses:
    """The classes the manager claims the slot with (the entries name them)"""

    # The four flow classes, in the order of FLOW_NAMES
    CLASSES = (FlowStartup, FlowRestart, FlowUpdate, FlowDaily)

    def test_every_flow_name_has_its_class(self):
        assert [cls.name for cls in self.CLASSES] == list(FLOW_NAMES)

    def test_the_user_entries_refuse_every_flow_of_the_slot(self):
        # a user request answers every flow that may own the backend; the
        # internal entries (startup / daily) never answer a user
        user_entries = [cls for cls in self.CLASSES if cls.REFUSALS]
        assert [cls.name for cls in user_entries] == ['restart', 'update']
        for cls in user_entries:
            # the startup window (init and the startup flow) refuses a request
            # alike, the other flows tell what the backend is busy with
            assert set(cls.REFUSALS) == {INIT_FLOW, *FLOW_NAMES}
            assert cls.REFUSALS[INIT_FLOW] == STARTING_UP
            assert cls.REFUSALS[FlowStartup.name] == STARTING_UP
            for message in cls.REFUSALS.values():
                assert isinstance(message, str) and message

    def test_cancellability_is_not_a_class_property(self):
        # only the window a body opens makes a flow cancellable: no flow class
        # declares it
        for cls in self.CLASSES:
            assert not hasattr(cls, 'CANCELLABLE')
