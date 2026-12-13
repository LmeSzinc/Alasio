"""
Tests for the single steps of the flows (restart_step.py)

The worker manager, the check module and the resume file IO are stand-ins: the
steps only drive their interface, the sequences (stop, hand over, resume the
queue, wrap up) are what these tests pin.
"""
import datetime
from types import SimpleNamespace

import pytest

from alasio.backend.app.restart import daily as daily_module, restart_step as step_module
from alasio.backend.app.restart.daily import DailyState
from alasio.backend.app.restart.restart_base import FlowRefused
from alasio.backend.app.restart.restart_flow import FlowDaily, FlowRestart, FlowStartup, FlowUpdate
from alasio.backend.app.restart.restart_manager import RestartManager
from alasio.backend.app.restart.restart_step import HandoverFailed, local_site_packages
from alasio.backend.app.restart.resume_file import OWNER_RESTART
from alasio.backend.topic.restart import RestartSource
from alasio.logger import logger

NOW = datetime.datetime.now()


class FakeWorkerManager:
    """
    Worker manager stand-in: the stop sequence and the resume queue
    """

    def __init__(self):
        self.restarting = False
        self.park_state = 'restarting'
        self.begin_calls = 0
        self.wait_timeouts = []
        self.abort_calls = 0
        self.cancel_calls = 0
        self.begin_error = None
        self.wait_result = (True, ['cfg_running'])
        self.queued = []
        self.waited = []
        self.parked = []
        self.resumed = []
        self.killed = []
        self.dropped = []
        self.marked = []
        # stop the queue after the first start (let it be interrupted by a flow)
        self.stop_after_first = False

    def set_park_state(self, state):
        self.park_state = state

    def restart_begin(self):
        self.begin_calls += 1
        if self.begin_error is not None:
            raise self.begin_error
        self.restarting = True
        return ['cfg_running']

    def restart_wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        return self.wait_result

    def restart_abort(self):
        self.abort_calls += 1

    def restart_cancel(self):
        self.cancel_calls += 1
        self.restarting = False

    def parked_configs(self):
        return list(self.parked)

    def resume_intent(self):
        return list(self.queued)

    def mark_resume(self, configs):
        self.marked.extend(configs)
        return list(configs)

    def drop_resume(self, configs):
        self.dropped.extend(configs)
        return list(configs)

    def worker_resume(self, mod, config):
        self.resumed.append((mod, config))
        if self.stop_after_first:
            # a new flow took the backend over while the queue was draining
            self.restarting = True
        return True, ''

    def worker_wait_started(self, config, timeout):
        self.waited.append(config)
        return True, 'running'

    def worker_force_kill(self, config, restart_resume=False):
        self.killed.append(config)
        return True, ''


class FakeFiles:
    """
    Resume file stand-in: records the publications and the withdrawals
    """

    def __init__(self):
        self.writes = []
        self.withdraws = 0
        self.write_error = None
        # the file the write published (see commit)
        self.file = 'resume-file'
        self.committed = False

    async def write(self, configs, owner=OWNER_RESTART, actions=None, updated_all_at=0.0):
        if self.write_error is not None:
            raise self.write_error
        if not self.file:
            # an abort took the publication away before the write
            self.file = None
            return 'token-checksum'
        self.file = 'resume-file'
        self.writes.append({
            'configs': list(configs), 'owner': owner, 'actions': actions,
            'updated_all_at': updated_all_at})
        return 'token-checksum'

    async def withdraw(self):
        self.withdraws += 1
        if self.committed:
            return None
        self.file = None
        return None

    def commit(self):
        if self.file is None:
            return False
        self.committed = True
        return True

    def rollback_commit(self):
        self.committed = False


class FakeUpdateCheck:
    """
    Check module stand-in: the apply steps and the pause / restore discipline
    """

    def __init__(self, mods=None):
        self.mods = mods if mods is not None else {}
        self.states = []
        self.restores = 0
        self.releases = 0
        self.required = []
        # the master switch of the mod updates (Deploy.Update.AutoUpdate)
        self.auto = True
        # the shared client of the update domain, handed to the dependency
        # installs (the real module creates one lazily)
        self.client_object = object()
        self.client_calls = 0

    def client(self):
        self.client_calls += 1
        return self.client_object

    def names(self, managed=True):
        return list(self.mods)

    def set_state(self, name, state, error=''):
        self.states.append((name, state, error))

    def restore(self, names=None):
        self.restores += 1

    def release_states(self):
        self.releases += 1

    def mark_restart_required(self, names, error=''):
        self.required.extend(names)


class FakeScan:
    """
    ConfigScanSource stand-in: fixed data, all refreshes recorded
    """

    data = {}
    forces = []

    def __init__(self):
        pass

    async def reinit(self, force=False):
        FakeScan.forces.append(force)


async def _no_restart():
    """The process restart, for the tests that never reach it"""
    return None


async def _no_relaunch(commit):
    """The application relaunch, for the tests that never reach it"""
    return None


