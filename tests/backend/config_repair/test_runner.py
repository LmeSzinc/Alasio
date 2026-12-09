"""
Tests of the repair runtime, see alasio/backend/config_repair/runner.py.

A job is a config name: the mod is what the config records about itself, so every
reason a config cannot be repaired (no file, no mod, a mod that is not loaded, an
index that cannot be read) is a result of that job instead of an exception that
would end the run. `main()` is the whole child: lower the process, walk the jobs,
send each result through the pipe.
"""
import os
import sys
from types import SimpleNamespace

import pytest
from msgspec import Struct
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode

from alasio.backend.config_repair import runner as runner_module
from alasio.config.repair.model import ConfigRepairResult
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config.repair.stubs import (
    CONFIG_NAME, EMPTY_ROW, GARBAGE, RepairTestBase, StubGroupRef, StubMod, StubTaskRef
)

pytestmark = [
    pytest.mark.parallel,
]

MOD_NAME = 'stub'


class Group(Struct, omit_defaults=True, dict=True):
    """The model of the group the jobs below repair"""
    Enable: bool = False


class BrokenMod(StubMod):
    """A mod whose index cannot be read"""

    def task_index_data(self):
        raise RuntimeError('the index cannot be read')


def stub_mod(index=None, models=None):
    """
    A mod that declares one group of Main, and answers the model of it

    Args:
        index (dict): Task index, one group of Main by default
        models (dict): Models by (file, cls)

    Returns:
        StubMod: The stand-in mod
    """
    if index is None:
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
    if models is None:
        models = {('model.py', 'Group'): Group}
    return StubMod(index, models=models)


class RunnerTestBase(RepairTestBase):
    """A job whose config, mod and key table are the ones of the test"""

    @pytest.fixture(autouse=True)
    def _stand_ins(self, monkeypatch):
        """
        Answer every lookup the job does with the values of the test.

        Args:
            monkeypatch: The pytest monkeypatch fixture
        """
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(runner_module, 'config_exists', lambda name: True)
        monkeypatch.setattr(
            runner_module, 'AlasioKeyTable',
            lambda name: SimpleNamespace(mod_get=lambda: MOD_NAME))
        self.use_mod(stub_mod())

    def use_mod(self, mod):
        """
        Make the loader answer this mod, and no other.

        Args:
            mod (StubMod): The mod of the job
        """
        self.monkeypatch.setattr(
            runner_module, 'MOD_LOADER', SimpleNamespace(dict_mod={MOD_NAME: mod}))


