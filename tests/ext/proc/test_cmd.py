"""
Tests for alasio.ext.proc.cmd.

The module keeps a fork of psutil's cmdline() for every platform, so the tests
check it the way the fork is meant to behave: the value of a real process is the
value psutil itself reports, and every error a dead or protected process raises
becomes an empty cmdline instead of ending the process scan.

The linux fork reads /proc/<pid>/cmdline by itself, so its parsing of the null
byte separators is driven by a canned file content and runs on linux only. The
other platforms read the cmdline through the C extension and are covered with a
real child process instead.
"""
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import psutil
import pytest

from alasio.ext.proc import cmd as cmd_module
from alasio.ext.proc.cmd import ERROR_PARTIAL_COPY, PartialCopy, get_cmdline, get_executable, is_partial_copy_error

pytestmark = pytest.mark.parallel

# No such process exists on any platform, so every lookup of them has to fail.
# The middle one does not fit the DWORD the windows binding takes, the last one
# fits no pid type at all: both have to be an error of the lookup, not of the scan.
MISSING_PIDS = [0x7FFFFFFF, 2 ** 31 + 5, 10 ** 20]


class FakeWindowsError(Exception):
    """
    An exception shaped like the one the windows C extension raises

    OSError carries winerror on windows only, so a real OSError cannot express
    it on the platform that runs the tests.
    """

    def __init__(self, winerror):
        """
        Args:
            winerror (int): Error code the windows api answered
        """
        super().__init__(winerror)
        self.winerror = winerror


@pytest.fixture
def windows(monkeypatch):
    """
    Make the module believe it runs on windows

    ERROR_PARTIAL_COPY only exists there, so the tests driving it have to say
    which platform they run as instead of depending on the machine.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest
    """
    monkeypatch.setattr(cmd_module, 'psutil', SimpleNamespace(WINDOWS=True))


class FakeOpenText:
    """
    Stand-in of psutil's open_text() that answers a fixed file content

    It is also the context manager it returns, which is enough for the single
    `with open_text(path) as f` of the linux cmdline().
    """

    def __init__(self, data):
        """
        Args:
            data (str): Content the fake file answers on read()
        """
        self.data = data
        self.paths = []

    def __call__(self, path):
        self.paths.append(path)
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def read(self):
        return self.data


class TestGetCmdline:
    """Tests for get_cmdline()."""

    def test_passes_the_pid_through(self, monkeypatch):
        seen = []

        def cmdline(pid):
            seen.append(pid)
            return ['python', '-m', 'pytest']

        monkeypatch.setattr(cmd_module, 'cmdline', cmdline)
        assert get_cmdline(1234) == ['python', '-m', 'pytest']
        assert seen == [1234]

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_matches_psutil_for_a_real_process(self):
        """The fork answers what the psutil it was copied from answers"""
        assert get_cmdline(os.getpid()) == psutil.Process().cmdline()

    @pytest.mark.parametrize('error', [
        # A process owned by another user
        psutil.AccessDenied(pid=1),
        # A process that died between the pid list and the lookup
        psutil.NoSuchProcess(pid=1),
        # /proc/<pid>/cmdline of a process that changed its own title
        IndexError('list index out of range'),
        # [WinError 87] of ReadProcessMemory, [Errno 3] of psutil_pid_is_running
        OSError(3, 'No such process'),
        PermissionError(13, 'Permission denied'),
        # [WinError 299] of ReadProcessMemory, a transient partial read
        FakeWindowsError(ERROR_PARTIAL_COPY),
        # Anything else the platform raises, the scan must survive it
        RuntimeError('unexpected'),
    ])
    def test_every_error_becomes_an_empty_cmdline(self, monkeypatch, error):
        def cmdline(pid):
            raise error

        monkeypatch.setattr(cmd_module, 'cmdline', cmdline)
        assert get_cmdline(1234) == []