class FakeShell:
    """
    Shell update stand-in: what the handover asks before it hands over
    """

    def __init__(self, staged=None, stage_error=None, spawn_error=None):
        """
        Args:
            staged (object): What stage() returns, None when there is nothing
                to install
            stage_error (Exception): Raised by stage()
            spawn_error (Exception): Raised by spawn_updater()
        """
        self.staged = staged
        self.stage_error = stage_error
        self.spawn_error = spawn_error
        self.stage_calls = 0
        self.spawns = []
        self.killed = 0

    async def pending_async(self):
        """The archive question, answered from the staged value"""
        return self.staged is not None

    async def stage_async(self):
        """The staging call of the handover, with its failure handled"""
        self.stage_calls += 1
        if self.stage_error is not None:
            return None
        return self.staged

    def stage(self):
        self.stage_calls += 1
        if self.stage_error is not None:
            raise self.stage_error
        return self.staged

    def spawn_updater(self, staged, credential, resume_file):
        if self.spawn_error is not None:
            raise self.spawn_error
        self.spawns.append((staged, credential, resume_file))
        return self

    def kill(self):
        """The updater process of a relaunch that never left this process"""
        self.killed += 1


@pytest.fixture(autouse=True)
def daily_target(monkeypatch):
    """
    The daily target of the step tests: 00:00

    The clock crossed it today at the latest, so a state whose boundary is a
    day older (see make_daily) sees a pending crossing.
    """
    monkeypatch.setattr(daily_module, 'scheduled_restart_time', lambda: (0, 0))


def make_daily(crossed=False):
    """
    The daily state of the step tests, with the crossing pending when asked

    The state fixes its boundary (the process start) at construction and the
    clock of the test process is after today's target: moving the boundary back
    one day is what a process started before the target looks like, so the
    crossing of today is detected on the next judgment.

    Args:
        crossed (bool): Move the boundary back so the crossing is pending

    Returns:
        DailyState: The state
    """
    daily = DailyState()
    if crossed:
        daily.seen -= datetime.timedelta(days=1)
    return daily


def make_manager(worker_manager=None, update_check=None, daily=None, files=None, restart_fn=None,
                 relaunch_fn=None, shell=None):
    """
    A manager of the real steps with injected stand-ins
    """
    return RestartManager(
        worker_manager=worker_manager if worker_manager is not None else FakeWorkerManager(),
        update_check=update_check if update_check is not None else FakeUpdateCheck(),
        daily=daily if daily is not None else DailyState(),
        files=files if files is not None else FakeFiles(),
        restart_fn=restart_fn if restart_fn is not None else _no_restart,
        relaunch_fn=relaunch_fn if relaunch_fn is not None else _no_relaunch,
        shell=shell if shell is not None else FakeShell(),
    )


@pytest.fixture(autouse=True)
def clean_state():
    """Drop the Restart topic, the fake scan state and the fake installs around every test"""
    RestartSource.singleton_clear()
    FakeScan.data = {}
    FakeScan.forces = []
    FakeInstallBase.results = {}
    FakeInstallBase.pip_results = {}
    FakeInstallBase.instances = []
    yield
    RestartSource.singleton_clear()


def phase():
    """
    The phase currently on the Restart topic
    """
    return RestartSource().data.get('phase', '')


class TestPushPhases:
    """The topic pushes, in and out of the guard of the flows"""

    @pytest.mark.trio
    async def test_push_and_clear(self):
        manager = make_manager()
        await manager.push_restart_phase('stopping')
        assert phase() == 'stopping'
        await manager.push_restart_phase('')
        assert RestartSource().data == {}

    @pytest.mark.trio
    async def test_queue_phase_guards_against_a_flow(self):
        manager = make_manager()
        assert await manager.push_queue_phase('resuming') is True
        assert phase() == 'resuming'
        # a stop in flight drops the queue phase
        manager.worker_manager.restarting = True
        assert await manager.push_queue_phase('done') is False
        assert phase() == 'resuming'
        # a handover in flight drops it too
        manager.worker_manager.restarting = False
        manager.frozen = True
        assert await manager.push_queue_phase('') is False
        assert phase() == 'resuming'


class TestStopAll:
    """The graceful stop of the workers"""

    @pytest.mark.trio
    async def test_stop_all_pushes_the_phase_and_returns_the_list(self):
        manager = make_manager()
        success, resume_list = await manager.stop_all(timeout=12.0)
        assert success is True
        assert resume_list == ['cfg_running']
        assert manager.worker_manager.begin_calls == 1
        assert manager.worker_manager.wait_timeouts == [12.0]
        # a flow that is not a restart parks the workers in "updating"
        assert manager.worker_manager.park_state == 'restarting'
        assert phase() == 'stopping'

    @pytest.mark.trio
    async def test_stop_all_parks_in_the_state_of_the_flow(self):
        manager = make_manager()
        await manager.stop_all(FlowUpdate(manager), timeout=1.0)
        assert manager.worker_manager.park_state == 'updating'
        await manager.stop_all(FlowRestart(manager), timeout=1.0)
        assert manager.worker_manager.park_state == 'restarting'

    @pytest.mark.trio
    async def test_stop_all_reports_a_manager_already_restarting(self):
        manager = make_manager()
        manager.worker_manager.begin_error = RuntimeError('Restart already in progress')
        success, resume_list = await manager.stop_all(timeout=1.0)
        assert (success, resume_list) == (False, [])
        assert phase() == ''

    @pytest.mark.trio
    async def test_stop_all_reports_a_cancelled_wait(self):
        manager = make_manager()
        manager.worker_manager.wait_result = (False, [])
        success, resume_list = await manager.stop_all(timeout=1.0)
        assert (success, resume_list) == (False, [])