class TestRepairConfig(RunnerTestBase):
    """One config, from the name to the result"""

    def test_a_config_that_needs_nothing(self):
        """A row a reader accepts is checked, not written"""
        stored = msgpack_encode(Group(Enable=True))
        self.put('Main', 'Group', stored)

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.config, result.mod) == (CONFIG_NAME, MOD_NAME)
        assert result.error == ''
        assert (result.scanned, result.checked) == (1, 1)
        assert (result.repaired, result.events) == (0, ())
        assert self.get('Main', 'Group') == stored

    def test_a_config_whose_file_is_gone(self):
        """Opening the table would create the file, so the job stops before it"""
        self.monkeypatch.setattr(runner_module, 'config_exists', lambda name: False)

        result = runner_module.repair_config('gone')

        assert (result.error, result.events) == ('no such config file', ())

    def test_a_config_without_a_mod(self):
        """A config file that records no mod cannot be validated"""
        self.monkeypatch.setattr(
            runner_module, 'AlasioKeyTable', lambda name: SimpleNamespace(mod_get=lambda: ''))

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.error, result.mod) == ('config has no mod recorded', '')

    def test_a_mod_that_is_not_loaded(self):
        """The config names a mod this install does not have"""
        # The loader answers no mod at all
        self.monkeypatch.setattr(runner_module, 'MOD_LOADER', SimpleNamespace(dict_mod={}))

        result = runner_module.repair_config(CONFIG_NAME)

        assert result.error == 'no such mod: "stub"'

    def test_a_key_table_that_cannot_be_read(self):
        """A broken config file fails its own job, and only its own"""
        def raising(name):
            raise RuntimeError('file is not a database')

        self.monkeypatch.setattr(runner_module, 'AlasioKeyTable', raising)

        result = runner_module.repair_config(CONFIG_NAME)

        assert result.error == 'RuntimeError: file is not a database'

    def test_the_row_is_repaired_and_written_back(self):
        """The job is the pass of the repair, not a second implementation"""
        self.put('Main', 'Group', GARBAGE)

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.scanned, result.repaired) == (1, 1)
        assert self.get('Main', 'Group') == EMPTY_ROW
        assert [event.group for event in result.events] == ['Group']

    def test_a_leftover_row_is_removed(self):
        """A job of the backend cleans up, unlike the one of a worker"""
        self.put('Main', 'Group', msgpack_encode(Group()))
        self.put('Main', 'Gone', msgpack_encode(Group()))

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.scanned, result.removed) == (2, 1)
        assert self.get('Main', 'Gone') is None

    def test_an_index_that_cannot_be_read_fails_the_config(self):
        """A mod that cannot say which rows it declares validates nothing"""
        self.use_mod(BrokenMod({}))

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.mod, result.error) == (MOD_NAME, 'RuntimeError: the index cannot be read')
        assert (result.scanned, result.events) == (0, ())

    def test_a_mod_without_a_task_declares_no_row(self):
        """An empty index is a mod without tasks, and it repairs nothing at all"""
        self.use_mod(StubMod({'_global_bind': StubTaskRef({})}))
        stored = msgpack_encode(Group(Enable=True))
        self.put('Main', 'Group', stored)

        result = runner_module.repair_config(CONFIG_NAME)

        assert (result.mod, result.error) == (MOD_NAME, '')
        # With no ref every row would look like a leftover, so nothing is deleted
        assert (result.scanned, result.checked, result.failed, result.removed) == (1, 0, 0, 0)
        assert result.events == ()
        assert self.get('Main', 'Group') == stored

    def test_a_key_declared_with_two_models_is_carried(self):
        """A row that cannot be repaired is visible to the backend too"""
        index = {
            'Main': StubTaskRef({'Group': StubGroupRef('Main', cls='Group')}),
            'Alas': StubTaskRef({'Group': StubGroupRef('Main', cls='OtherGroup')}),
        }
        self.use_mod(StubMod(index))
        stored = msgpack_encode(Group(Enable=True))
        self.put('Main', 'Group', stored)

        result = runner_module.repair_config(CONFIG_NAME)

        assert result.log_messages == (
            ('WARNING', 'DataInconsistent: "Group" of task "Main" is declared with '
                        'different models "model.py:Group" and "model.py:OtherGroup"'),)
        assert (result.checked, result.failed, result.removed) == (0, 1, 0)
        assert result.events[0].error_text() == (
            'DataInconsistent: the row is declared with different models')
        assert self.get('Main', 'Group') == stored

    def test_lines_logged_before_a_job_fails_still_travel(self):
        """The capture covers the whole job, not only the pass"""
        def gone(name):
            runner_module.logger.warning('the config file is gone')
            return False

        self.monkeypatch.setattr(runner_module, 'config_exists', gone)

        result = runner_module.repair_config('gone')

        assert result.error == 'no such config file'
        assert result.log_messages == (('WARNING', 'the config file is gone'),)

    def test_an_error_keeps_its_traceback(self):
        """An error logged with its exception carries the traceback across"""
        def gone(name):
            try:
                raise RuntimeError('boom')
            except RuntimeError:
                runner_module.logger.exception('the config cannot be read')
            return False

        self.monkeypatch.setattr(runner_module, 'config_exists', gone)

        result = runner_module.repair_config('gone')

        level, message = result.log_messages[0]
        assert level == 'ERROR'
        assert message.startswith('the config cannot be read\n')
        assert 'Traceback (most recent call last)' in message
        assert message.endswith('RuntimeError: boom')


