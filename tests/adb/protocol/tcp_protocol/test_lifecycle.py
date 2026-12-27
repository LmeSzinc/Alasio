"""
A client owned for a long time: an unanswered OPEN, a dropped link, a reconnect.

A game script owns one client for the life of a worker and runs a command when
it needs one. The client supports that shape with connect(), disconnect() and
is_connected, and these tests pin how it behaves when the link dies.
"""

import threading
import time

import pytest

from alasio.adb.protocol.const import ADB_OPEN_TIMEOUT_LIMIT, AdbConnectionClosed, AdbConnectionTimeout, AdbStreamClosed
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd
from tests.adb.protocol.tcp_protocol.helpers import _NullSock, make_stream

pytestmark = [
    pytest.mark.parallel,
]

# Seconds the device is given to answer the one OPEN the client has to time out
# on. It bounds that wait of the client and nothing else: a handshake is a full
# connect through the accept and serve threads of the device, and a runner that
# runs a pool of test processes schedules those tens of milliseconds late, so a
# handshake bounded by this value fails before the device ever answers it
OPEN_TIMEOUT = 0.3
# Timeout a client ships with, the handshake of a connection is given all of it
CLIENT_TIMEOUT = AdbProtocolTCP().timeout


def normalize_broken_line(line):
    """Normalize the OS-specific reason of a broken connection warning."""
    marker = ' is broken, receiving ended: '
    if marker in line:
        return line.split(marker, 1)[0] + marker
    return line


def assert_log_unordered(capture, expected):
    """Assert the complete set of captured lines regardless of order."""
    # the warning of a CLSE that could not be answered depends on the OS: the
    # device may close the socket before the answer is written
    actual = [normalize_broken_line(line) for line in capture.concat().splitlines()
              if not line.startswith('WARNING | Failed to answer the CLSE of stream ')]
    wanted = [normalize_broken_line(line) for line in expected.splitlines()]
    assert sorted(actual) == sorted(wanted)


class TestUnansweredOpen:
    """A device that answers the handshake but leaves OPENs unanswered

    Such a peer is not a slow adbd: opening a service is a local operation of
    the device and is answered in milliseconds. Without a limit the connection
    stays "healthy" for as long as the caller keeps the object, every command
    pays the whole timeout, and the reconnect logic of the caller, which looks
    at `is_connected`, never runs.
    """

    @staticmethod
    def connected(client):
        """
        Connect with the timeout the client ships with, then shorten the wait
        for an OPEN of the same client

        Args:
            client (AdbProtocolTCP): Client to connect

        Returns:
            AdbProtocolTCP: The same client, connected
        """
        client.timeout = CLIENT_TIMEOUT
        client.connect()
        client.timeout = OPEN_TIMEOUT
        return client

    def test_an_unanswered_open_keeps_the_connection(self):
        """One timeout is not enough to drop a device that may be busy"""
        with FakeAdbd() as adbd:
            adbd.open_fault = 'silent'
            client = self.connected(AdbProtocolTCP(port=adbd.port))
            try:
                with pytest.raises(AdbConnectionTimeout):
                    client.open_stream('shell:x')
                assert client.is_connected is True
                assert client._open_timeouts == 1
            finally:
                client.disconnect()

    @pytest.mark.manual_connection_logs
    def test_the_connection_is_dropped_after_the_limit(self):
        """The timeout of the last OPEN drops the connection, connect() rebuilds it"""
        with FakeAdbd() as adbd:
            port = adbd.port
            adbd.open_fault = 'silent'
            client = AdbProtocolTCP(port=port)
            with logger.mock_capture_writer() as capture:
                self.connected(client)
                try:
                    for _ in range(ADB_OPEN_TIMEOUT_LIMIT - 1):
                        with pytest.raises(AdbConnectionTimeout):
                            client.open_stream('shell:x')
                        assert client.is_connected is True

                    with pytest.raises(AdbConnectionTimeout):
                        client.open_stream('shell:x')

                    # the peer is still there, the client is the one that gave up
                    assert client.is_connected is False
                    assert client._sock is None
                    with pytest.raises(AdbConnectionClosed) as e:
                        client.open_stream('shell:x')
                    assert 'Not connected' in str(e.value)

                    # a device that answers again is served by a new connection
                    adbd.open_fault = ''
                    self.connected(client)
                    assert client.is_connected is True
                    assert client._open_timeouts == 0
                    with client.open_stream('shell:x') as stream:
                        assert stream.recv_until_close(timeout=5) == b''
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Dropped the connection to 127.0.0.1:{port}: 3 OPENs in a row timed out, call connect() to rebuild it
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

        assert adbd.connections == 2
        assert adbd.violations == []

    def test_an_answered_open_resets_the_count(self):
        """A peer that answers an OPEN is alive, the next timeout starts over"""
        with FakeAdbd() as adbd:
            adbd.open_fault = 'silent'
            client = self.connected(AdbProtocolTCP(port=adbd.port))
            try:
                for _ in range(ADB_OPEN_TIMEOUT_LIMIT - 1):
                    with pytest.raises(AdbConnectionTimeout):
                        client.open_stream('shell:x')

                adbd.open_fault = ''
                with client.open_stream('shell:x') as stream:
                    assert stream.recv_until_close(timeout=5) == b''
                assert client._open_timeouts == 0

                adbd.open_fault = 'silent'
                for _ in range(ADB_OPEN_TIMEOUT_LIMIT - 1):
                    with pytest.raises(AdbConnectionTimeout):
                        client.open_stream('shell:x')
                assert client.is_connected is True
            finally:
                client.disconnect()

    def test_a_refused_service_resets_the_count(self):
        """A CLSE is an answer: the device read the OPEN and refused it"""
        with FakeAdbd(refuse=lambda service: True) as adbd:
            adbd.open_fault = 'silent'
            client = self.connected(AdbProtocolTCP(port=adbd.port))
            try:
                with pytest.raises(AdbConnectionTimeout):
                    client.open_stream('shell:x')
                assert client._open_timeouts == 1

                adbd.open_fault = ''
                with pytest.raises(AdbStreamClosed):
                    client.open_stream('shell:x')
                assert client._open_timeouts == 0
                assert client.is_connected is True
            finally:
                client.disconnect()