class TestGetCmdlineRaisePartialCopy:
    """Tests for the flag that reports a transiently unreadable process."""

    @pytest.fixture
    def failing(self, monkeypatch):
        """
        Replace the platform cmdline() with one that raises

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of pytest

        Returns:
            callable: Installs the error and answers it
        """
        def install(error):
            def cmdline(pid):
                raise error

            monkeypatch.setattr(cmd_module, 'cmdline', cmdline)
            return error

        return install

    def test_answers_an_empty_cmdline_by_default(self, windows, failing):
        failing(FakeWindowsError(ERROR_PARTIAL_COPY))
        assert get_cmdline(1234) == []

    def test_raises_when_asked(self, windows, failing):
        error = failing(FakeWindowsError(ERROR_PARTIAL_COPY))
        with pytest.raises(PartialCopy) as info:
            get_cmdline(1234, raise_partial_copy=True)
        assert info.value.pid == 1234
        assert info.value.__cause__ is error

    @pytest.mark.parametrize('error', [
        # A process owned by another user, never retryable
        psutil.AccessDenied(pid=1),
        # A process that died between the pid list and the lookup
        psutil.NoSuchProcess(pid=1),
        # Another windows error of ReadProcessMemory
        FakeWindowsError(87),
        # errno 299 belongs to another error space, not to a partial copy
        OSError(ERROR_PARTIAL_COPY, 'Only part of a read was completed'),
        # Anything else the platform raises, the scan must survive it
        RuntimeError('unexpected'),
    ])
    def test_other_errors_are_still_dropped(self, windows, failing, error):
        failing(error)
        assert get_cmdline(1234, raise_partial_copy=True) == []

    def test_a_platform_without_the_error_never_raises(self, monkeypatch, failing):
        """errno 299 on another platform is a different error"""
        monkeypatch.setattr(cmd_module, 'psutil', SimpleNamespace(WINDOWS=False))
        failing(FakeWindowsError(ERROR_PARTIAL_COPY))
        assert get_cmdline(1234, raise_partial_copy=True) == []


class TestIsPartialCopyError:
    """Tests for the classification of a retryable read error."""

    def test_a_partial_copy_on_windows(self, windows):
        assert is_partial_copy_error(FakeWindowsError(ERROR_PARTIAL_COPY))

    def test_another_windows_error(self, windows):
        assert not is_partial_copy_error(FakeWindowsError(87))

    @pytest.mark.parametrize('error', [
        psutil.AccessDenied(pid=1),
        psutil.NoSuchProcess(pid=1),
        OSError(ERROR_PARTIAL_COPY, 'Only part of a read was completed'),
        OSError(13, 'Access is denied'),
        ValueError('unexpected'),
    ])
    def test_other_errors_are_not_a_partial_copy(self, windows, error):
        assert not is_partial_copy_error(error)

    def test_is_never_a_partial_copy_on_another_platform(self, monkeypatch):
        monkeypatch.setattr(cmd_module, 'psutil', SimpleNamespace(WINDOWS=False))
        assert not is_partial_copy_error(FakeWindowsError(ERROR_PARTIAL_COPY))


class TestGetExecutable:
    """Tests for get_executable()."""

    def test_returns_the_first_argument(self, monkeypatch):
        monkeypatch.setattr(cmd_module, 'get_cmdline', lambda pid: ['C:/Python/python.exe', '-m', 'pytest'])
        assert get_executable(1234) == 'C:/Python/python.exe'

    def test_an_empty_cmdline_answers_an_empty_string(self, monkeypatch):
        monkeypatch.setattr(cmd_module, 'get_cmdline', lambda pid: [])
        assert get_executable(1234) == ''

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_of_the_calling_process_is_its_first_argument(self):
        assert get_executable(os.getpid()) == get_cmdline(os.getpid())[0]


class TestCmdlineOfARealProcess:
    """The platform implementation reads the argv of a process that exists."""

    @pytest.mark.skipif(psutil.SUNOS, reason='sunos answers the cmdline as one string, the fork splits it into a list')
    def test_a_child_process_is_readable(self):
        marker = 'alasio-ext-proc-cmdline-marker'
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', marker])
        try:
            # A posix child is forked before it execs, so for a moment /proc still
            # reports the cmdline it inherited from this process
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cmdline = get_cmdline(child.pid)
                if marker in cmdline:
                    break
                time.sleep(0.01)
        finally:
            child.kill()
            child.wait()
        assert marker in cmdline

    @pytest.mark.parametrize('pid', MISSING_PIDS)
    def test_a_missing_process_answers_an_empty_cmdline(self, pid):
        assert get_cmdline(pid) == []

    @pytest.mark.parametrize('pid', MISSING_PIDS)
    def test_a_missing_process_has_no_executable(self, pid):
        assert get_executable(pid) == ''