class TestHandover:
    """The publication and the process restart"""

    @pytest.mark.trio
    async def test_handover_publishes_and_marks_the_daily_action(self):
        files = FakeFiles()
        daily = make_daily(crossed=True)
        daily.note_full_update(NOW.timestamp())
        calls = []

        async def restart_fn():
            calls.append('restart')

        manager = make_manager(daily=daily, files=files, restart_fn=restart_fn)
        await manager.handover(FlowRestart(manager), 'user request', ['cfg_a'])
        assert calls == ['restart']
        # the process is being replaced: the starts are refused from here on
        assert manager.frozen is True
        assert files.writes == [{
            'configs': ['cfg_a'], 'owner': OWNER_RESTART, 'actions': None,
            'updated_all_at': daily.updated_all_at}]
        # the crossing is served: the full update of this process ran after it
        assert daily.is_due() is False
        assert phase() == 'shutting-down'

    @pytest.mark.trio
    async def test_a_handover_without_a_list_reads_the_queued_starts_frozen(self):
        """A flow that stopped no worker (the startup convergence) hands over
        without a list: the queued starts are read inside the frozen section,
        so a start accepted while the flow ran is in the file and a start
        landing after the freeze is refused by the frozen state."""
        files = FakeFiles()
        worker_manager = FakeWorkerManager()
        manager = make_manager(worker_manager=worker_manager, files=files)
        reads = []

        def resume_intent():
            reads.append(manager.frozen)
            return ['cfg_q']

        worker_manager.resume_intent = resume_intent
        await manager.handover(FlowStartup(manager), 'startup convergence')
        # the read ran inside the frozen section and the file carries it
        assert reads == [True]
        assert files.writes[0]['configs'] == ['cfg_q']

    @pytest.mark.trio
    async def test_handover_without_a_full_update_marks_nothing(self):
        files = FakeFiles()
        daily = make_daily(crossed=True)
        manager = make_manager(daily=daily, files=files)
        await manager.handover(FlowDaily(manager), 'daily', [])
        # no full update of this process: the crossing is not covered
        assert daily.is_due() is True
        assert files.writes[0]['updated_all_at'] == 0.0

    @pytest.mark.trio
    async def test_handover_failure_withdraws_and_unfreezes(self):
        files = FakeFiles()
        daily = DailyState()

        async def restart_fn():
            raise PermissionError('Cannot restart backend running without supervisor')

        manager = make_manager(daily=daily, files=files, restart_fn=restart_fn)
        with pytest.raises(HandoverFailed):
            await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        assert files.withdraws == 1
        # the backend keeps running: the starts must be accepted again
        assert manager.frozen is False
        assert len(files.writes) == 1

    @pytest.mark.trio
    async def test_a_publication_failure_unfreezes(self):
        files = FakeFiles()
        files.write_error = OSError('the log folder is gone')
        manager = make_manager(files=files)
        with pytest.raises(OSError):
            await manager.handover(FlowRestart(manager), 'user request', [])
        # nothing was published and the process is not being replaced
        assert manager.frozen is False
        assert files.withdraws == 0


