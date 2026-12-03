"""
Tests of the warmup runtime, see alasio/backend/pyc_warm/runner.py.

The run itself is replaced by a stand-in: what a warmup compiles is the business
of alasio.deploy.pyc_warm, tested there. What is tested here is the protocol of
the child: the report it sends, the error it sends instead, and the pipe it
closes whatever happens.
"""
import msgspec
import pytest

from alasio.backend.pyc_warm import runner as runner_module

pytestmark = [
    pytest.mark.parallel,
]

# The report the stand-in run answers
REPORT = {'results': [], 'compiled': 2, 'failed': 0, 'stale': 2, 'seconds': 0.25}


class FakeConn:
    """
    The parent end of the pipe, as main() uses it.

    Attributes:
        sent (list[bytes]): The reports the run sent
        closed (bool): Whether the run closed it
    """

    def __init__(self):
        self.sent = []
        self.closed = False

    def send_bytes(self, data):
        """
        Args:
            data (bytes): The report being sent
        """
        self.sent.append(data)

    def close(self):
        """Close the connection."""
        self.closed = True


class FakeConnLost(FakeConn):
    """
    A pipe whose parent is gone: every send raises.
    """

    def send_bytes(self, data):
        """
        Args:
            data (bytes): Ignored

        Raises:
            EOFError: Always, the parent is gone
        """
        raise EOFError()


@pytest.fixture
def ran(monkeypatch):
    """
    Replace the run: main() must not compile anything in a test.

    Returns:
        list: The scopes main() warmed, one per call
    """
    scopes = []

    class FakeScope:
        def __repr__(self):
            return '<FakeScope>'

    class FakeReport:
        def to_dict(self):
            return REPORT

    def fake_warm(scope_obj, dry_run=False):
        scopes.append(scope_obj)
        return FakeReport()

    monkeypatch.setattr(runner_module, 'warm', fake_warm)
    monkeypatch.setattr(runner_module, 'Scope', FakeScope)
    return scopes


class TestMain:
    """
    Tests of main().
    """

    def test_sends_the_report(self, ran):
        """The report of the run is a msgpack dict on the pipe."""
        conn = FakeConn()
        runner_module.main(conn)

        assert len(ran) == 1
        assert conn.closed is True
        assert msgspec.msgpack.decode(conn.sent[0]) == REPORT

    def test_a_crashed_run_is_reported(self, monkeypatch, ran):
        """A run that raises answers an error rather than an exit code."""
        def raising(scope_obj, dry_run=False):
            raise RuntimeError('boom')

        monkeypatch.setattr(runner_module, 'warm', raising)
        conn = FakeConn()
        runner_module.main(conn)

        assert msgspec.msgpack.decode(conn.sent[0]) == {'error': 'RuntimeError: boom'}
        assert conn.closed is True

    def test_a_lost_parent_is_not_an_error(self, ran):
        """A backend that died during the run leaves nobody to report to."""
        conn = FakeConnLost()
        runner_module.main(conn)

        assert conn.closed is True