class TestConnectionLifecycle:
    """A client owned for a long time: ensure, retry, release

    A game script owns one client for the life of a worker and runs a command
    when it needs one; it has no place for a `with` block around the business
    code. The client supports that shape with three calls: connect() is the
    ensure step, disconnect() then connect() is the retry step of a call that
    lost the link, and disconnect() is the release at the end of the worker.
    """

    @staticmethod
    def retrying_command(client, service, tries=3):
        """
        Run one command the way a device module does.

        Args:
            client (AdbProtocolTCP): Client owned by the caller
            service (str): Service name to open
            tries (int): Attempts before the error is given to the caller

        Returns:
            bytes: Everything the stream received
        """
        for attempt in range(tries):
            try:
                # free on a healthy connection, rebuilds a dead one
                client.connect()
                with client.open_stream(service) as stream:
                    return stream.recv_until_close(timeout=5)
            except (AdbConnectionClosed, AdbConnectionTimeout):
                if attempt + 1 == tries:
                    raise
                client.disconnect()
                client.connect()

    def test_is_connected_follows_the_socket(self):
        """The flag a retry loop reads before a call"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            assert client.is_connected is False

            client.connect()
            assert client.is_connected is True

            client.disconnect()
            assert client.is_connected is False

    @pytest.mark.manual_connection_logs
    def test_is_connected_after_the_device_dropped_the_link(self):
        """A link the device dropped is not a connection"""
        with FakeAdbd() as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    adbd.drop_connections()
                    assert adbd.wait_for(lambda: not client.is_connected, message='still connected')
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

    def test_disconnect_then_connect_replaces_the_connection(self):
        """The two calls a retry loop makes open a second connection"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'again\n')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                first_sock = client._sock
                first_thread = client._recv_thread

                client.disconnect()
                client.connect()

                assert client.is_connected is True
                assert client._sock is not first_sock
                assert client._recv_thread is not first_thread
                first_thread.join(timeout=5)
                assert not first_thread.is_alive()
                assert adbd.connections == 2
                with client.open_stream('shell:echo again') as stream:
                    assert stream.recv_until_close(timeout=5) == b'again\n'
            finally:
                client.disconnect()

    @pytest.mark.manual_connection_logs
    def test_connect_after_the_device_restarted(self):
        """The ensure step brings a client whose link died back to a device"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'back\n')) as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    adbd.drop_connections()
                    adbd.wait_for(lambda: not client.is_connected, message='still connected')

                    client.connect()

                    assert client.is_connected is True
                    with client.open_stream('shell:echo back') as stream:
                        assert stream.recv_until_close(timeout=5) == b'back\n'
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

    def test_a_new_connection_does_not_rewind_the_stream_ids(self):
        """A message of the old connection can not reach a stream of the new one"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with client.open_stream('shell:echo hi') as stream:
                    used = stream.local_id

                client.disconnect()
                client.connect()

                with client.open_stream('shell:echo hi') as stream:
                    assert stream.local_id > used
            finally:
                client.disconnect()

    @pytest.mark.manual_connection_logs
    def test_concurrent_connect_opens_one_connection(self):
        """Many callers of the ensure step share the one connection"""
        with FakeAdbd() as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            start = threading.Event()
            errors = []

            def connect():
                start.wait()
                try:
                    client.connect()
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=connect, daemon=True) for _ in range(8)]
            with logger.mock_capture_writer() as capture:
                for thread in threads:
                    thread.start()
                start.set()
                for thread in threads:
                    thread.join(timeout=10)
                try:
                    assert errors == []
                    assert adbd.connections == 1
                    assert client.is_connected is True
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

    @pytest.mark.manual_connection_logs
    def test_the_owner_pattern_survives_a_dropped_link(self):
        """The ensure step repairs the link before the command is sent"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'ok\n')) as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    assert self.retrying_command(client, 'shell:echo 1') == b'ok\n'

                    adbd.drop_connections()
                    adbd.wait_for(lambda: not client.is_connected, message='still connected')

                    # the caller never sees the failure of the link
                    assert self.retrying_command(client, 'shell:echo 2') == b'ok\n'
                    assert adbd.connections == 2
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

    @pytest.mark.manual_connection_logs
    def test_the_owner_pattern_retries_after_a_lost_link(self):
        """A command that lost the link midway is repeated on a new one

        A device that restarts while an OPEN waits is the case the retry step
        exists for: the ensure step was already done, and only the call itself
        can report that the link died.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'hi\n')) as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            results, errors = [], []

            def run():
                try:
                    results.append(self.retrying_command(client, 'shell:echo hi'))
                except Exception as e:
                    errors.append(e)

            with logger.mock_capture_writer() as capture:
                client.connect()
                adbd.open_fault = 'silent'
                thread = threading.Thread(target=run, daemon=True)
                thread.start()
                try:
                    adbd.wait_for(lambda: adbd.opens == ['shell:echo hi'])
                    adbd.open_fault = ''
                    adbd.drop_connections()
                    thread.join(timeout=10)

                    assert thread.is_alive() is False
                    assert errors == []
                    assert results == [b'hi\n']
                    assert adbd.connections == 2
                finally:
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")