class TestHandoverRelaunch:
    """The shell update: the updater process and the relaunch of the chain"""

    @staticmethod
    def staged():
        """
        Returns:
            SimpleNamespace: A staged archive as the shell update reports it
        """
        return SimpleNamespace(src='/resources/new-app.asar', dst='/resources/app.asar',
                               sha256='a' * 64)

    @pytest.mark.trio
    async def test_the_updater_is_started_before_the_request(self):
        """The updater waits before the chain goes down, the request follows."""
        shell = FakeShell(staged=self.staged())
        files = FakeFiles()
        calls = []

        async def relaunch_fn(commit):
            calls.append('relaunch')
            assert commit() is True

        async def restart_fn():
            calls.append('restart')

        manager = make_manager(files=files, shell=shell, relaunch_fn=relaunch_fn,
                               restart_fn=restart_fn)
        await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        # the plain restart is never asked on top of the relaunch
        assert calls == ['relaunch']
        assert shell.spawns == [(self.staged(), 'token-checksum', 'resume-file')]
        # the publication is final: the stop that ends this process must not
        # take the goal signal of the updater away
        assert files.committed is True
        assert files.withdraws == 0
        assert phase() == 'shutting-down'

    @pytest.mark.trio
    async def test_an_updater_that_cannot_start_falls_back_to_no_handover(self):
        """A process that cannot be started is a failure of the handover,
        before anything was told to the host."""
        shell = FakeShell(staged=self.staged(), spawn_error=OSError(2, 'no such file'))
        files = FakeFiles()
        calls = []

        async def relaunch_fn(commit):
            calls.append('relaunch')

        manager = make_manager(files=files, shell=shell, relaunch_fn=relaunch_fn)
        with pytest.raises(HandoverFailed):
            await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        assert calls == []
        assert files.withdraws == 1
        assert manager.frozen is False

    @pytest.mark.trio
    async def test_a_request_that_never_left_stops_the_updater(self):
        """A broken pipe is the one failure the process can still undo."""
        shell = FakeShell(staged=self.staged())
        files = FakeFiles()

        async def relaunch_fn(commit):
            raise OSError('broken pipe')

        manager = make_manager(files=files, shell=shell, relaunch_fn=relaunch_fn)
        with pytest.raises(HandoverFailed):
            await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        # the updater has nothing to wait for any more: kill it, and drop the
        # commit so the withdrawal takes the goal signal away
        assert shell.killed == 1
        assert files.committed is False
        assert files.withdraws == 1
        assert manager.frozen is False

    @pytest.mark.trio
    async def test_a_withdrawn_publication_stops_before_the_updater(self):
        """The user closed the app between the publication and the updater."""
        shell = FakeShell(staged=self.staged())
        files = FakeFiles()
        files.file = None
        manager = make_manager(files=files, shell=shell)
        with pytest.raises(HandoverFailed):
            await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        assert shell.spawns == []
        assert shell.killed == 0

    @pytest.mark.trio
    async def test_a_staging_failure_restarts_the_backend_only(self):
        """The archive is an addition to the restart, never a condition for it."""
        shell = FakeShell(stage_error=OSError(28, 'no space left on device'))
        calls = []

        async def restart_fn():
            calls.append('restart')

        async def relaunch_fn(commit):
            calls.append('relaunch')

        manager = make_manager(shell=shell, restart_fn=restart_fn, relaunch_fn=relaunch_fn)
        await manager.handover(FlowUpdate(manager), 'update', ['cfg_a'])
        assert calls == ['restart']
        assert shell.spawns == []

    @pytest.mark.trio
    async def test_nothing_to_install_keeps_the_plain_restart(self):
        """An installation without a pending archive never starts an updater."""
        shell = FakeShell()
        calls = []

        async def restart_fn():
            calls.append('restart')

        manager = make_manager(shell=shell, restart_fn=restart_fn)
        await manager.handover(FlowRestart(manager), 'user request', ['cfg_a'])
        assert calls == ['restart']
        assert shell.stage_calls == 1
        assert shell.spawns == []


class TestResumeQueue:
    """The auto-resume queue of the new backend"""

    @pytest.mark.trio
    async def test_empty_queue_is_a_noop(self):
        manager = make_manager()
        await manager.resume_queue()
        assert phase() == ''
        assert manager.worker_manager.resumed == []

    @pytest.mark.trio
    async def test_a_frozen_state_stops_the_queue(self):
        manager = make_manager()
        manager.worker_manager.queued = ['cfg_a']
        manager.frozen = True
        await manager.resume_queue()
        assert manager.worker_manager.resumed == []
        assert phase() == ''

    @pytest.mark.trio
    async def test_starts_the_queued_configs(self, monkeypatch):
        monkeypatch.setattr(step_module, 'ConfigScanSource', FakeScan)
        monkeypatch.setattr('alasio.backend.topic.worker.get_mod', lambda config: f'mod_{config}')
        FakeScan.data = {'cfg_a': True, 'cfg_b': True}
        manager = make_manager()
        manager.worker_manager.queued = ['cfg_a', 'cfg_b']
        await manager.resume_queue()
        assert manager.worker_manager.resumed == [('mod_cfg_a', 'cfg_a'), ('mod_cfg_b', 'cfg_b')]
        assert manager.worker_manager.dropped == []
        # every start ends with the worker reporting itself
        assert manager.worker_manager.waited == ['cfg_a', 'cfg_b']
        # one forced refresh decides whether the configs exist
        assert FakeScan.forces == [True]
        # the terminal phases are pushed (the topic is cleared at the end)
        assert RestartSource().data == {}

    @pytest.mark.trio
    async def test_missing_configs_are_dropped(self, monkeypatch):
        monkeypatch.setattr(step_module, 'ConfigScanSource', FakeScan)
        monkeypatch.setattr('alasio.backend.topic.worker.get_mod', lambda config: f'mod_{config}')
        FakeScan.data = {'cfg_a': True}
        manager = make_manager()
        manager.worker_manager.queued = ['cfg_a', 'cfg_gone']
        await manager.resume_queue()
        assert manager.worker_manager.resumed == [('mod_cfg_a', 'cfg_a')]
        assert manager.worker_manager.dropped == ['cfg_gone']

    @pytest.mark.trio
    async def test_a_new_flow_interrupts_the_queue(self, monkeypatch):
        monkeypatch.setattr(step_module, 'ConfigScanSource', FakeScan)
        monkeypatch.setattr('alasio.backend.topic.worker.get_mod', lambda config: f'mod_{config}')
        FakeScan.data = {'cfg_a': True, 'cfg_b': True}
        manager = make_manager()
        manager.worker_manager.queued = ['cfg_a', 'cfg_b']
        manager.worker_manager.stop_after_first = True
        await manager.resume_queue()
        # the first config started, the second belongs to the new flow
        assert manager.worker_manager.resumed == [('mod_cfg_a', 'cfg_a')]
        assert phase() == 'resuming'

    @pytest.mark.trio
    async def test_scan_failure_falls_back_to_the_current_data(self, monkeypatch):
        monkeypatch.setattr('alasio.backend.topic.worker.get_mod', lambda config: f'mod_{config}')

        class FailingScan(FakeScan):
            async def reinit(self, force=False):
                raise OSError('scan is broken')

        FakeScan.data = {'cfg_a': True}
        monkeypatch.setattr(step_module, 'ConfigScanSource', FailingScan)
        manager = make_manager()
        manager.worker_manager.queued = ['cfg_a']
        await manager.resume_queue()
        assert manager.worker_manager.resumed == [('mod_cfg_a', 'cfg_a')]


