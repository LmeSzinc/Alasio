"""
Tests for alasio.ext.proc.cmd against real processes.

psutil is the reference implementation the fork of cmdline() was copied from, so
a real process has to answer exactly what psutil answers for it. The other half
of the contract is the failure side: a pid that names no process may not raise
out of the scan, it has to answer an empty cmdline.

The tests spawn their own children and read only processes they own, so they
need no privilege and run on the three systems CI covers.
"""
import os
import subprocess
import sys
import time

import psutil
import pytest

from alasio.ext.proc.cmd import get_cmdline, get_executable

pytestmark = pytest.mark.parallel

# No such process exists on any platform, so every lookup of them has to fail.
# The middle one does not fit the DWORD the windows binding takes, the last one
# fits no pid type at all: both have to be an error of the lookup, not of the scan.
MISSING_PIDS = [0x7FFFFFFF, 2 ** 31 + 5, 10 ** 20]

# A posix child is forked before it execs, so for a moment /proc reports the
# cmdline it inherited from this process. Every read waits for this argument.
MARKER = 'alasio-ext-proc-cmdline-marker'

# The child announces itself once its interpreter runs, so a read taken by a
# test is the one of a settled process. A framework build of python on macOS
# re-execs itself out of its app bundle while it starts, which rewrites argv[0]
# from the launcher the caller spawned to the interpreter inside the bundle.
SLEEPING_CHILD = """
import time

print('ready', flush=True)
time.sleep(30)
"""


@pytest.fixture
def spawn():
    """
    Spawn sleeping children and reap them after the test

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
            [sys.executable, '-c', SLEEPING_CHILD] + list(arguments),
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


class TestGetCmdlineOnARealProcess:
    """The platform implementation reads the argv of a process that exists."""

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_matches_psutil_for_the_calling_process(self):
        assert get_cmdline(os.getpid()) == psutil.Process().cmdline()

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_matches_psutil_for_children(self, spawn):
        """Every argument survives, a space inside one included"""
        plain = spawn(MARKER, '--flag')
        spaced = spawn('an argument with spaces', MARKER)
        for child in (plain, spaced):
            assert MARKER in wait_for_marker(child.pid)
            # The child sleeps, so the two reads see the same settled cmdline
            assert get_cmdline(child.pid) == psutil.Process(child.pid).cmdline()

    @pytest.mark.skipif(not psutil.WINDOWS, reason='the windows binding answers [] for the idle processes')
    def test_the_idle_processes_have_no_cmdline(self):
        """The C extension short circuits pid 0 and 4 instead of opening them"""
        assert get_cmdline(0) == []
        assert get_cmdline(4) == []

    @pytest.mark.skipif(not psutil.LINUX, reason='the empty cmdline file of a zombie is a linux detail')
    def test_a_zombie_process_has_no_cmdline(self):
        """The fork does not raise for a zombie, an empty cmdline is enough"""
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        try:
            status = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                status = psutil.Process(child.pid).status()
                if status == psutil.STATUS_ZOMBIE:
                    break
                time.sleep(0.01)
            assert status == psutil.STATUS_ZOMBIE
            assert get_cmdline(child.pid) == []
        finally:
            # Reaping the child is the only thing this process still owes it
            child.wait()


class TestGetExecutableOnARealProcess:
    """The first argument of the cmdline, read from a process that exists."""

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_of_the_calling_process_is_its_first_argument(self):
        assert get_executable(os.getpid()) == get_cmdline(os.getpid())[0]

    @pytest.mark.parametrize('pid', MISSING_PIDS)
    def test_of_a_missing_process_is_an_empty_string(self, pid):
        value = get_executable(pid)
        assert value == ''
        assert isinstance(value, str)
