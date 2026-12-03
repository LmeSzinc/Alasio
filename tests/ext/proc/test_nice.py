"""
Tests for alasio.ext.proc.nice.

The module reaches the priority functions of psutil directly, and the place
those functions live changed with psutil 7.1.2: the shared `_psutil_posix`
extension was removed and every platform extension grew proc_priority_get() /
proc_priority_set(). The functions are resolved at import time, so a wrong
resolution is an ImportError of the whole module, which is what the CI saw on
linux and macOS.

The tests cover three layers: the resolution answers of both psutil layouts, the
two setters decide the right value for the platform and report a refusal instead
of raising, and a real child process really is lowered by the platform binding.
"""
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