class TestConfigExists:
    """A config is the file on disk, not the row of the scan"""

    @pytest.fixture
    def root(self, fs, monkeypatch):
        """
        A project root with an empty config folder, as the tables resolve it.

        Returns:
            PathStr: The root every config path is built on
        """
        root = PathStr.new(fs.root_dir.path)
        monkeypatch.setattr(env, 'PROJECT_ROOT', root)
        return root

    def test_a_config_that_is_there(self, root, fs):
        fs.create_file(str(root.joinpath('config/demo.db')))
        assert runner_module.config_exists('demo') is True

    def test_a_config_that_was_deleted(self, root):
        """Opening the table would create it, so the job must not open it"""
        assert runner_module.config_exists('demo') is False


def test_the_result_crosses_the_pipe_as_msgpack():
    """The child sends the result of the repair domain, not a copy of it"""
    result = ConfigRepairResult(
        config=CONFIG_NAME, mod=MOD_NAME, seconds=0.5, scanned=1, checked=1, repaired=1)
    decoded = msgpack_decode(msgpack_encode(result), type=ConfigRepairResult)
    assert decoded == result
    assert decoded.repaired == 1


class FakeConn:
    """
    The parent end of the pipe.

    Attributes:
        sent (list[bytes]): The results sent
        closed (bool): Whether it was closed
    """

    def __init__(self):
        self.sent = []
        self.closed = False

    def send_bytes(self, data):
        """
        Args:
            data (bytes): The result being sent
        """
        self.sent.append(data)

    def close(self):
        """Close the connection."""
        self.closed = True


class FakeConnLost(FakeConn):
    """A pipe whose parent is gone: every send raises"""

    def send_bytes(self, data):
        """
        Args:
            data (bytes): Ignored

        Raises:
            EOFError: Always, the parent is gone
        """
        raise EOFError()


class FakeConnBroken(FakeConn):
    """A pipe whose write end is closed: every send raises OSError"""

    def send_bytes(self, data):
        """
        Args:
            data (bytes): Ignored

        Raises:
            OSError: Always, the pipe is broken
        """
        raise OSError('broken pipe')


def make_result(config_name, error=''):
    """A result of one job, as a run answers one"""
    if error:
        return ConfigRepairResult.failed_job(config_name, error)
    return ConfigRepairResult(config=config_name)


def decoded(conn):
    """The results the pipe carried, in order"""
    return [msgpack_decode(data, type=ConfigRepairResult) for data in conn.sent]


