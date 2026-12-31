"""
The teardown of a connection: what a disconnect ends and what it releases.

The socket is half closed, the dispatch thread ends on the answer of the device,
and the descriptor is closed only after that thread is gone.
"""

import socket
import threading
import time

import pytest

import alasio.adb.protocol.tcp_protocol as tcp_protocol
from alasio.adb.protocol.const import AdbConnectionClosed
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd

pytestmark = [
    pytest.mark.parallel,
]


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


class TestDisconnect:
    """The life of a connection"""

    def test_shell_after_disconnect(self):
        """A call on a closed connection says so"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            client.disconnect()

            with pytest.raises(AdbConnectionClosed) as e:
                client.open_stream('shell:x')

        assert 'Not connected' in str(e.value)

    def test_disconnect_twice(self):
        """A second disconnect is a no-op"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            client.disconnect()
            client.disconnect()

        assert client._sock is None

    def test_connect_twice_opens_one_connection(self):
        """A connected client does not reconnect"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            client.connect()
            try:
                assert adbd.connections == 1
            finally:
                client.disconnect()

    def test_disconnect_releases_the_open_streams(self):
        """The streams of a closed connection are dropped and their ids freed"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            stream = client.open_stream('shell:cat')
            client.disconnect()

        assert client._stream_dict == {}
        # a stream of a dead connection keeps its id out of the new one
        assert client._stream_id_next > stream.local_id

    def test_disconnect_wakes_the_receive_thread(self):
        """The thread that reads the socket ends with the connection"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            thread = client._recv_thread
            client.disconnect()

            assert thread is not None
            # disconnect() waits for the thread itself, the connection is not
            # released while a thread still reads its socket
            assert thread.is_alive() is False

    def test_a_disconnect_ends_the_connection_with_a_fin(self):
        """The device reads the end of the connection as an end of file

        A close that still holds unread data in the receive buffer sends a RST
        instead, which a device does not read as a connection that ended.
        """
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            client.disconnect()

            # the end is recorded by the thread of the device, just after the
            # close that woke the client
            assert adbd.wait_for(lambda: adbd.connection_ends == ['eof'])
            assert adbd.violations == []

    def test_a_disconnect_wakes_a_reader(self):
        """A reader of a dropped connection does not wait for its timeout

        A stream of a connection that is gone can never be closed by the
        device, so a read that waits for the close would wait the whole timeout
        of the call, 20s by default.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            stream = client.open_stream('shell:cat')
            errors = []

            def read():
                try:
                    stream.recv_until_close(timeout=20)
                except Exception as e:
                    errors.append(e)

            thread = threading.Thread(target=read, daemon=True)
            thread.start()
            start = time.perf_counter()
            client.disconnect()
            thread.join(timeout=5)
            elapsed = time.perf_counter() - start

        assert thread.is_alive() is False
        assert len(errors) == 1
        assert isinstance(errors[0], AdbConnectionClosed)
        assert 'Connection lost' in str(errors[0])
        assert elapsed < 2

    def test_a_disconnect_interrupts_an_open(self):
        """An open that waits for a silent device ends when the link does"""
        with FakeAdbd() as adbd:
            adbd.open_fault = 'silent'
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            errors = []

            def run():
                try:
                    client.open_stream('shell:never')
                except Exception as e:
                    errors.append(e)

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            adbd.wait_for(lambda: adbd.opens == ['shell:never'])
            client.disconnect()
            thread.join(timeout=5)

        assert thread.is_alive() is False
        assert len(errors) == 1
        assert isinstance(errors[0], AdbConnectionClosed)
        assert 'while opening' in str(errors[0])

    @pytest.mark.manual_connection_logs
    def test_a_dropped_connection_wakes_a_reader(self):
        """A device that resets the link ends the reads of its streams"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            with logger.mock_capture_writer() as capture:
                client.connect()
                stream = client.open_stream('shell:cat')
                errors = []

                def read():
                    try:
                        stream.recv_until_close(timeout=20)
                    except Exception as e:
                        errors.append(e)

                thread = threading.Thread(target=read, daemon=True)
                thread.start()
                dispatch = client._recv_thread
                start = time.perf_counter()
                adbd.drop_connections()
                thread.join(timeout=5)
                # the warning of the broken connection is logged by the dispatch
                # thread on its way out: the capture ends only after it is gone
                dispatch.join(timeout=5)
                elapsed = time.perf_counter() - start

            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
""")
        assert thread.is_alive() is False
        assert len(errors) == 1
        assert isinstance(errors[0], AdbConnectionClosed)
        assert elapsed < 3

    @pytest.mark.manual_connection_logs
    def test_a_connection_the_device_dropped_is_rebuilt(self):
        """A device that restarts does not leave the client dead forever"""
        with FakeAdbd() as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            client.timeout = 0.3
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    adbd.drop_connections()
                    assert adbd.wait_for(lambda: client._broken)

                    # the first call fails, a connection that is known to be dead is
                    # not used for a request that would only time out
                    with pytest.raises(AdbConnectionClosed):
                        client.open_stream('shell:x')

                    # connect() rebuilds the connection, the next call works
                    client.connect()
                    assert adbd.wait_for(lambda: adbd.connections == 2)
                    with client.open_stream('shell:x') as stream:
                        assert stream.recv_until_close(timeout=5) == b''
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


