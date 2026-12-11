"""
Tests for the sweep a worker runs beside its task.

The pass itself belongs to the sweep domain; this module only owns the one
request a process makes and the wait a caller uses to observe it.
"""
import threading

import pytest

from alasio.config.sweep.worker import WorkerSweep
from tests.config.sweep.stubs import CONFIG_NAME, StubMod

pytestmark = [
    pytest.mark.parallel,
]


class TestWait:
    """Waiting for the pass is only for the callers that have to observe it"""

    def test_without_a_pass_there_is_nothing_to_wait_for(self):
        """A wait before the first request answers at once"""
        sweep = WorkerSweep(StubMod({}), CONFIG_NAME)
        assert sweep.wait() is True

    def test_a_running_pass_is_reported_until_it_ends(self, monkeypatch):
        """The wait answers False while the thread runs and True when it is gone"""
        entered = threading.Event()
        release = threading.Event()

        def run(self, rows):
            entered.set()
            assert release.wait(timeout=10)

        monkeypatch.setattr(WorkerSweep, '_sweep', run)
        sweep = WorkerSweep(StubMod({}), CONFIG_NAME)
        try:
            assert sweep.request({}) is True
            assert entered.wait(timeout=10)
            assert sweep.wait(timeout=0) is False
        finally:
            release.set()
        assert sweep.wait(timeout=10) is True