class FakeDeployJob:
    """DeployJob stand-in: reports the phases and the given outcome"""

    def __init__(self, changed=False, completed=True, error=None):
        self.changed = changed
        self.completed = completed
        self.error = error

    async def update(self, on_phase=None):
        for phase in ('checking', 'downloading', 'updating'):
            await on_phase(phase)
        if self.error is not None:
            raise self.error
        return self.completed


class FakePerMod:
    """ModUpdateCheck stand-in of the apply and dependency steps"""

    def __init__(self, name, job, states, pack_deps=()):
        """
        Args:
            name (str): Mod name
            job (FakeDeployJob | None): The job of the tree, None for a mod
                without a usable update source
            states (list): The recorded states of the mod
            pack_deps (Iterable[str]): The names the entry declares for pack
                updates (entry.pack_deps)
        """
        self.name = name
        self._job = job
        self._states = states
        # the update source: None makes the mod unmanaged (the step skips it)
        self.mirrors = object() if job is not None else None
        # the mounted mod: the dependency step reads the declared names of
        # its entry and the requirements file it names
        self.mod = SimpleNamespace(
            name=name,
            root=f'/mod-{name}',
            entry=SimpleNamespace(
                pack_deps=list(pack_deps),
                requirements_file='requirements.txt',
            ),
        )

    async def job(self):
        return self._job

    def set_state(self, state, error='', **kwargs):
        self._states.append((self.name, state, error))


class FakeInstallBase:
    """
    InstallBase stand-in of the dependency step: the declared pins of a mod are
    not installed, the install is recorded and answered with the result set for
    the mod (see set_result).
    """

    # {mod name: result of install_pack}, an Exception to raise
    results = {}
    # {mod name: result of install_pip}, an Exception to raise
    pip_results = {}
    # every install the step built, in call order
    instances = []

    @classmethod
    def set_result(cls, name, result):
        """
        Prepare what the install of a mod returns (or raises)

        Args:
            name (str): Mod name
            result (dict | Exception): The result of install_pack, an
                Exception to raise
        """
        cls.results[name] = result

    def __init__(self, mod, site_packages, client=None):
        self.mod = mod
        self.site_packages = site_packages
        self.client = client
        self.cleaned = False
        self.pip_installed = False
        FakeInstallBase.instances.append(self)

    async def install_pack(self):
        result = FakeInstallBase.results.get(self.mod.name, {})
        if isinstance(result, Exception):
            raise result
        return dict(result)

    async def install_pip(self):
        result = FakeInstallBase.pip_results.get(self.mod.name, {})
        self.pip_installed = True
        if isinstance(result, Exception):
            raise result
        return dict(result)

    async def cleanup_dist_info(self):
        self.cleaned = True
        return []