class _HalfCloseSocket:
    """A socket whose half close ends the reader, the way a device answers a FIN"""

    def __init__(self, reader_ended, answer=True, end_on_read=False):
        """
        Args:
            reader_ended (threading.Event): Set when the reader of the socket ends
            answer (bool): True to end the reader on the half close, False to
                stand for a device that never answers
            end_on_read (bool): True to end the reader when the read direction
                is shut down, the fallback of a device that never answers.
                Defaults to False
        """
        self.calls = []
        self._reader_ended = reader_ended
        self._answer = answer
        self._end_on_read = end_on_read

    def shutdown(self, how):
        self.calls.append(('shutdown', how))
        if self._answer and how == socket.SHUT_WR:
            self._reader_ended.set()
        if self._end_on_read and how == socket.SHUT_RDWR:
            self._reader_ended.set()

    def close(self):
        # the flag tells whether the reader ended before the descriptor did
        self.calls.append(('close', self._reader_ended.is_set()))


class _ClosedSocket:
    """A socket the peer already closed"""

    def __init__(self):
        self.calls = []

    def shutdown(self, how):
        self.calls.append(('shutdown', how))
        raise OSError(9, 'Bad file descriptor')

    def close(self):
        self.calls.append(('close',))


class TestGracefulClose:
    """The socket is half closed, the reader ends, then the socket is closed"""

    @staticmethod
    def reader(ended):
        """
        Start a thread that stands for the dispatch thread of a connection.

        Args:
            ended (threading.Event): Event the thread waits on

        Returns:
            threading.Thread: The started thread
        """
        thread = threading.Thread(target=ended.wait, daemon=True)
        thread.start()
        return thread

    def test_the_half_close_comes_before_the_join(self):
        """The FIN goes out first, the descriptor is closed after the reader

        `SHUT_WR` leaves the receive direction open: the FIN of the device is
        what wakes the reader, and closing the read side here may drop it. The
        read direction is taken down after the join and before the close: the
        reader can end with the last bytes of the device still unread, and a
        close that holds unread data sends a RST the device reads as a broken
        connection instead of its end.
        """
        reader_ended = threading.Event()
        sock = _HalfCloseSocket(reader_ended)

        AdbProtocolTCP._graceful_close(sock, self.reader(reader_ended))

        assert sock.calls == [
            ('shutdown', socket.SHUT_WR),
            ('shutdown', socket.SHUT_RDWR),
            ('close', True),
        ]

    @pytest.mark.manual_connection_logs
    def test_a_device_that_does_not_answer_is_given_the_timeout(self, monkeypatch):
        """A reader that does not end is waited for at most the join timeout"""
        monkeypatch.setattr(tcp_protocol, 'DISCONNECT_JOIN_TIMEOUT', 0.1)
        reader_ended = threading.Event()
        sock = _HalfCloseSocket(reader_ended, answer=False)
        thread = self.reader(reader_ended)

        start = time.perf_counter()
        with logger.mock_capture_writer() as capture:
            AdbProtocolTCP._graceful_close(sock, thread)
        elapsed = time.perf_counter() - start
        assert capture.concat() == (
            'WARNING | Dispatch thread did not end within 0.1s after the connection was closed\n')

        # join() may return a little before the timeout it was given, the
        # resolution of the clock on Windows is 15.6ms
        assert elapsed >= 0.05
        # the descriptor is released even though the reader still waits, and
        # the read direction is taken down before the close so the reader can
        # end on a device that never answers
        assert sock.calls == [
            ('shutdown', socket.SHUT_WR),
            ('shutdown', socket.SHUT_RDWR),
            ('close', False),
        ]

        reader_ended.set()
        thread.join(timeout=1)

    def test_the_read_direction_is_taken_down_when_the_reader_does_not_end(self, monkeypatch):
        """A device that never answers does not leave the reader in the socket

        A close of another thread does not end a read that already waits on the
        descriptor on every platform, so the read direction is shut down before
        the close. The shutdown ends the reader, and the call joins it once more
        before it returns.
        """
        monkeypatch.setattr(tcp_protocol, 'DISCONNECT_JOIN_TIMEOUT', 0.1)
        reader_ended = threading.Event()
        sock = _HalfCloseSocket(reader_ended, answer=False, end_on_read=True)
        thread = self.reader(reader_ended)

        AdbProtocolTCP._graceful_close(sock, thread)

        assert sock.calls == [
            ('shutdown', socket.SHUT_WR),
            ('shutdown', socket.SHUT_RDWR),
            ('close', True),
        ]
        # the forced shutdown ended the reader and the call waited for it
        assert thread.is_alive() is False

    def test_a_reader_that_does_not_end_is_reported(self, monkeypatch):
        """A reader that outlives the closed descriptor does not go unnoticed"""
        monkeypatch.setattr(tcp_protocol, 'DISCONNECT_JOIN_TIMEOUT', 0.05)
        reader_ended = threading.Event()
        sock = _HalfCloseSocket(reader_ended, answer=False)
        thread = self.reader(reader_ended)

        with logger.mock_capture_writer() as capture:
            AdbProtocolTCP._graceful_close(sock, thread)

        assert capture.fd.any_contains('Dispatch thread did not end')

        reader_ended.set()
        thread.join(timeout=1)

    def test_a_socket_the_peer_already_closed_is_still_released(self):
        """A dead link ends with the close instead of an error"""
        sock = _ClosedSocket()

        AdbProtocolTCP._graceful_close(sock, None)

        assert sock.calls == [('shutdown', socket.SHUT_WR), ('shutdown', socket.SHUT_RDWR), ('close',)]


