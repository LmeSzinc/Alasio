"""
Tests for alasio.ext.proc.nice against real processes.

The binding is the one `psutil.Process.nice()` uses, so a value read here has to
be the value psutil reports for the same process, and a value written here has
to be visible to psutil as well.

Only children of this process are written to. Lowering a priority never needs a
privilege, restoring it does, so changing the priority of the process that runs
the suite would make the rest of the run depend on the order of the tests and
would not be undoable on a non-root posix account.
"""
import os
import subprocess
import sys

import psutil
import pytest

from alasio.ext.proc import nice

pytestmark = pytest.mark.parallel

# The value each setter asks for, see the constants of psutil
LOWER_PRIORITY = psutil.BELOW_NORMAL_PRIORITY_CLASS if psutil.WINDOWS else 10
LOWEST_PRIORITY = psutil.IDLE_PRIORITY_CLASS if psutil.WINDOWS else 19

# No such process exists on any platform, so every write to it has to fail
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


class TestNiceOfARealProcess:
    """The platform binding behind nice_get() / nice_set()."""

    def test_the_calling_process_matches_psutil(self):
        assert nice.nice_get(os.getpid()) == int(psutil.Process().nice())

    def test_a_child_process_really_is_lowered(self, child):
        """
        The child is ours, so both requests are granted on every platform

        Lowering the priority of a process never needs a privilege: only raising
        it again does, which is why the test lowers a child and lets it die
        instead of restoring the priority of the test process.
        """
        # The raw binding is the value psutil wraps, on windows it is the
        # priority class instead of the nice value
        assert nice.nice_get(child.pid) == int(psutil.Process(child.pid).nice())
        assert nice.set_lower_process_priority(child.pid) == (True, None)
        assert nice.nice_get(child.pid) == LOWER_PRIORITY
        assert int(psutil.Process(child.pid).nice()) == LOWER_PRIORITY
        assert nice.set_lowest_process_priority(child.pid) == (True, None)
        assert nice.nice_get(child.pid) == LOWEST_PRIORITY
        assert int(psutil.Process(child.pid).nice()) == LOWEST_PRIORITY

    @pytest.mark.skipif(not psutil.WINDOWS, reason='a priority class is a windows concept')
    def test_nice_get_answers_the_bare_priority_class(self):
        """psutil wraps the class in the Priority enum, this binding does not"""
        value = nice.nice_get(os.getpid())
        priority = psutil.Process().nice()
        assert type(value) is int
        assert value == priority
        # The documented deviation: equal by value, not the same object
        assert value is not priority


class TestSettersOfARealProcess:
    """The two convenience setters against a process that cannot be changed."""

    @pytest.mark.parametrize('setter', [nice.set_lower_process_priority, nice.set_lowest_process_priority])
    def test_a_missing_process_reports_the_error(self, setter):
        ok, error = setter(MISSING_PID)
        assert ok is False
        assert isinstance(error, Exception)
