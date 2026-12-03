"""
Tests for alasio.ext.proc.sig.

The module is the process end of the device search and of the worker cleanup, so
a wrong signal is expensive: it either does nothing at all or ends the wrong
process. The tests check the two wrappers against a real child process, the
translation of the platform errors into the psutil ones, and the posix guards
that keep a pid of 0 or a negative pid from signalling every process of the
group.
"""
import importlib.util
import signal
import subprocess
import sys
import types

import psutil
import pytest

from alasio.ext.proc import sig

pytestmark = pytest.mark.parallel

# No such process exists on any platform, so every signal to it has to fail
MISSING_PID = 0x7FFFFFFF

# Windows has no SIGKILL, the fake posix platform still has to name both
SIGTERM = getattr(signal, 'SIGTERM', 15)
SIGKILL = getattr(signal, 'SIGKILL', 9)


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


@pytest.fixture
def fake_platform(monkeypatch):
    """
    Load a fresh copy of sig.py on a chosen platform

    The branch and the platform modules are picked at import time, so the module
    is executed again against a fake platform instead of patching the functions
    it produced. This also drives the branch of the other platform, which the
    suite cannot reach on the host.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs the fake platform and answers the loaded module
    """
    def install(windows, proc_kill=None, os_kill=None, openbsd=False, pid_exists=None):
        """
        Args:
            windows (bool): True for the windows branch, False for the posix one
            proc_kill (callable): Fake `cext.proc_kill(pid)` of the windows branch
            os_kill (callable): Fake `os.kill(pid, sig)` of the posix branch
            openbsd (bool): Whether the fake platform is OpenBSD
            pid_exists (callable): Fake `psutil.pid_exists(pid)`

        Returns:
            module: The loaded copy of sig.py
        """
        monkeypatch.setattr(psutil, 'POSIX', not windows)
        monkeypatch.setattr(psutil, 'WINDOWS', windows)
        monkeypatch.setattr(psutil, 'OPENBSD', openbsd)
        monkeypatch.setattr(psutil, 'pid_exists', pid_exists or (lambda pid: False))
        # The windows branch imports this module, it does not exist on the host
        fake_cext = types.SimpleNamespace(proc_kill=proc_kill)
        monkeypatch.setitem(sys.modules, 'psutil._psutil_windows', fake_cext)
        monkeypatch.setattr(psutil, '_psutil_windows', fake_cext, raising=False)
        spec = importlib.util.spec_from_file_location('alasio.ext.proc.sig_fake', sig.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not windows:
            # The fake posix platform is driven on any host, where the signal
            # numbers of the host may be missing (windows has no SIGKILL)
            module.signal = types.SimpleNamespace(SIGTERM=SIGTERM, SIGKILL=SIGKILL)
        if os_kill is not None:
            module.os = types.SimpleNamespace(kill=os_kill)
        return module

    return install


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


class TestTranslationOnPosix:
    """The posix branch, driven by a fake platform on every platform."""

    def test_sends_sigterm_and_sigkill(self, fake_platform):
        calls = []
        module = fake_platform(windows=False, os_kill=lambda pid, sig: calls.append((pid, sig)))
        module.terminate(1234)
        module.kill(1234)
        assert calls == [(1234, SIGTERM), (1234, SIGKILL)]

    def test_a_missing_process_is_no_such_process(self, fake_platform):
        def os_kill(pid, sig):
            raise ProcessLookupError(3, 'No such process')

        module = fake_platform(windows=False, os_kill=os_kill)
        with pytest.raises(psutil.NoSuchProcess) as info:
            module.terminate(1234)
        assert info.value.pid == 1234
        assert isinstance(info.value.__cause__, ProcessLookupError)

    def test_a_denied_signal_is_access_denied(self, fake_platform):
        def os_kill(pid, sig):
            raise PermissionError(1, 'Operation not permitted')

        module = fake_platform(windows=False, os_kill=os_kill)
        with pytest.raises(psutil.AccessDenied) as info:
            module.kill(1234)
        assert info.value.pid == 1234
        assert isinstance(info.value.__cause__, PermissionError)

    def test_an_openbsd_zombie_is_reported_as_a_zombie(self, fake_platform):
        """os.kill answers ProcessLookupError for a zombie on OpenBSD"""
        def os_kill(pid, sig):
            raise ProcessLookupError(3, 'No such process')

        module = fake_platform(windows=False, os_kill=os_kill, openbsd=True, pid_exists=lambda pid: True)
        with pytest.raises(psutil.ZombieProcess) as info:
            module.kill(1234)
        assert info.value.pid == 1234

    def test_the_wrappers_report_the_translated_error(self, fake_platform):
        def os_kill(pid, sig):
            raise PermissionError(1, 'Operation not permitted')

        module = fake_platform(windows=False, os_kill=os_kill)
        ok, error = module.process_kill(1234)
        assert ok is False
        assert isinstance(error, psutil.AccessDenied)


class TestTranslationOnWindows:
    """The windows branch, driven by a fake platform on every platform."""

    def test_terminate_is_kill(self, fake_platform):
        module = fake_platform(windows=True, proc_kill=lambda pid: None)
        assert module.terminate is module.kill

    def test_a_missing_process_is_no_such_process(self, fake_platform):
        def proc_kill(pid):
            raise ProcessLookupError(3, 'force no such process')

        module = fake_platform(windows=True, proc_kill=proc_kill)
        with pytest.raises(psutil.NoSuchProcess) as info:
            module.terminate(1234)
        assert info.value.pid == 1234

    def test_a_denied_signal_is_access_denied(self, fake_platform):
        def proc_kill(pid):
            raise PermissionError(13, 'Access is denied')

        module = fake_platform(windows=True, proc_kill=proc_kill)
        with pytest.raises(psutil.AccessDenied) as info:
            module.kill(1234)
        assert info.value.pid == 1234

    def test_a_winerror_without_a_permission_error_is_access_denied(self, fake_platform):
        """The C extension may raise a plain OSError that only carries winerror"""
        class WinErrorOSError(OSError):
            winerror = 1314

        def proc_kill(pid):
            raise WinErrorOSError(0, 'A required privilege is not held by the client')

        module = fake_platform(windows=True, proc_kill=proc_kill)
        with pytest.raises(psutil.AccessDenied):
            module.kill(1234)

    def test_another_error_is_passed_through(self, fake_platform):
        error = OSError(22, 'Invalid argument')

        def proc_kill(pid):
            raise error

        module = fake_platform(windows=True, proc_kill=proc_kill)
        assert module.process_kill(1234) == (False, error)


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