class TestMain:
    """The runtime of the child: one result per job, through the pipe"""

    @pytest.fixture(autouse=True)
    def _no_priority_change(self, monkeypatch):
        """
        Keep the test process off the idle priority class.

        main() lowers the process it runs in, and in a test that process is the
        one running the whole suite. TestSetLowestPriority covers the call itself.
        """
        monkeypatch.setattr(runner_module, 'set_lowest_priority', lambda: None)

    @pytest.fixture
    def jobs(self, monkeypatch):
        """
        Stand in for the repair of one config.

        Returns:
            callable: Takes the results main() has to answer, in order
        """
        def answer(results):
            by_name = {result.config: result for result in results}

            def repair_config(config_name):
                assert config_name in by_name, f'unexpected job: {config_name}'
                return by_name[config_name]

            monkeypatch.setattr(runner_module, 'repair_config', repair_config)

        return answer

    def test_sends_one_result_per_job(self, jobs):
        """The results are msgpack lines on the pipe, not prints"""
        jobs([make_result('a'), make_result('b', error='x')])
        conn = FakeConn()
        runner_module.main(('a', 'b'), conn)

        assert conn.closed is True
        assert [(result.config, result.error) for result in decoded(conn)] == [
            ('a', ''), ('b', 'x')]

    def test_no_job(self, jobs):
        """A run without a config still opens and closes its pipe"""
        jobs([])
        conn = FakeConn()
        runner_module.main((), conn)
        assert (conn.sent, conn.closed) == ([], True)

    def test_a_lost_parent_is_not_an_error(self, jobs):
        """A backend that died during the run leaves nobody to report to"""
        jobs([make_result('a'), make_result('b')])
        conn = FakeConnLost()
        # The run stops at the first failed send instead of raising
        runner_module.main(('a', 'b'), conn)
        assert conn.closed is True

    def test_a_broken_pipe_is_not_an_error(self, jobs):
        """A closed pipe is the same lost parent as EOF, and ends the run"""
        jobs([make_result('a'), make_result('b')])
        conn = FakeConnBroken()
        # The run stops at the first send that cannot land instead of raising
        runner_module.main(('a', 'b'), conn)
        assert (conn.sent, conn.closed) == ([], True)

    def test_a_failing_job_does_not_end_the_run(self, jobs):
        """Every config is offered to the repair, in order"""
        jobs([make_result('bad', error='RuntimeError: boom'), make_result('good')])
        conn = FakeConn()
        runner_module.main(('bad', 'good'), conn)

        assert [(result.config, result.error) for result in decoded(conn)] == [
            ('bad', 'RuntimeError: boom'), ('good', '')]

    def test_the_process_is_lowered_before_the_first_job(self, monkeypatch):
        """The repair asks for the lowest priority before it touches a config"""
        seen = []
        monkeypatch.setattr(runner_module, 'set_lowest_priority', lambda: seen.append('lowered'))

        def repair_config(config_name):
            seen.append('run')
            return make_result(config_name)

        monkeypatch.setattr(runner_module, 'repair_config', repair_config)
        runner_module.main(('a',), FakeConn())
        assert seen == ['lowered', 'run']

    def test_the_priority_is_restored_before_the_pipe_closes(self, monkeypatch):
        """
        The exit of the child runs at the priority it had

        The parent reads the end of the pipe as the end of the run and stops a
        child that is still there after a short grace, while a process of the
        idle priority class is not scheduled at all on a busy machine.
        """
        order = []

        class RecordingConn(FakeConn):
            """A pipe that records when it was closed"""

            def close(self):
                """Close the pipe, after the restore that preceded it"""
                order.append('close')
                super().close()

        monkeypatch.setattr(runner_module, 'set_lowest_priority', lambda: 5)
        monkeypatch.setattr(
            runner_module, 'restore_priority', lambda saved: order.append(('restore', saved)))
        monkeypatch.setattr(runner_module, 'repair_config', make_result)

        runner_module.main(('a',), RecordingConn())

        assert order == [('restore', 5), 'close']

    def test_a_job_that_raises_becomes_a_result(self, monkeypatch):
        """A broken config does not take the ones after it down"""
        def repair_config(config_name):
            if config_name == 'bad':
                raise RuntimeError('boom')
            return make_result(config_name)

        monkeypatch.setattr(runner_module, 'repair_config', repair_config)
        conn = FakeConn()
        runner_module.main(('bad', 'good'), conn)

        assert [(result.config, result.error) for result in decoded(conn)] == [
            ('bad', 'RuntimeError: boom'), ('good', '')]


