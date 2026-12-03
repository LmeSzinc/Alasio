"""
Tests for alasio.ext.proc.iter against the real process table.

The walk over the process table is the hot path of the device search, so it is
checked on the table of the machine, not only on a fake one: the process that
runs the suite and the children it spawns have to be in the answer, with the
cmdline psutil reports for them, and the answer may never hold an entry the
caller cannot use. The windows filters are checked on the real table as well,
where the console hosts and the idle processes actually are.

The tests read the table of the machine but never change it, and they only
recognise their own children, so they need no privilege.
"""
import os
import subprocess
import sys
import time

import psutil
import pytest

from alasio.ext.proc.cmd import get_cmdline
from alasio.ext.proc.iter import pids, process_iter

pytestmark = pytest.mark.parallel

# A posix child is forked before it execs, so for a moment /proc reports the
# cmdline it inherited from this process. Every read waits for this argument.
MARKER = 'alasio-ext-proc-iter-marker'

# The child announces itself once its interpreter runs, so the cmdline a test
# reads is the final one. A framework build of python on macOS re-execs itself
# out of its app bundle while it starts, which rewrites argv[0] from the
# launcher the caller spawned to the interpreter inside the bundle: a read
# taken before that names a command line the process no longer has, and psutil
# taken after it names another one.
READY_CHILD = """
import time

print('ready', flush=True)
time.sleep(30)
"""


@pytest.fixture
def spawn():
    """
    Spawn a sleeping child and reap it after the test

    The child announces itself once its interpreter runs, and the spawn waits
    for that: every cmdline a test reads afterwards is the one of a settled
    process.

    Returns:
        callable: Spawns a child that runs `python -c sleep(30)` with the given
            arguments and answers the Popen object
    """
    processes = []

    def install(*arguments):
        process = subprocess.Popen(
            [sys.executable, '-c', READY_CHILD] + list(arguments),
            stdout=subprocess.PIPE,
            universal_newlines=True,
        )
        processes.append(process)
        line = process.stdout.readline().strip()
        assert line == 'ready', 'the child did not announce itself: %r' % line
        return process

    yield install

    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()


def wait_for_marker(pid, timeout=10):
    """
    Wait until a child has exec'd the command line it was spawned with

    Args:
        pid (int): Child process
        timeout (float): Seconds to wait at most. Defaults to 10.

    Returns:
        "list[str]": Last cmdline read, contains MARKER unless the wait timed out
    """
    deadline = time.monotonic() + timeout
    cmdline = get_cmdline(pid)
    while MARKER not in cmdline and time.monotonic() < deadline:
        time.sleep(0.01)
        cmdline = get_cmdline(pid)
    return cmdline


class TestPidsOnTheRealTable:
    """Tests for pids() against the process table of the machine."""

    def test_is_sorted(self):
        values = pids()
        assert values == sorted(values)
        assert all(isinstance(pid, int) for pid in values)

    def test_has_no_duplicates(self):
        values = pids()
        assert len(values) == len(set(values))

    def test_contains_the_calling_process(self):
        assert os.getpid() in pids()

    def test_contains_a_spawned_child(self, spawn):
        child = spawn()
        assert child.pid in pids()


class TestProcessIterOnTheRealTable:
    """The walk over the process table of the machine."""

    def test_yields_a_non_empty_cmdline_for_every_process(self):
        rows = list(process_iter())
        assert rows
        for pid, cmdline in rows:
            assert isinstance(pid, int)
            assert isinstance(cmdline, list)
            assert len(cmdline) >= 1
            assert all(isinstance(argument, str) for argument in cmdline)
            assert cmdline[0]

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_contains_the_calling_process(self):
        rows = dict(process_iter())
        assert os.getpid() in rows
        assert rows[os.getpid()] == psutil.Process().cmdline()

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_keeps_a_spawned_child(self, spawn):
        child = spawn(MARKER, '--flag')
        assert MARKER in wait_for_marker(child.pid)
        rows = dict(process_iter())
        assert child.pid in rows
        assert rows[child.pid] == psutil.Process(child.pid).cmdline()

    @pytest.mark.skipif(not psutil.WINDOWS, reason='the idle processes are a windows concept')
    def test_skips_the_idle_processes(self):
        rows = dict(process_iter())
        assert 0 not in rows
        assert 4 not in rows

    @pytest.mark.skipif(not psutil.WINDOWS, reason='the console host is a windows concept')
    def test_skips_every_console_host(self):
        """A machine with consoles open runs many of them, none is an emulator"""
        def file_name(exe):
            return exe.rpartition('\\')[2].rpartition('/')[2].lower()

        rows = list(process_iter())
        assert [pid for pid, cmdline in rows if file_name(cmdline[0]) == 'conhost.exe'] == []