@pytest.mark.skipif(not psutil.LINUX, reason='the /proc/<pid>/cmdline parser only exists on linux')
class TestLinuxCmdline:
    """Tests for the linux cmdline() that reads /proc."""

    @pytest.fixture
    def opener(self, monkeypatch):
        """
        Replace the /proc reader of the module and pin the procfs path

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of pytest

        Returns:
            callable: Builds a FakeOpenText of a file content and installs it
        """
        def install(data):
            fake = FakeOpenText(data)
            monkeypatch.setattr(cmd_module, 'open_text', fake)
            monkeypatch.setattr(cmd_module, 'get_procfs_path', lambda: '/proc')
            return fake

        return install

    @pytest.mark.parametrize('data, expected', [
        # The normal case: every argument terminated by a null byte
        ('python\x00-m\x00pytest\x00', ['python', '-m', 'pytest']),
        # One argument only
        ('python\x00', ['python']),
        # A process that changed its title with setproctitle(), spaces and no null byte
        ('chrome --type=renderer --no-sandbox', ['chrome', '--type=renderer', '--no-sandbox']),
        # The null byte survived but the arguments are separated by spaces,
        # see psutil issue 1179
        ('chrome --type=renderer\x00', ['chrome', '--type=renderer']),
        # A null byte separated cmdline that lost its last null byte is taken
        # as one argument, which is what psutil does as well
        ('python\x00-m\x00pytest', ['python\x00-m\x00pytest']),
        # A zombie process has an empty cmdline
        ('', []),
    ])
    def test_parses_the_cmdline_file(self, opener, data, expected):
        fake = opener(data)
        assert cmd_module.cmdline(1234) == expected
        assert fake.paths == ['/proc/1234/cmdline']


@pytest.mark.skipif(not psutil.WINDOWS, reason='the windows cmdline reads the PEB of the target process')
class TestWindowsCmdline:
    """
    Tests for the windows cmdline() that walks the PEB of the target process.

    Reading the PEB needs the memory of the target, so a process of another user
    -- a SYSTEM service in particular -- answers AccessDenied. psutil falls back
    to use_peb=False for those, this fork deliberately does not, which leaves
    such a process invisible to process_iter(). The tests pin the deliberate
    absence of that second call, so adding it or dropping the first one shows up
    here instead of in a silent 20% blind spot of the process scan.
    """

    @pytest.fixture
    def recording(self, monkeypatch):
        """
        Replace the C extension the windows cmdline() calls

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of pytest

        Returns:
            callable: Installs an answer and returns the list of recorded calls
        """
        def install(answer):
            calls = []

            def proc_cmdline(pid, use_peb):
                calls.append((pid, use_peb))
                if isinstance(answer, Exception):
                    raise answer
                return answer

            monkeypatch.setattr(cmd_module, 'cext', SimpleNamespace(proc_cmdline=proc_cmdline))
            return calls

        return install

    def test_reads_the_peb(self, recording):
        calls = recording(['C:/Windows/System32/notepad.exe'])
        assert get_cmdline(1234) == ['C:/Windows/System32/notepad.exe']
        assert calls == [(1234, True)]

    @pytest.mark.parametrize('error', [
        # What the C extension raises for a process of another user
        OSError(13, 'Access is denied'),
        # What a psutil style wrapper around it raises
        psutil.AccessDenied(1234),
    ])
    def test_a_process_of_another_user_is_dropped_without_a_retry(self, recording, error):
        """The missing use_peb=False call is the documented gap, not a bug"""
        calls = recording(error)
        assert get_cmdline(1234) == []
        assert calls == [(1234, True)]

    def test_a_partial_copy_is_not_retried_inside_cmdline(self, recording):
        """The retry belongs to process_iter(), cmdline() reads once"""
        calls = recording(FakeWindowsError(ERROR_PARTIAL_COPY))
        assert get_cmdline(1234) == []
        assert calls == [(1234, True)]