class TestLogging:
    """The lines the transport writes, read with the logger capture

    The dispatch thread writes as well, so a line produced by it is awaited in
    the capture rather than checked after a sleep.
    """

    @staticmethod
    def wait_for_line(capture, text, timeout=5):
        """
        Wait until a line appears in the capture

        Args:
            capture (CaptureWriter): Writer of `logger.mock_capture_writer()`
            text (str): Line or part of a line to wait for
            timeout (float): Seconds to wait. Defaults to 5.

        Returns:
            str: The whole captured text
        """
        timeout = time.monotonic() + timeout
        while time.monotonic() < timeout:
            text_now = capture.concat()
            if text in text_now:
                return text_now
            time.sleep(0.01)
        raise AssertionError(f'{text!r} was not logged, the capture holds {capture.concat()!r}')

    def test_the_lines_of_a_connection(self):
        """A connect and a disconnect write one line each, in order"""
        with FakeAdbd() as adbd:
            addr = f'127.0.0.1:{adbd.port}'
            client = AdbProtocolTCP(port=adbd.port)
            with logger.mock_capture_writer() as capture:
                client.connect()
                client.disconnect()

        assert capture.concat() == f"""\
INFO | Connecting to {addr}
INFO | Connected to {addr}
INFO | Disconnecting to {addr}
INFO | Disconnected to {addr}
"""

    def test_a_second_connect_writes_nothing(self):
        """The ensure step of a healthy connection is silent"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with logger.mock_capture_writer() as capture:
                    client.connect()

                assert capture.concat() == ''
            finally:
                client.disconnect()

    def test_a_second_disconnect_writes_nothing(self):
        """Releasing a released client is silent"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            client.disconnect()

            with logger.mock_capture_writer() as capture:
                client.disconnect()

            assert capture.concat() == ''

    def test_the_line_of_a_broken_connection(self):
        """The dispatch thread names the address and the reason of the end"""
        with FakeAdbd() as adbd:
            addr = f'127.0.0.1:{adbd.port}'
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with logger.mock_capture_writer() as capture:
                    adbd.drop_connections()
                    text = self.wait_for_line(capture, 'is broken')

                # the thread was waiting for the header of the next message
                prefix = f'WARNING | Connection to {addr} is broken, receiving ended: AdbConnectionClosed: '
                assert text.startswith(prefix)
                assert 'receiving header' in text[len(prefix):]
                assert text.count('\n') == 1
            finally:
                client.disconnect()

    def test_the_line_of_a_stream_closed_without_a_remote_id(self):
        """A stream the device never opened says why it is not closable"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        stream = make_stream(state='opening')

        with logger.mock_capture_writer() as capture:
            protocol.close_stream(stream)

        assert capture.concat() == f'WARNING | Cannot close stream without remote_id: {stream}\n'
