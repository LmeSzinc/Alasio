"""
Tests for alasio.ext.proc.sig against real processes.

A signal either ends the process it names or does nothing, so the wrappers are
checked on children this process spawns: the child has to be gone from the table
afterwards, and the posix branch has to send the signal it documents instead of
the other one. A pid that names no process has to answer the psutil exception,
so a caller can tell "it is already gone" from "it refused".

The tests only signal their own children, so they need no privilege.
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


class TestTranslatedErrors:
    """
    The wrappers report the psutil errors, not the native ones.

    psutil.Process.terminate() translates a process that is gone into
    NoSuchProcess and a refused signal into AccessDenied; the raw bindings do
    not, so this module does the translation itself.
    """

    @pytest.mark.parametrize('func', [sig.process_terminate, sig.process_kill])
    def test_a_missing_process_is_no_such_process(self, func):
        ok, error = func(MISSING_PID)
        assert ok is False
        assert isinstance(error, psutil.NoSuchProcess)
        assert not isinstance(error, OSError)

    @pytest.mark.parametrize('func', [sig.terminate, sig.kill])
    def test_the_raw_binding_raises_it_too(self, func):
        with pytest.raises(psutil.NoSuchProcess):
            func(MISSING_PID)


@pytest.mark.skipif(psutil.WINDOWS, reason='windows has no signal numbers, both wrappers end the process')
class TestSignalFunctions:
    """Tests for the posix terminate() / kill() behind the wrappers."""

    def test_terminate_sends_sigterm(self, child):
        sig.terminate(child.pid)
        assert child.wait(timeout=30) == -signal.SIGTERM

    def test_kill_sends_sigkill(self, child):
        sig.kill(child.pid)
        assert child.wait(timeout=30) == -signal.SIGKILL
