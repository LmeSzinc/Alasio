"""
Tests for alasio.ext.proc.iter.

The module walks every process of the machine, which is the hot path of the
device search: a process without a readable cmdline has to be skipped instead of
ending the walk, and the walk itself has to stay a cheap pid scan. A windows
process that is being created or terminated may answer ERROR_PARTIAL_COPY, so it
is read again after the rest of the table instead of stalling the walk. The
windows side of the walk has filters of its own (the idle processes and the
conhost processes of the session), so the two branches are driven with a fake
process table instead of being left to whichever platform runs the suite.
"""
import os
from types import SimpleNamespace

import psutil
import pytest

from alasio.ext.proc import iter as iter_module
from alasio.ext.proc.cmd import PartialCopy
from alasio.ext.proc.iter import pids, process_iter

pytestmark = pytest.mark.parallel


@pytest.fixture
def fake_table(monkeypatch):
    """
    Replace the process table the walk reads

    The branch of process_iter() is decided by psutil.WINDOWS at call time, so
    both halves of the walk can be driven on every platform instead of leaving
    one of them to the platform that runs the suite.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs a table of pid answers under the given branch and
            returns the pids in the order the walk read them
    """
    def install(windows, cmdlines, errors=None, partial_copy=None):
        """
        Args:
            windows (bool): True to drive the windows branch
            cmdlines (dict): Successful cmdline per pid
            errors (dict): Pid that fails with a permanent error on every read,
                mapped to that error
            partial_copy (dict): Pid that answers ERROR_PARTIAL_COPY, mapped to
                True if it keeps answering it after the first read

        Returns:
            list[int]: Pids in the order the walk read them
        """
        errors = errors or {}
        partial_copy = partial_copy or {}
        attempts = {}
        calls = []

        def get_cmdline(pid, raise_partial_copy=False):
            calls.append(pid)
            attempt = attempts.get(pid, 0)
            attempts[pid] = attempt + 1
            if pid in errors:
                return []
            unreadable = pid in partial_copy and (attempt == 0 or partial_copy[pid])
            if unreadable:
                if raise_partial_copy:
                    raise PartialCopy(pid)
                return []
            return cmdlines.get(pid, [])

        all_pids = set(cmdlines) | set(errors) | set(partial_copy)
        monkeypatch.setattr(iter_module, 'psutil', SimpleNamespace(WINDOWS=windows))
        monkeypatch.setattr(iter_module, 'pids', lambda: sorted(all_pids))
        monkeypatch.setattr(iter_module, 'get_cmdline', get_cmdline)
        return calls

    return install


@pytest.fixture
def fake_clock(monkeypatch):
    """
    Replace the clock the retry reads

    The wait before a retry is a real sleep on the platform that runs the suite,
    which would make the tests slow and their timing dependent on the machine.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs a clock and returns the list of requested waits
    """
    def install(ticks=None):
        """
        Args:
            ticks (list[float]): Times perf_counter() answers in order, a
                frozen clock of 0.0 when not given

        Returns:
            list[float]: Waits requested from sleep()
        """
        remaining = list(ticks) if ticks is not None else None
        sleeps = []

        def perf_counter():
            if remaining:
                return remaining.pop(0)
            return 0.0

        def sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr(iter_module, 'time', SimpleNamespace(perf_counter=perf_counter, sleep=sleep))
        return sleeps

    return install


class TestIsAcceptableCmdline:
    """The filter process_iter() applies to every cmdline it reads."""

    @pytest.mark.parametrize("cmd, expected", [
        # Nothing was read
        ([], False),
        # The command line holds a single empty argument
        ([''], False),
        # An empty exe is not a path, whatever follows it
        (['', '--flag'], False),
        # The session host of a console, started with an NT path
        ([r'\??\C:\Windows\system32\conhost.exe'], False),
        # The file name of windows is case insensitive
        ([r'\??\C:\Windows\system32\CONHOST.EXE'], False),
        # The same process, started with a DOS path
        ([r'C:\Windows\system32\conhost.exe'], False),
        # Only the name conhost.exe is the console host, not a name ending with it
        ([r'\??\C:\Tools\notconhost.exe'], True),
        # An emulator launched with an NT path must not be hidden, the win32
        # file api resolves it to the same DOS path
        ([r'\??\E:\ProgramFiles\MuMuPlayer-12.0\shell\MuMuPlayer.exe'], True),
        # A device path is reported as it is, get_cmdline() can produce one
        ([r'\Device\HarddiskVolume1\tools\a.exe'], True),
        # A normal process
        (['C:/Program Files/Alasio/python.exe'], True),
        (['C:/Program Files/Alasio/python.exe', '-m', 'alasio.backend'], True),
        (['/sbin/init'], True),
    ])
    def test_is_acceptable_cmdline(self, cmd, expected):
        assert iter_module._is_acceptable_cmdline(cmd) is expected


class TestPids:
    """Tests for pids()."""

    def test_is_sorted(self):
        values = pids()
        assert values == sorted(values)
        assert all(isinstance(pid, int) for pid in values)

    def test_has_no_duplicates(self):
        values = pids()
        assert len(values) == len(set(values))

    def test_contains_the_calling_process(self):
        assert os.getpid() in pids()


