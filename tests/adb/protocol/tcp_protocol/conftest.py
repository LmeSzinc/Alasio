"""Fixtures of the tcp protocol tests: capture the complete log of connect and disconnect."""
import pytest

from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from alasio.logger import logger


def pytest_configure(config):
    """Register the marker of tests that capture connection logs themselves."""
    config.addinivalue_line(
        'markers', 'manual_connection_logs: the test captures connection logs itself')


def assert_connection_log(text, expected):
    """Assert the complete connection log, allowing the OS-specific CLSE warning."""
    lines = [line for line in text.splitlines()
             if not line.startswith('WARNING | Failed to answer the CLSE of stream ')]
    assert lines == expected.splitlines()


def capture_call(expected, action):
    """Run an action capturing its complete log and assert it."""
    with logger.mock_capture_writer() as capture:
        error = None
        try:
            result = action()
        except BaseException as e:  # noqa: BLE001 - asserted after the log
            error = e
    assert_connection_log(capture.concat(), expected)
    if error is not None:
        raise error
    return result


@pytest.fixture(autouse=True)
def capture_connection_logs(request, monkeypatch):
    """Capture the complete connection log of every connect() and disconnect() call."""
    if request.node.get_closest_marker('manual_connection_logs'):
        return
    original_connect = AdbProtocolTCP.connect
    original_disconnect = AdbProtocolTCP.disconnect

    def connect(self):
        addr = f'{self.host}:{self.port}'
        will_log = not (self._sock is not None and not self._broken)
        connecting = f'INFO | Connecting to {addr}\n' if will_log else ''
        connected = f'INFO | Connected to {addr}\n' if will_log else ''
        with logger.mock_capture_writer() as capture:
            error = None
            try:
                result = original_connect(self)
            except BaseException as e:  # noqa: BLE001 - asserted after the log
                error = e
        expected = connecting if error is not None else connecting + connected
        assert_connection_log(capture.concat(), expected)
        if error is not None:
            raise error
        return result

    def disconnect(self):
        addr = f'{self.host}:{self.port}'
        will_log = not (self._sock is None and self._recv_thread is None)
        expected = (
            f'INFO | Disconnecting to {addr}\nINFO | Disconnected to {addr}\n' if will_log else '')
        return capture_call(expected, lambda: original_disconnect(self))

    monkeypatch.setattr(AdbProtocolTCP, 'connect', connect)
    monkeypatch.setattr(AdbProtocolTCP, 'disconnect', disconnect)
