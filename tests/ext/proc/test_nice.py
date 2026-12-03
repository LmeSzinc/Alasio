"""
Tests for alasio.ext.proc.nice.

The module reaches the priority functions of psutil directly, and the place
those functions live changed with psutil 7.1.2: the shared `_psutil_posix`
extension was removed and every platform extension grew proc_priority_get() /
proc_priority_set(). The functions are resolved at import time, so a wrong
resolution is an ImportError of the whole module, which is what the CI saw on
linux and macOS.

The tests cover four layers: the resolution answers of both psutil layouts, the
sunos branch reading psinfo for every process (driven by a fake platform, see
below), the two setters decide the right value for the platform and report a
refusal instead of raising, and a real child process really is lowered by the
platform binding.
"""
import importlib.util
import os
import subprocess
import sys
import types

import psutil
import pytest

from alasio.ext.proc import nice

pytestmark = pytest.mark.parallel

# The value each setter asks for, see the constants of psutil
LOWER_PRIORITY = psutil.BELOW_NORMAL_PRIORITY_CLASS if psutil.WINDOWS else 10
LOWEST_PRIORITY = psutil.IDLE_PRIORITY_CLASS if psutil.WINDOWS else 19


class TestLoadPriorityFunctions:
    """Tests for load_priority_functions()."""

    def test_takes_the_functions_of_the_platform_extension(self, monkeypatch):
        """psutil >= 7.1.2 keeps both functions in the platform extension"""
        # No such module on psutil >= 7.1.2, and a None entry makes the import
        # fail on the older releases that still ship it
        monkeypatch.setitem(sys.modules, 'psutil._psutil_posix', None)
        monkeypatch.setattr(psutil, '_psutil_posix', None, raising=False)
        cext = types.SimpleNamespace(
            proc_priority_get=object(),
            proc_priority_set=object(),
        )
        get, set_ = nice.load_priority_functions(cext)
        assert get is cext.proc_priority_get
        assert set_ is cext.proc_priority_set

    def test_prefers_the_shared_posix_extension(self, monkeypatch):
        """psutil <= 7.1.1 keeps both functions in _psutil_posix"""
        cext_posix = types.ModuleType('psutil._psutil_posix')
        cext_posix.getpriority = object()
        cext_posix.setpriority = object()
        monkeypatch.setitem(sys.modules, 'psutil._psutil_posix', cext_posix)
        monkeypatch.setattr(psutil, '_psutil_posix', cext_posix, raising=False)

        cext = types.SimpleNamespace(
            proc_priority_get=object(),
            proc_priority_set=object(),
        )
        get, set_ = nice.load_priority_functions(cext)
        assert get is cext_posix.getpriority
        assert set_ is cext_posix.setpriority

    @pytest.mark.skipif(not psutil.WINDOWS, reason='only windows binds its own extension')
    def test_windows_binds_the_platform_extension_directly(self):
        """Windows has both functions in _psutil_windows on every release"""
        import psutil._psutil_windows as cext
        assert nice.nice_get is cext.proc_priority_get
        assert nice.nice_set is cext.proc_priority_set