class TestDisconnectOfAHealthyDevice:
    """disconnect() ends on the FIN of the device, not on its join timeout

    The call half closes and then joins the reader, and the join only bounds a
    device that never answers. A device that answers ends the reader with its
    own FIN in milliseconds, and that FIN is the *only* thing that can end it:
    neither the shutdown() nor the close() of this side is delivered to a
    recv() that already blocks in another thread. So a call that returns is not
    the same as a call that ended well, and a suite that only measures the
    total time of the run can not tell a fast platform from a patient one.

    The bound itself is covered by `TestGracefulClose`, which uses a socket
    stand-in; the tests here run it against a real connection and a device that
    does answer, so a platform where the peer's FIN never arrives shows up as a
    failure of these instead of as minutes in the matrix.
    """

    def test_the_reader_ends_on_the_fin_of_the_device(self):
        """The call returns long before the bound, with the reader gone

        A healthy device answers the half close with its own FIN, so the join
        returns at once. Waiting for the bound would mean the peer never
        answered, which is what this asserts against.
        """
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            reader = client._recv_thread

            start = time.perf_counter()
            client.disconnect()
            elapsed = time.perf_counter() - start

        bound = tcp_protocol.DISCONNECT_JOIN_TIMEOUT
        assert elapsed < bound / 2, (
            f'the disconnect waited {elapsed:.3f}s of a bound of {bound}s: '
            'the device never answered the half close')
        assert reader is not None and not reader.is_alive(), 'the reader outlived the call'
        # the device read the FIN and ended its own side, which is an end of
        # stream and not a reset. It records that before the client can see the
        # last of it, so the wait is for the handshake to finish, not for time
        adbd.wait_for(lambda: adbd.connection_ends == ['eof'],
                      message=f'the device ended the connection with {adbd.connection_ends}')

    def test_the_descriptor_is_closed_after_the_reader_ended(self, monkeypatch):
        """A real connection: no close under a live reader, whatever the platform

        A close of another thread does not end a reader every platform wakes,
        and it frees the descriptor that reader still uses. The descriptor of a
        graceful close may only go once the thread is out.
        """
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            reader = client._recv_thread
            sock = client._sock
            closed_alive = []
            real_close = socket.socket.close

            def close(self):
                if self is sock and threading.current_thread() is not reader:
                    closed_alive.append(reader.is_alive())
                return real_close(self)

            monkeypatch.setattr(socket.socket, 'close', close)
            try:
                client.disconnect()
            finally:
                monkeypatch.undo()

        assert closed_alive == [False], 'the descriptor was closed under a live reader'

    def test_a_stream_that_is_still_open_does_not_delay_the_call(self):
        """A stream the device holds open is dropped, the teardown is unchanged

        The long lived owner is the usual caller: it disconnects with streams
        that a device never closed, and the streams must not turn the teardown
        into a wait for them.
        """
        reply = ShellReply(stdout=b'x' * 2000, close=False)
        with FakeAdbd(responder=lambda command, shell_v2: reply) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            reader = client._recv_thread
            client.open_stream('shell:x')

            start = time.perf_counter()
            client.disconnect()
            elapsed = time.perf_counter() - start

        bound = tcp_protocol.DISCONNECT_JOIN_TIMEOUT
        assert elapsed < bound / 2, (
            f'the disconnect waited {elapsed:.3f}s of a bound of {bound}s: '
            'the open stream held the teardown')
        assert not reader.is_alive(), 'the reader outlived the call'
        # the streams of a connection that is gone are released with it
        assert client._stream_dict == {}


