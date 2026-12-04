"""
Tests for the repair a worker runs beside its task.

The pass itself belongs to the repair domain; this module only owns the one
request a process makes and the wait a caller uses to observe it.
"""
import threading

import pytest

from alasio.config.repair.worker import WorkerRepair
from tests.config.repair.stubs import CONFIG_NAME, StubMod

pytestmark = [
    pytest.mark.parallel,
]


class TestWait:
    """Waiting for the pass is only for the callers that have to observe it"""

    def test_without_a_pass_there_is_nothing_to_wait_for(self):
        """A wait before the first request answers at once"""
        repair = WorkerRepair(StubMod({}), CONFIG_NAME)
        assert repair.wait() is True

    def test_a_running_pass_is_reported_until_it_ends(self, monkeypatch):
        """The wait answers False while the thread runs and True when it is gone"""
        entered = threading.Event()
        release = threading.Event()

        def run(self, rows):
            entered.set()
            assert release.wait(timeout=10)

        monkeypatch.setattr(WorkerRepair, '_repair', run)
        repair = WorkerRepair(StubMod({}), CONFIG_NAME)
        try:
            assert repair.request({}) is True
            assert entered.wait(timeout=10)
            assert repair.wait(timeout=0) is False
        finally:
            release.set()
        assert repair.wait(timeout=10) is True