@pytest.fixture
def sunos_nice(monkeypatch):
    """
    Load a fresh copy of nice.py on the sunos branch

    The branch and the platform modules are picked at import time, so the module
    is executed again against a fake sunos platform instead of patching the
    functions it produced. Every other platform branch is closed, which is also
    what makes the fake layout decided by the test and not by the host.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs the fake platform and answers (module, calls, cext),
            where calls maps 'basic_info' / 'getpriority' / 'setpriority' to the
            list of requests made to the fake extension
    """
    def install(posix=None):
        """
        Args:
            posix (module): Fake `psutil._psutil_posix` to install, None to
                emulate psutil >= 7.1.2 which removed that extension

        Returns:
            "tuple[module, dict, types.SimpleNamespace]": The loaded module,
                the recorded calls and the fake platform extension
        """
        calls = {'basic_info': [], 'getpriority': [], 'setpriority': []}

        def proc_basic_info(pid, procfs_path):
            calls['basic_info'].append((pid, procfs_path))
            info = [0] * 12
            info[4] = 5
            return info

        cext = types.SimpleNamespace(
            proc_priority_get=lambda pid: calls['getpriority'].append(pid) or 0,
            proc_priority_set=lambda pid, value: calls['setpriority'].append((pid, value)),
            proc_basic_info=proc_basic_info,
        )
        for name in ('WINDOWS', 'LINUX', 'MACOS', 'BSD', 'AIX'):
            monkeypatch.setattr(psutil, name, False)
        monkeypatch.setattr(psutil, 'SUNOS', True)
        # get_procfs_path() answers the PROCFS_PATH of psutil
        monkeypatch.setattr(psutil, 'PROCFS_PATH', '/proc', raising=False)
        # The branch imports these modules, neither of them exists on the host
        monkeypatch.setitem(sys.modules, 'psutil._psutil_sunos', cext)
        monkeypatch.setattr(psutil, '_psutil_sunos', cext, raising=False)
        pssunos = types.ModuleType('psutil._pssunos')
        pssunos.proc_info_map = {'nice': 4}
        monkeypatch.setitem(sys.modules, 'psutil._pssunos', pssunos)
        monkeypatch.setattr(psutil, '_pssunos', pssunos, raising=False)
        if posix is None:
            # A None entry makes the import ask the platform extension instead
            monkeypatch.setitem(sys.modules, 'psutil._psutil_posix', None)
            monkeypatch.setattr(psutil, '_psutil_posix', None, raising=False)
        else:
            monkeypatch.setitem(sys.modules, 'psutil._psutil_posix', posix)
            monkeypatch.setattr(psutil, '_psutil_posix', posix, raising=False)
        spec = importlib.util.spec_from_file_location('alasio.ext.proc.nice_sunos', nice.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, calls, cext

    return install


class TestNiceOnSunos:
    """The sunos branch, driven by a fake platform on every platform."""

    def test_reads_psinfo_for_every_process(self, sunos_nice):
        """getpriority(3) misses realtime processes, psinfo is the only source"""
        module, calls, _ = sunos_nice()
        assert module.nice_get(2) == 5
        assert module.nice_get(1234) == 5
        assert calls['basic_info'] == [(2, '/proc'), (1234, '/proc')]
        assert calls['getpriority'] == []

    def test_uses_the_shared_posix_extension_when_psutil_still_has_it(self, sunos_nice):
        """psutil <= 7.1.1 answers the writer from _psutil_posix"""
        posix_calls = []
        posix = types.ModuleType('psutil._psutil_posix')
        posix.getpriority = lambda pid: 0
        posix.setpriority = lambda pid, value: posix_calls.append((pid, value))
        module, calls, _ = sunos_nice(posix=posix)
        module.nice_set(1234, 10)
        assert posix_calls == [(1234, 10)]
        assert calls['setpriority'] == []

    def test_refuses_to_set_the_priority_of_pid_2_and_3(self, sunos_nice):
        """setpriority(3) answers ESRCH for these pids, no matter what"""
        module, calls, _ = sunos_nice()
        for pid in (2, 3):
            with pytest.raises(psutil.AccessDenied):
                module.nice_set(pid, 10)
        assert calls['setpriority'] == []

    def test_sets_the_priority_of_other_processes(self, sunos_nice):
        module, calls, _ = sunos_nice()
        module.nice_set(1234, 10)
        assert calls['setpriority'] == [(1234, 10)]


class TestSetLowerProcessPriority:
    """Tests for set_lower_process_priority()."""

    def test_defaults_to_the_calling_process(self, monkeypatch):
        calls = []
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        assert nice.set_lower_process_priority() == (True, None)
        assert calls == [(os.getpid(), LOWER_PRIORITY)]

    def test_uses_the_given_pid(self, monkeypatch):
        calls = []
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        assert nice.set_lower_process_priority(1234) == (True, None)
        assert calls == [(1234, LOWER_PRIORITY)]

    def test_reports_a_refusal_instead_of_raising(self, monkeypatch):
        error = PermissionError(13, 'Permission denied')

        def nice_set(pid, value):
            raise error

        monkeypatch.setattr(nice, 'nice_set', nice_set)
        assert nice.set_lower_process_priority(1234) == (False, error)


class TestSetLowestProcessPriority:
    """Tests for set_lowest_process_priority()."""

    def test_defaults_to_the_calling_process(self, monkeypatch):
        calls = []
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        assert nice.set_lowest_process_priority() == (True, None)
        assert calls == [(os.getpid(), LOWEST_PRIORITY)]

    def test_uses_the_given_pid(self, monkeypatch):
        calls = []
        monkeypatch.setattr(nice, 'nice_set', lambda pid, value: calls.append((pid, value)))
        assert nice.set_lowest_process_priority(1234) == (True, None)
        assert calls == [(1234, LOWEST_PRIORITY)]

    def test_reports_a_refusal_instead_of_raising(self, monkeypatch):
        error = PermissionError(13, 'Permission denied')

        def nice_set(pid, value):
            raise error

        monkeypatch.setattr(nice, 'nice_set', nice_set)
        assert nice.set_lowest_process_priority(1234) == (False, error)


class TestPriorityOfARealProcess:
    """The platform binding behind nice_get() / nice_set()."""

    def test_a_child_process_really_is_lowered(self):
        """
        The child is ours, so both requests are granted on every platform

        Lowering the priority of a process never needs a privilege: only raising
        it again does, which is why the test lowers a child and lets it die
        instead of restoring the priority of the test process.
        """
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            # The raw binding is the value psutil wraps, on windows it is the
            # priority class instead of the nice value
            assert nice.nice_get(child.pid) == int(psutil.Process(child.pid).nice())
            assert nice.set_lower_process_priority(child.pid) == (True, None)
            assert nice.nice_get(child.pid) == LOWER_PRIORITY
            assert int(psutil.Process(child.pid).nice()) == LOWER_PRIORITY
            assert nice.set_lowest_process_priority(child.pid) == (True, None)
            assert nice.nice_get(child.pid) == LOWEST_PRIORITY
            assert int(psutil.Process(child.pid).nice()) == LOWEST_PRIORITY
        finally:
            child.kill()
            child.wait()

    @pytest.mark.skipif(not psutil.WINDOWS, reason='a priority class is a windows concept')
    def test_nice_get_answers_the_bare_priority_class(self):
        """psutil wraps the class in the Priority enum, this binding does not"""
        value = nice.nice_get(os.getpid())
        priority = psutil.Process().nice()
        assert type(value) is int
        assert value == priority
        # The documented deviation: equal by value, not the same object
        assert value is not priority