class TestProcessIterOnRealProcesses:
    """The walk over the process table of the machine."""

    def test_yields_a_non_empty_cmdline_for_every_process(self):
        rows = list(process_iter())
        assert rows
        for pid, cmdline in rows:
            assert isinstance(pid, int)
            assert isinstance(cmdline, list)
            assert len(cmdline) >= 1
            assert all(isinstance(argument, str) for argument in cmdline)

    def test_contains_the_calling_process(self):
        rows = dict(process_iter())
        assert os.getpid() in rows
        assert rows[os.getpid()]

    @pytest.mark.skipif(not psutil.WINDOWS, reason='the idle processes are a windows concept')
    def test_skips_the_idle_processes(self):
        rows = dict(process_iter())
        assert 0 not in rows
        assert 4 not in rows


class TestProcessIterOnWindows:
    """The windows branch, driven by a fake process table on every platform."""

    def test_skips_the_processes_without_a_cmdline(self, fake_table):
        fake_table(windows=True, cmdlines={
            # Taskmgr and process-hacker always show these two
            0: ['System Idle Process'],
            4: ['System'],
            # A protected process, get_cmdline() answered []
            388: [],
            # A process whose command line holds a single empty argument
            396: [''],
            # The session host of a console, it is never an emulator
            412: [r'\??\C:\Windows\system32\conhost.exe'],
            # An emulator launched with an NT path is a process to report
            416: [r'\??\E:\ProgramFiles\MuMuPlayer-12.0\shell\MuMuPlayer.exe'],
            # A normal process
            424: ['C:/Program Files/Alasio/python.exe', '-m', 'alasio.backend'],
        })
        assert list(process_iter()) == [
            (416, [r'\??\E:\ProgramFiles\MuMuPlayer-12.0\shell\MuMuPlayer.exe']),
            (424, ['C:/Program Files/Alasio/python.exe', '-m', 'alasio.backend']),
        ]

    def test_keeps_every_process_with_a_cmdline(self, fake_table):
        fake_table(windows=True, cmdlines={
            100: ['a.exe'],
            104: ['b.exe', '--flag'],
        })
        assert list(process_iter()) == [
            (100, ['a.exe']),
            (104, ['b.exe', '--flag']),
        ]

    def test_retries_a_partial_copy_failure_after_the_first_pass(self, fake_table, fake_clock):
        """A transient failure is read again after the rest of the table"""
        sleeps = fake_clock()
        calls = fake_table(
            windows=True,
            cmdlines={
                100: ['a.exe'],
                104: ['b.exe'],
            },
            partial_copy={
                100: False,
            },
        )
        assert list(process_iter()) == [
            (104, ['b.exe']),
            (100, ['a.exe']),
        ]
        assert calls == [100, 104, 100]
        # The failed pid is the first of the pass, the other pid is its wait
        assert sleeps == [iter_module.PARTIAL_COPY_RETRY_WAIT]

    def test_retries_a_partial_copy_failure_only_once(self, fake_table, fake_clock):
        sleeps = fake_clock()
        calls = fake_table(
            windows=True,
            cmdlines={100: ['a.exe']},
            partial_copy={104: True},
        )
        assert list(process_iter()) == [(100, ['a.exe'])]
        assert calls == [100, 104, 104]
        assert sleeps == [iter_module.PARTIAL_COPY_RETRY_WAIT]

    def test_waits_a_failure_at_the_end_of_the_pass(self, fake_table, fake_clock):
        """The last pid of the pass has nothing left to wait for"""
        sleeps = fake_clock()
        calls = fake_table(
            windows=True,
            cmdlines={
                100: ['a.exe'],
                104: ['b.exe'],
            },
            partial_copy={
                104: False,
            },
        )
        assert list(process_iter()) == [(100, ['a.exe']), (104, ['b.exe'])]
        assert calls == [100, 104, 104]
        assert sleeps == [iter_module.PARTIAL_COPY_RETRY_WAIT]

    def test_does_not_wait_when_the_pass_was_long_enough(self, fake_table, fake_clock):
        """A failure early in the pass already has its wait"""
        sleeps = fake_clock([0.0, 0.005])
        calls = fake_table(
            windows=True,
            cmdlines={104: ['b.exe']},
            partial_copy={
                100: False,
            },
        )
        assert list(process_iter()) == [(104, ['b.exe'])]
        assert calls == [100, 104, 100]
        assert sleeps == []

    def test_does_not_retry_a_permanent_error(self, fake_table, fake_clock):
        sleeps = fake_clock()
        calls = fake_table(
            windows=True,
            cmdlines={100: ['a.exe']},
            errors={388: psutil.AccessDenied(388)},
        )
        assert list(process_iter()) == [(100, ['a.exe'])]
        assert calls == [100, 388]
        assert sleeps == []


class TestProcessIterOnPosix:
    """The posix branch, driven by a fake process table on every platform."""

    def test_skips_the_processes_without_a_cmdline(self, fake_table):
        fake_table(windows=False, cmdlines={
            # The kernel thread, psutil reports it with a cmdline on some systems
            2: ['kthreadd'],
            # A process owned by another user, get_cmdline() answered []
            388: [],
            # A process whose command line holds a single empty argument
            396: [''],
            # The windows filters do not apply here, pid 4 has a cmdline
            4: ['/sbin/init'],
        })
        assert list(process_iter()) == [
            (2, ['kthreadd']),
            (4, ['/sbin/init']),
        ]

    def test_does_not_retry_a_failed_process(self, fake_table, fake_clock):
        """ERROR_PARTIAL_COPY is a windows error, the posix walk reads once"""
        sleeps = fake_clock()
        calls = fake_table(
            windows=False,
            cmdlines={2: ['kthreadd']},
            partial_copy={4: True},
        )
        assert list(process_iter()) == [(2, ['kthreadd'])]
        assert calls == [2, 4]
        assert sleeps == []