class TestUpdateMods:
    """The mod step: repo first, then dependencies, failure isolation"""

    @pytest.fixture(autouse=True)
    def fake_install(self, monkeypatch):
        """
        Replace the real dependency install of the step.

        The dependency step runs for every mod whose tree was validated, the
        mods that declare no pack updated pin included (their pins install
        from pip), so a test of the mod step needs the stand-in even when it
        asserts nothing about the dependencies.
        """
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)

    @staticmethod
    def _make(jobs, daily=None):
        """
        A manager whose check module carries the given jobs

        Args:
            jobs (dict[str, FakeDeployJob | None]): The job of every mod, None
                for a mod without a usable update source
            daily (DailyState): The daily bookkeeping, defaults to a fresh one
                (no crossing of today)

        Returns:
            tuple: (the manager, the recorded states)
        """
        update_check = FakeUpdateCheck()
        for name, job in jobs.items():
            update_check.mods[name] = FakePerMod(name, job, update_check.states)
        return make_manager(update_check=update_check, daily=daily), update_check.states

    @pytest.mark.trio
    async def test_success_drives_the_phases_and_reports_the_change(self):
        manager, states = self._make({'m': FakeDeployJob(changed=True)})
        flow = FlowUpdate(manager)
        result = await manager.update_mods(['m'], flow=flow)
        assert result.changed == ['m']
        assert result.failed == []
        assert states == [('m', 'checking', ''), ('m', 'downloading', ''), ('m', 'updating', ''),
                          ('m', 'uptodate', '')]

    @pytest.mark.trio
    async def test_the_first_write_closes_the_cancel_window(self):
        manager, _ = self._make({'m': FakeDeployJob(changed=True)})
        flow = FlowUpdate(manager)
        with flow.cancel_window('the mods are being written'):
            assert flow.cancellable is True
            await manager.update_mods(['m'], flow=flow)
            # the job reported its 'updating' phase: the real files are about
            # to be replaced and the flow cannot be cancelled any more
            assert flow.cancellable is False
        # leaving the window does not make it cancellable again
        assert flow.cancellable is False
        with pytest.raises(FlowRefused) as e:
            await flow.cancel()
        assert 'the mods are being written' in str(e.value)

    @pytest.mark.trio
    async def test_a_job_without_change_still_reports_uptodate(self):
        manager, states = self._make({'m': FakeDeployJob(changed=False)})
        result = await manager.update_mods(['m'])
        assert result.changed == []
        assert result.failed == []
        assert states[-1] == ('m', 'uptodate', '')

    @pytest.mark.trio
    async def test_a_failed_mod_is_isolated(self):
        manager, states = self._make({
            'a': FakeDeployJob(error=OSError('mirror is down')),
            'b': FakeDeployJob(changed=True),
        })
        result = await manager.update_mods(['a', 'b'])
        assert result.changed == ['b']
        assert result.failed == ['a']
        assert ('a', 'error', 'mirror is down') in states

    @pytest.mark.trio
    async def test_an_incomplete_job_is_an_error(self):
        manager, states = self._make({'m': FakeDeployJob(completed=False)})
        result = await manager.update_mods(['m'])
        assert result.changed == []
        assert result.failed == ['m']
        assert states[-1] == ('m', 'error', 'Some files failed to update, retry the update')

    @pytest.mark.trio
    async def test_an_unknown_or_unmanaged_mod_is_skipped(self):
        manager, states = self._make({'m': None})
        result = await manager.update_mods(['m', 'nope'])
        assert result.changed == []
        assert result.failed == []
        assert states == []

    @pytest.mark.trio
    async def test_a_failed_repo_skips_its_dependencies(self, monkeypatch):
        """The dependency step runs only after a successful tree update: the
        packdep of a failed tree is never used."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('a', {'demo': True})
        FakeInstallBase.set_result('b', {'other': True})
        update_check = FakeUpdateCheck()
        update_check.mods['a'] = FakePerMod(
            'a', FakeDeployJob(error=OSError('mirror is down')), update_check.states,
            pack_deps=['demo'])
        update_check.mods['b'] = FakePerMod(
            'b', FakeDeployJob(changed=True), update_check.states, pack_deps=['other'])
        manager = make_manager(update_check=update_check)
        result = await manager.update_mods(['a', 'b'])
        assert result.changed == ['b']
        assert result.failed == ['a']
        assert [install.mod.name for install in FakeInstallBase.instances] == ['b']

    @pytest.mark.trio
    async def test_a_failed_dependency_marks_the_mod_error(self, monkeypatch):
        """A failed dependency step makes the whole mod update incomplete,
        even when the tree itself changed."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': False})
        update_check = FakeUpdateCheck()
        update_check.mods['m'] = FakePerMod(
            'm', FakeDeployJob(changed=True), update_check.states, pack_deps=['demo'])
        manager = make_manager(update_check=update_check)
        result = await manager.update_mods(['m'])
        assert result.changed == ['m']
        assert result.failed == ['m']
        assert ('m', 'error', 'Some dependencies failed to update, retry the update') \
            in update_check.states

    @pytest.mark.trio
    async def test_full_update_notes_the_completion(self):
        manager, _ = self._make({'m': FakeDeployJob(changed=True)})
        assert await manager.full_update() == ['m']
        assert manager.daily.updated_all_at > 0

    @pytest.mark.trio
    async def test_full_update_notes_the_completion_even_when_a_dependency_fails(
            self, monkeypatch):
        """
        The completion time is a throttle for the next startup, not a claim
        that every mod succeeded: a retry right away would most likely fail
        again
        """
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': False})
        update_check = FakeUpdateCheck()
        update_check.mods['m'] = FakePerMod(
            'm', FakeDeployJob(changed=False), update_check.states, pack_deps=['demo'])
        manager = make_manager(update_check=update_check)
        assert await manager.full_update() == []
        assert manager.daily.updated_all_at > 0

    @pytest.mark.trio
    async def test_a_full_update_with_the_mod_updates_off_is_empty(self):
        """
        With the mod updates off (Deploy.Update.AutoUpdate = false) every mod
        is 'disabled': the full update checks nothing and applies nothing (the
        daily round and a daily upgrade go through here). No completion is
        recorded either: a full update that never ran must not claim the daily
        action of a crossed target
        """
        manager, states = self._make({'m': FakeDeployJob(changed=True)})
        manager.update_check.auto = False
        assert await manager.full_update() == []
        assert states == []
        assert manager.daily.updated_all_at == 0.0

    @pytest.mark.trio
    async def test_a_full_update_without_a_supervisor_is_empty(self, monkeypatch):
        """
        The backend cannot replace itself without a supervisor: applying an
        update would leave the new files on disk and the old packages imported
        in this process, and no parent process can spawn the one that applies
        them -- the full update checks nothing, applies nothing and records no
        completion
        """
        manager, states = self._make({'m': FakeDeployJob(changed=True)})
        monkeypatch.setattr(step_module, 'has_supervisor', lambda: False)
        assert await manager.full_update() == []
        assert states == []
        assert manager.daily.updated_all_at == 0.0

    @pytest.mark.trio
    async def test_the_daily_upgrade_runs_the_full_update_once(self):
        manager, _ = self._make({'m': FakeDeployJob(changed=True)}, daily=make_daily(crossed=True))
        flow = FlowRestart(manager)
        assert await manager.maybe_upgrade_to_daily(flow) is True
        assert flow.upgraded is True
        first = manager.daily.updated_all_at
        assert first > 0
        # a second crossing does not upgrade again (and does not repeat the
        # full update of this process)
        assert await manager.maybe_upgrade_to_daily(flow) is False
        assert manager.daily.updated_all_at == first

    @pytest.mark.trio
    async def test_the_upgrade_is_skipped_when_the_crossing_is_served(self):
        manager, _ = self._make({'m': FakeDeployJob(changed=True)}, daily=make_daily(crossed=True))
        assert manager.daily.mark_done() is True
        flow = FlowRestart(manager)
        assert await manager.maybe_upgrade_to_daily(flow) is False
        assert flow.upgraded is False

    @pytest.mark.trio
    async def test_the_upgrade_is_skipped_without_a_crossing(self):
        """A flow that did not live through the crossing does not upgrade"""
        manager, _ = self._make({'m': FakeDeployJob(changed=True)})
        flow = FlowRestart(manager)
        assert await manager.maybe_upgrade_to_daily(flow) is False
        assert flow.upgraded is False


