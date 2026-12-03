"""
Tests for alasio.ext.proc.sig.

The module is the process end of the device search and of the worker cleanup, so
a wrong signal is expensive: it either does nothing at all or ends the wrong
process. The tests check the two wrappers against a real child process, and the
posix guards that keep a pid of 0 or a negative pid from signalling every
process of the group.
"""
import signal
import subprocess
import sys

import psutil
import pytest

from alasio.ext.proc import sig

pytestmark = pytest.mark.parallel

# No such process exists on any platform, so every signal to it has to fail
MISSING_PID = 0x7FFFFFFF


@pytest.fixture
def child():
    """
    A process that stays alive until the test ends

    Yields:
        subprocess.Popen: The child process
    """
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


class TestProcessTerminate:
    """Tests for process_terminate()."""

    def test_terminates_a_child(self, child):
        assert sig.process_terminate(child.pid) == (True, None)
        assert child.wait(timeout=30) is not None

    def test_reports_a_missing_process(self):
        ok, error = sig.process_terminate(MISSING_PID)
        assert ok is False
        assert isinstance(error, Exception)


class TestProcessKill:
    """Tests for process_kill()."""

    def test_ends_a_child(self, child):
        assert sig.process_kill(child.pid) == (True, None)
        assert child.wait(timeout=30) is not None

    def test_reports_a_missing_process(self):
        ok, error = sig.process_kill(MISSING_PID)
        assert ok is False
        assert isinstance(error, Exception)


@pytest.mark.skipif(psutil.WINDOWS, reason='windows has no signal numbers, both wrappers end the process')
class TestSignalFunctions:
    """Tests for the posix terminate() / kill() behind the wrappers."""

    def test_terminate_sends_sigterm(self, child):
        sig.terminate(child.pid)
        assert child.wait(timeout=30) == -signal.SIGTERM

    def test_kill_sends_sigkill(self, child):
        sig.kill(child.pid)
        assert child.wait(timeout=30) == -signal.SIGKILL


@pytest.mark.skipif(psutil.WINDOWS, reason='windows has no signal numbers, the pid guards are posix only')
class TestPidGuards:
    """
    Tests for the refusal of a pid that would reach more than one process.

    `os.kill(0, ...)` signals every process of the group and a negative pid
    signals a whole process group, so both are refused before the os is reached.
    """

    @pytest.mark.parametrize('pid', [0, -1])
    def test_terminate_refuses_the_pid(self, pid):
        with pytest.raises(ValueError):
            sig.terminate(pid)

    @pytest.mark.parametrize('pid', [0, -1])
    def test_kill_refuses_the_pid(self, pid):
        with pytest.raises(ValueError):
            sig.kill(pid)

    @pytest.mark.parametrize('pid', [0, -1])
    def test_process_terminate_reports_the_refusal(self, pid):
        ok, error = sig.process_terminate(pid)
        assert ok is False
        assert isinstance(error, ValueError)

    @pytest.mark.parametrize('pid', [0, -1])
    def test_process_kill_reports_the_refusal(self, pid):
        ok, error = sig.process_kill(pid)
        assert ok is False
        assert isinstance(error, ValueError)