class TestSetLowestPriority:
    """
    The process is lowered where that can be taken back, and nowhere else.

    What matters here is that the request is made where it is reversible and that
    its absence is not an error; whether the platform honours it is the job of
    the platform tests and of the CI matrix, not of a line of the backend log.
    """

    @pytest.fixture(autouse=True)
    def platform(self, monkeypatch):
        """
        Run the cases below as windows, the only platform that is lowered.

        A posix system cannot raise its own nice value back, so the repair keeps
        the priority it inherited there and none of the calls below is made;
        TestThePlatform is the other half of the contract.

        Returns:
            callable: Takes the value psutil.WINDOWS should answer
        """
        import psutil

        def install(is_windows):
            monkeypatch.setattr(psutil, 'WINDOWS', is_windows)

        install(True)
        return install

    def test_it_lowers_the_process(self, monkeypatch):
        calls = []
        from alasio.ext.proc import nice

        monkeypatch.setattr(
            nice, 'set_lowest_process_priority', lambda: calls.append(True) or (True, None))
        runner_module.set_lowest_priority()
        assert calls == [True]

    def test_it_answers_the_priority_to_restore(self, monkeypatch):
        """The value the process had comes back, and the restore writes it"""
        calls = []
        from alasio.ext.proc import nice

        monkeypatch.setattr(nice, 'nice_get', lambda pid: 32)
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        monkeypatch.setattr(nice, 'set_lowest_process_priority', lambda: (True, None))

        saved = runner_module.set_lowest_priority()
        runner_module.restore_priority(saved)

        assert saved == 32
        assert calls == [(os.getpid(), 32)]

    def test_a_refused_lowering_has_nothing_to_restore(self, monkeypatch):
        """A platform that keeps the priority it had is not written back"""
        calls = []
        from alasio.ext.proc import nice

        monkeypatch.setattr(nice, 'nice_get', lambda pid: 32)
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        monkeypatch.setattr(
            nice, 'set_lowest_process_priority', lambda: (False, PermissionError('admin process')))

        saved = runner_module.set_lowest_priority()
        runner_module.restore_priority(saved)

        assert saved is None
        assert calls == []

    def test_a_priority_that_cannot_be_read_is_never_taken(self, monkeypatch):
        """
        The class is only lowered when the one it is in is known

        The value read is the only thing that can hand the class back, so taking
        the lowest class without it would leave the repair in a class it cannot
        leave, and the idle class is not scheduled at all while the machine is
        busy -- the own exit of the run included.
        """
        calls = []
        import psutil

        from alasio.ext.proc import nice

        def refuse(pid):
            raise psutil.AccessDenied(pid)

        monkeypatch.setattr(nice, 'nice_get', refuse)
        monkeypatch.setattr(
            nice, 'set_lowest_process_priority', lambda: calls.append('set') or (True, None))

        assert runner_module.set_lowest_priority() is None
        assert calls == []

    def test_a_restore_the_platform_refuses_is_ignored(self, monkeypatch):
        """The run already holds what it did, the priority is not the run"""
        from alasio.ext.proc import nice

        def refuse(pid, value):
            raise PermissionError('priority requires privilege')

        monkeypatch.setattr(nice, 'nice_set', refuse)
        runner_module.restore_priority(32)

    def test_a_platform_without_the_abstraction(self, monkeypatch):
        """Importing the abstraction is what breaks on some platforms"""
        monkeypatch.setitem(sys.modules, 'alasio.ext.proc.nice', None)
        # A run that cannot be lowered is still a run
        assert runner_module.set_lowest_priority() is None
        # ...and a priority nobody lowered needs no restore
        runner_module.restore_priority(None)


class TestThePlatform:
    """Which platforms are lowered at all"""

    def test_a_posix_platform_keeps_its_priority(self, monkeypatch):
        """
        A posix process cannot hand a nice value back, so it is never taken

        The repair would stay starved for the rest of its life, its own exit
        included, and the manager stops a child that is still there half a
        second after its pipe ended and records that stop as a failure.
        """
        import psutil

        from alasio.ext.proc import nice

        calls = []
        monkeypatch.setattr(psutil, 'WINDOWS', False)
        monkeypatch.setattr(nice, 'nice_get', lambda pid: calls.append('get') or 0)
        monkeypatch.setattr(
            nice, 'set_lowest_process_priority', lambda: calls.append('set') or (True, None))

        assert runner_module.set_lowest_priority() is None
        assert calls == []

    def test_windows_is_lowered(self, monkeypatch):
        """The strict scheduler of windows is what makes the request necessary"""
        import psutil

        from alasio.ext.proc import nice

        calls = []
        monkeypatch.setattr(psutil, 'WINDOWS', True)
        monkeypatch.setattr(nice, 'nice_get', lambda pid: 0x20)
        monkeypatch.setattr(
            nice, 'set_lowest_process_priority', lambda: calls.append('set') or (True, None))

        assert runner_module.set_lowest_priority() == 0x20
        assert calls == ['set']