class TestUpdateModDep:
    """The dependency step of one mod: installed or verified"""

    @staticmethod
    def _make(mods):
        """
        A manager whose check module carries the given mods

        Args:
            mods (dict[str, FakePerMod]): The stand-in of every mod

        Returns:
            RestartManager: The manager
        """
        update_check = FakeUpdateCheck()
        update_check.mods.update(mods)
        return make_manager(update_check=update_check)

    @pytest.mark.trio
    async def test_installs_the_declared_pins(self, monkeypatch):
        """Every mod that declares pack updated dependencies gets one install:
        a dependency the folder already satisfies is validated by the channel
        of the mod too."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': True})
        mod = FakePerMod('m', FakeDeployJob(), [], pack_deps=['demo'])
        manager = self._make({'m': mod})
        assert await manager.update_mod_dep('m') is True
        install = FakeInstallBase.instances[-1]
        assert install.mod is mod.mod
        assert install.client is manager.update_check.client_object
        assert install.cleaned is True
        # the folder is the site-packages of the interpreter the backend runs in
        assert install.site_packages == local_site_packages()

    @pytest.mark.trio
    async def test_a_mod_without_declared_deps_still_installs_its_pins(self, monkeypatch):
        """A mod that declares no pack updated dependency still has the pins of
        its requirements file installed: install_pack() is empty and
        install_pip() owns the whole file."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        # the mod carries a requirements file, so its pins are installed
        monkeypatch.setattr(step_module, '_has_requirements_file', lambda mod: True)
        FakeInstallBase.pip_results['m'] = {'plain': True}
        manager = self._make({'m': FakePerMod('m', FakeDeployJob(), [])})
        assert await manager.update_mod_dep('m') is True
        install = FakeInstallBase.instances[-1]
        assert install.pip_installed is True
        assert install.cleaned is True

    @pytest.mark.trio
    async def test_a_mod_without_dependencies_is_skipped_silently(self, monkeypatch):
        """A mod that declares no pack updated dependency and carries no
        requirements file pins nothing: the step neither installs nor logs."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        manager = self._make({'m': FakePerMod('m', FakeDeployJob(), [])})
        with logger.mock_capture_writer() as capture:
            assert await manager.update_mod_dep('m') is True
        assert FakeInstallBase.instances == []
        assert not capture.fd.any_contains('Updating the dependencies of "m"')

    @pytest.mark.trio
    async def test_the_pip_pins_are_reconciled_after_the_pack_ones(self, monkeypatch):
        """The two channels are one reconciliation: the pip pins are installed
        after the pack pins, and the metadata cleanup runs once at the end."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': True})
        FakeInstallBase.pip_results['m'] = {'plain': True}
        manager = self._make({
            'm': FakePerMod('m', FakeDeployJob(), [], pack_deps=['demo'])})
        assert await manager.update_mod_dep('m') is True
        install = FakeInstallBase.instances[-1]
        assert install.pip_installed is True
        assert install.cleaned is True

    @pytest.mark.trio
    async def test_a_failed_pip_install_fails_the_mod(self, monkeypatch):
        """A pip pin that could not be installed is a failure of the mod, like
        a pack pin."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': True})
        FakeInstallBase.pip_results['m'] = {'plain': False}
        manager = self._make({
            'm': FakePerMod('m', FakeDeployJob(), [], pack_deps=['demo'])})
        with logger.mock_capture_writer() as capture:
            assert await manager.update_mod_dep('m') is False
        assert capture.fd.any_contains("The dependencies of \"m\" are not all in place: ['plain']")

    @pytest.mark.trio
    async def test_an_unmanaged_or_unknown_mod_is_skipped(self, monkeypatch):
        """A mod without a usable update source has no channel to install from,
        an unknown name has no mod at all."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        manager = self._make({'m': FakePerMod('m', None, [], pack_deps=['demo'])})
        assert await manager.update_mod_dep('m') is True
        assert await manager.update_mod_dep('nope') is True
        assert FakeInstallBase.instances == []

    @pytest.mark.trio
    async def test_a_failed_install_is_reported(self, monkeypatch):
        """A mod whose install raises is logged and returns None."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('a', OSError('mirror is down'))
        manager = self._make({
            'a': FakePerMod('a', FakeDeployJob(), [], pack_deps=['demo']),
        })
        with logger.mock_capture_writer() as capture:
            assert await manager.update_mod_dep('a') is False
        assert capture.fd.any_contains('Failed to update the dependencies of "a"')
        assert capture.fd.any_contains('mirror is down')

    @pytest.mark.trio
    async def test_a_failed_distribution_is_reported(self, monkeypatch):
        """A distribution the install reports False for is the failure of the
        mod, the successful ones are kept."""
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'a': True, 'b': False})
        manager = self._make({'m': FakePerMod('m', FakeDeployJob(), [], pack_deps=['a', 'b'])})
        with logger.mock_capture_writer() as capture:
            assert await manager.update_mod_dep('m') is False
        assert capture.fd.any_contains('The dependencies of "m" are not all in place: [\'b\']')

    @pytest.mark.trio
    async def test_the_full_update_reconciles_every_managed_mod(self, monkeypatch):
        """
        The full update reconciles the dependencies of every managed mod, the
        mods whose tree is up to date included: a dependency without an update
        is verified all the same (the startup check)
        """
        monkeypatch.setattr(step_module, 'InstallBase', FakeInstallBase)
        FakeInstallBase.set_result('m', {'demo': True})
        manager = self._make({'m': FakePerMod('m', FakeDeployJob(), [], pack_deps=['demo'])})
        assert await manager.full_update() == []
        assert FakeInstallBase.instances
        assert manager.daily.updated_all_at > 0


class TestWrapUp:
    """The release path of a flow that did not hand over"""

    @pytest.mark.trio
    async def test_wrap_up_restores_the_checks_and_queues_the_workers(self):
        manager = make_manager()
        await manager.wrap_up(FlowUpdate(manager), ['cfg_a'])
        # the checks come back and the stopped workers are queued for resume
        assert manager.update_check.restores == 1
        assert manager.worker_manager.cancel_calls == 1
        assert manager.worker_manager.marked == ['cfg_a']

    @pytest.mark.trio
    async def test_wrap_up_releases_the_states_of_the_flow_in_flight(self):
        manager = make_manager()
        await manager.wrap_up(FlowUpdate(manager), ['cfg_a'])
        # the pending states of the update steps are released before the check
        # sequences restart (the update of the last check is still pending)
        assert manager.update_check.releases == 1
        assert manager.update_check.restores == 1

    @pytest.mark.trio
    async def test_wrap_up_collects_the_parked_and_queued_configs(self):
        worker_manager = FakeWorkerManager()
        worker_manager.parked = ['cfg_parked']
        worker_manager.queued = ['cfg_queued']
        manager = make_manager(worker_manager=worker_manager)
        await manager.wrap_up(FlowRestart(manager), ['cfg_stopped'])
        assert worker_manager.marked == ['cfg_parked', 'cfg_queued', 'cfg_stopped']


class TestForceRestart:
    """The emergency exit"""

    @pytest.mark.trio
    async def test_force_restart_interrupts_freezes_and_restarts(self):
        worker_manager = FakeWorkerManager()
        files = FakeFiles()
        calls = []

        async def restart_fn():
            calls.append('restart')

        manager = make_manager(worker_manager=worker_manager, files=files, restart_fn=restart_fn)
        reminder = FlowRestart(manager)
        manager.current = reminder
        await manager.force_restart()
        assert reminder.cancelled is True
        assert worker_manager.cancel_calls == 1
        assert manager.frozen is True
        assert files.withdraws == 1
        assert calls == ['restart']
        assert phase() == 'shutting-down'

    @pytest.mark.trio
    async def test_force_restart_without_a_supervisor_raises(self):
        files = FakeFiles()

        async def restart_fn():
            raise PermissionError('Cannot restart backend running without supervisor')

        manager = make_manager(files=files, restart_fn=restart_fn)
        with pytest.raises(PermissionError):
            await manager.force_restart()
        # the publication was withdrawn before the attempt
        assert files.withdraws == 1

    @pytest.mark.trio
    async def test_abort_releases_the_flow_and_clears_the_phase(self):
        files = FakeFiles()
        manager = make_manager(files=files)
        manager.current = FlowUpdate(manager)
        await manager.abort()
        assert manager.current.cancelled is True
        assert manager.worker_manager.cancel_calls == 1
        assert manager.frozen is True
        assert files.withdraws == 1
        # no phase survives the abort (the flow view is re-pushed as the flow
        # task ends)
        assert 'phase' not in RestartSource().data
