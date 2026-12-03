"""
Tests for alasio.ext.proc.iter.

The module walks every process of the machine, which is the hot path of the
device search: a process without a readable cmdline has to be skipped instead of
ending the walk, and the walk itself has to stay a cheap pid scan. The windows
side of the walk has filters of its own (the idle processes and the conhost
processes of the session), so the two branches are driven with a fake process
table instead of being left to whichever platform runs the suite.
"""
import os
from types import SimpleNamespace

import psutil
import pytest

from alasio.ext.proc import iter as iter_module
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
        callable: Installs a table of (pid, cmdline) rows under the given branch
    """
    def install(windows, cmdlines):
        monkeypatch.setattr(iter_module, 'psutil', SimpleNamespace(WINDOWS=windows))
        monkeypatch.setattr(iter_module, 'pids', lambda: sorted(cmdlines))
        monkeypatch.setattr(iter_module, 'get_cmdline', lambda pid: cmdlines[pid])

    return install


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
            # The session host of a console, its exe is prefixed with \??\
            412: [r'\??\C:\Windows\system32\conhost.exe'],
            # A normal process
            424: ['C:/Program Files/Alasio/python.exe', '-m', 'alasio.backend'],
        })
        assert list(process_iter()) == [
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


class TestProcessIterOnPosix:
    """The posix branch, driven by a fake process table on every platform."""

    def test_skips_the_processes_without_a_cmdline(self, fake_table):
        fake_table(windows=False, cmdlines={
            # The kernel thread, psutil reports it with a cmdline on some systems
            2: ['kthreadd'],
            # A process owned by another user, get_cmdline() answered []
            388: [],
            # The windows filters do not apply here, pid 4 has a cmdline
            4: ['/sbin/init'],
        })
        assert list(process_iter()) == [
            (2, ['kthreadd']),
            (4, ['/sbin/init']),
        ]