class TestConnectionRelease:
    """A connection is released at a known point, not by the garbage collector

    The dispatch thread holds the client object for as long as the connection
    is open, so an unreferenced client is not collected and a `__del__` would
    never run for the connection a caller forgot. The `with` block is the
    release point, and a connection that died releases its descriptor itself.
    """

    def test_with_connects_and_disconnects(self):
        """The block runs on a live connection, the block end closes it"""
        with FakeAdbd() as adbd:
            with AdbProtocolTCP(port=adbd.port) as client:
                thread = client._recv_thread
                assert client._sock is not None
                assert client.features.shell_v2 is True
                assert thread is not None and thread.is_alive()

            assert client._sock is None
            assert client._recv_thread is None
            thread.join(timeout=5)
            assert not thread.is_alive()

    def test_with_releases_on_an_error(self):
        """An error in the block closes the connection and keeps propagating"""
        with FakeAdbd() as adbd:
            with pytest.raises(ValueError) as e:
                with AdbProtocolTCP(port=adbd.port) as client:
                    raise ValueError('of the block')

            assert str(e.value) == 'of the block'
            assert client._sock is None

    @pytest.mark.manual_connection_logs
    def test_a_broken_connection_releases_its_descriptor(self):
        """A connection the device dropped does not keep its socket open"""
        with FakeAdbd() as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            client.timeout = 0.3
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    sock = client._sock
                    assert sock.fileno() != -1

                    adbd.drop_connections()
                    adbd.wait_for(lambda: sock.fileno() == -1, message='the descriptor is still open')

                    # the object is kept for the error message and for a reconnect
                    assert client._sock is sock
                    assert client._broken is True
                    with pytest.raises(AdbConnectionClosed) as e:
                        client.open_stream('shell:x')
                    assert 'broken' in str(e.value)
                finally:
                    # a socket already closed is not an error of the disconnect
                    client.disconnect()
            assert_log_unordered(capture, f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""")

        assert client._sock is None


class TestDetachConnection:
    """A detached connection hands back the socket and the thread that reads it"""

    @staticmethod
    def waiting_reader():
        """
        Start a thread that stands for the dispatch thread of a connection.

        Returns:
            tuple: (thread, event) the thread waits on, set the event to end it
        """
        ended = threading.Event()
        thread = threading.Thread(target=ended.wait, daemon=True)
        thread.start()
        return thread, ended

    def test_a_reader_without_a_socket_is_not_forgotten(self):
        """A thread left without a socket still comes back to its caller

        The socket and the thread are cleared together, so a caller must not
        lose the thread when only the socket is missing: a thread that is
        cleared here can never be joined again.
        """
        protocol = AdbProtocolTCP()
        thread, ended = self.waiting_reader()
        protocol._recv_thread = thread

        with protocol._connect_lock:
            sock, detached = protocol._detach_connection()

        assert sock is None
        assert detached is thread
        assert protocol._sock is None
        assert protocol._recv_thread is None

        ended.set()
        thread.join(timeout=1)
        assert not thread.is_alive()

    @pytest.mark.manual_connection_logs
    def test_disconnect_releases_a_reader_without_a_socket(self, monkeypatch):
        """disconnect() is not a no-op while a reader of the object is alive"""
        monkeypatch.setattr(tcp_protocol, 'DISCONNECT_JOIN_TIMEOUT', 0.05)
        protocol = AdbProtocolTCP()
        thread, ended = self.waiting_reader()
        protocol._recv_thread = thread

        with logger.mock_capture_writer() as capture:
            protocol.disconnect()

        assert capture.concat() == f"""\
INFO | Disconnecting to {protocol.host}:{protocol.port}
WARNING | Dispatch thread did not end within 0.05s after the connection was closed
INFO | Disconnected to {protocol.host}:{protocol.port}
"""
        # the object holds no thread after the call, and a reader that outlived
        # the wait is reported instead of being dropped silently
        assert protocol._recv_thread is None

        ended.set()
        thread.join(timeout=1)
        assert not thread.is_alive()
