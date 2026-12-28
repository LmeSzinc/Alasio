"""
The bytes of one message of the transport: the header, the checksum, what a
device may send back and how a read of a message is bounded.
"""

import socket
import threading
import time

import pytest

from alasio.adb.protocol.const import (
    CLSE, OKAY, OPEN, WRTE, AdbConnectionClosed, AdbConnectionTimeout, AdbMessageInvalid
)
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd
from tests.adb.protocol.tcp_protocol.helpers import (
    BrokenSock, _NullSock, buffered, decode_message, drip_bytes, make_stream, packed
)

pytestmark = [
    pytest.mark.parallel,
]


class TestMessageFormat:
    """The bytes the client writes follow the transport"""

    def test_message_header(self):
        """The six fields of the header, the checksum and the magic included"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()

        protocol.message_send(sock, OPEN, 7, 8, b'abc')

        command, arg0, arg1, length, checksum, magic, data = decode_message(sock.sent[0])
        assert (command, arg0, arg1, length) == (OPEN, 7, 8, 3)
        assert data == b'abc'
        assert checksum == sum(b'abc')
        assert magic == int.from_bytes(OPEN, 'little') ^ 0xFFFFFFFF

    def test_checksum_of_a_binary_payload(self):
        """The checksum is a sum masked to 32 bits, high bytes do not sign it"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        payload = b'\xff' * 1000

        protocol.message_send(sock, WRTE, 1, 2, payload)

        assert decode_message(sock.sent[0])[4] == (1000 * 0xFF) & 0xFFFFFFFF


class TestMessageRecvValidation:
    """A message of the device that is not valid"""

    def test_bad_magic_of_the_banner(self):
        """A banner with a wrong magic is refused at the handshake"""
        with FakeAdbd() as adbd:
            adbd.fault_on_reply = 'bad_magic'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbMessageInvalid) as e:
                client.connect()

        assert 'Magic' in str(e.value)
        assert client._sock is None

    def test_bad_checksum_of_the_banner(self):
        """A banner with a wrong checksum is refused at the handshake"""
        with FakeAdbd() as adbd:
            adbd.fault_on_reply = 'bad_checksum'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbMessageInvalid) as e:
                client.connect()

        assert 'Checksum' in str(e.value)

    def test_an_impossible_payload_length(self):
        """A header that claims 4GB is refused instead of waited for"""
        with FakeAdbd() as adbd:
            adbd.fault_on_reply = 'oversize_length'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            start = time.perf_counter()
            with pytest.raises(AdbMessageInvalid) as e:
                client.connect()
            elapsed = time.perf_counter() - start

        assert 'Payload length' in str(e.value)
        assert elapsed < 1

    def test_an_unknown_command(self):
        """A command outside the protocol is refused"""
        with FakeAdbd() as adbd:
            adbd.fault_on_reply = 'unknown_command'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbMessageInvalid) as e:
                client.connect()

        assert 'Invalid message' in str(e.value)

    def test_a_garbage_banner(self):
        """A peer that does not speak adb fails the handshake, not a read"""
        with FakeAdbd() as adbd:
            # six words of an unknown command, a full header of nonsense
            adbd.cnxn_reply = b'XXXX' * 6
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbMessageInvalid):
                client.connect()

    @pytest.mark.manual_connection_logs
    def test_an_invalid_message_ends_the_connection(self):
        """A bad message mid session drops the connection, it is not skipped

        The payload of a message that failed validation can not be trusted, the
        rest of the stream would be read as headers. The client must report the
        connection as broken instead of spinning on the same bytes, and the
        streams of it must end at once instead of waiting for their timeouts.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'x')) as adbd:
            port = adbd.port
            client = AdbProtocolTCP(port=port)
            client.timeout = 0.3
            with logger.mock_capture_writer() as capture:
                client.connect()
                try:
                    adbd.fault_on_reply = 'bad_magic'
                    with pytest.raises(AdbConnectionClosed):
                        client.open_stream('shell:x')
                    assert adbd.wait_for(lambda: client._broken)
                    with pytest.raises(AdbConnectionClosed) as e:
                        client.open_stream('shell:x')
                    assert 'broken' in str(e.value)
                finally:
                    client.disconnect()
        assert sorted(capture.concat().splitlines()) == sorted(f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbMessageInvalid: Magic not match, expect 2797515952, got 2797515953
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""".splitlines())

    def test_a_message_of_an_unknown_stream_is_dropped(self):
        """A stale message of a stream that ended does not kill the thread"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock

        protocol._dispatch_message(sock, WRTE, 1000, 42, b'stale')
        protocol._dispatch_message(sock, OKAY, 1000, 42, b'')
        protocol._dispatch_message(sock, CLSE, 1000, 42, b'')

        # nothing is acknowledged, the stream does not exist any more
        assert sock.sent == []
        assert protocol._stream_dict == {}

    def test_a_write_of_a_stream_that_is_not_open_is_not_acknowledged(self):
        """A device that writes before the OKAY is not confirmed"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        stream = make_stream(state='opening')
        protocol._stream_dict[stream.local_id] = stream

        with logger.mock_capture_writer() as capture:
            protocol._dispatch_message(sock, WRTE, 9, stream.local_id, b'early')

        assert sock.sent == []
        assert capture.fd.any_contains('Unexpected command')
        assert buffered(stream) == b''


class TestCloseAnswer:
    """The answer of the client to the CLSE of a stream"""

    @staticmethod
    def closing_stream():
        """
        Build a protocol with a stream the device just closed

        Returns:
            tuple: (protocol, sock, stream), the connection of the protocol is
                the socket until a test detaches it
        """
        protocol = AdbProtocolTCP()
        sock = BrokenSock()
        protocol._sock = sock
        stream = make_stream()
        stream.remote_id = 9
        protocol._stream_dict[stream.local_id] = stream
        return protocol, sock, stream

    def test_an_answer_of_a_live_connection_is_reported(self):
        """An answer a live connection can not send is a warning"""
        protocol, sock, stream = self.closing_stream()

        with logger.mock_capture_writer() as capture:
            protocol._dispatch_message(sock, CLSE, 9, stream.local_id, b'')

        assert capture.fd.any_contains('Failed to answer the CLSE of stream')

    def test_an_answer_of_a_detached_connection_is_silent(self):
        """The disconnect of the connection already took its write direction down"""
        protocol, sock, stream = self.closing_stream()
        # disconnect() detaches the connection before it closes the socket
        protocol._sock = None

        with logger.mock_capture_writer() as capture:
            protocol._dispatch_message(sock, CLSE, 9, stream.local_id, b'')

        assert capture.concat() == ''


class TestInvalidMessageText:
    """The text of an error about a peer that is not adb

    A port that answers HTTP or a database protocol is a common mistake, and
    the answer is what tells the operator which service is there. The bytes of
    the peer are shown as the bytes literal Python writes: the printable ASCII
    as itself and every other byte escaped, so a binary answer is still
    recognizable and its text is still guessable.
    """

    @staticmethod
    def recv_wrong_header(header):
        """
        Read a header that is not a message of the transport.

        Args:
            header (bytes): Bytes the peer answers with

        Returns:
            str: Message of the AdbMessageInvalid the read raised
        """
        reader, writer = socket.socketpair()
        # the reader of a socketpair has no timeout, and message_recv waits on
        # the timeout of the socket: a test that sends a header of the wrong
        # length would hang the suite instead of failing it
        reader.settimeout(1)
        try:
            writer.sendall(header)
            with pytest.raises(AdbMessageInvalid) as e:
                AdbProtocolTCP().message_recv(reader)
            return str(e.value)
        finally:
            reader.close()
            writer.close()

    def test_an_http_answer(self):
        """A text answer is readable as it arrived"""
        message = self.recv_wrong_header(b'HTTP/1.0 400 Bad Request')

        assert message == "Invalid message b'HTTP/1.0 400 Bad Request'"

    def test_a_binary_answer_keeps_its_escapes(self):
        """A binary answer shows its text and escapes the bytes around it

        A MySQL server answers the connect with its version inside its own
        binary protocol. The version stays readable and the parts that are not
        text stay escaped, which is what tells a binary greeting apart from a
        text one.
        """
        message = self.recv_wrong_header(b'N\x00\x00\x00\n5.6.50-log\x00\x01\x00\x00\x00n_\x00\x00')

        assert message == (
            "Invalid message b'N\\x00\\x00\\x00\\n5.6.50-log\\x00\\x01\\x00\\x00\\x00n_\\x00\\x00'"
        )


class TestRecvExact:
    """Reading the bytes of a message"""

    @staticmethod
    def socket_pair():
        """
        Build a pair of connected sockets with a short timeout

        Returns:
            tuple: (reader, writer)
        """
        reader, writer = socket.socketpair()
        reader.settimeout(0.2)
        return reader, writer

    def test_reads_a_message_in_one_go(self):
        """The fast path of a header that arrives whole"""
        reader, writer = self.socket_pair()
        try:
            writer.sendall(b'x' * 24)
            assert AdbProtocolTCP.recv_exact(reader, 24) == b'x' * 24
        finally:
            reader.close()
            writer.close()

    def test_reads_a_message_in_pieces(self):
        """A header that arrives in pieces is reassembled"""
        reader, writer = self.socket_pair()

        def write():
            for piece in (b'abcdefgh', b'ijklmnop', b'qrstuvwx'):
                writer.sendall(piece)
                time.sleep(0.01)

        thread = threading.Thread(target=write, daemon=True)
        thread.start()
        try:
            assert AdbProtocolTCP.recv_exact(reader, 24) == b'abcdefghijklmnopqrstuvwx'
        finally:
            thread.join(timeout=5)
            reader.close()
            writer.close()

    def test_a_closed_peer(self):
        """A peer that closes the connection is not a timeout"""
        reader, writer = self.socket_pair()
        writer.close()
        try:
            with pytest.raises(AdbConnectionClosed):
                AdbProtocolTCP.recv_exact(reader, 24)
        finally:
            reader.close()

    def test_a_timeout(self):
        """A peer that sends nothing is a timeout"""
        reader, writer = self.socket_pair()
        try:
            with pytest.raises(AdbConnectionTimeout):
                AdbProtocolTCP.recv_exact(reader, 24)
        finally:
            reader.close()
            writer.close()

    def test_a_closed_peer_in_the_middle_of_a_message(self):
        """A connection that dies inside a message is a closed connection"""
        reader, writer = self.socket_pair()
        writer.sendall(b'abc')
        writer.close()
        try:
            with pytest.raises(AdbConnectionClosed) as e:
                AdbProtocolTCP.recv_exact(reader, 24)
            assert 'when receiving chunk' in str(e.value)
        finally:
            reader.close()

    def test_without_a_header_timeout(self):
        """The dispatch thread waits through the idle timeouts of the socket"""
        reader, writer = self.socket_pair()

        def write_late():
            time.sleep(0.3)
            writer.sendall(b'z' * 24)

        thread = threading.Thread(target=write_late, daemon=True)
        thread.start()
        try:
            start = time.perf_counter()
            assert AdbProtocolTCP.recv_exact(reader, 24, header_timeout=False) == b'z' * 24
            assert time.perf_counter() - start >= 0.25
        finally:
            thread.join(timeout=5)
            reader.close()
            writer.close()


class TestReadDeadline:
    """The timeout of a read is the deadline of the whole message

    The timeout of a socket is the timeout of one recv() call. Counting it per
    call lets a peer that sends a byte just before each one hold the client
    for as long as the message is long: 24 timeouts for a header, one per byte
    for a payload. The read as a whole is what is bounded, and that is also
    what bounds connect() to a peer that is not adbd.
    """

    @staticmethod
    def socket_pair(timeout=0.2):
        """
        Build a pair of connected sockets with a short timeout

        Args:
            timeout (float): Timeout of the reader. Defaults to 0.2.

        Returns:
            tuple: (reader, writer)
        """
        reader, writer = socket.socketpair()
        reader.settimeout(timeout)
        return reader, writer

    def test_a_header_that_drips_is_given_up_on_in_time(self):
        """24 bytes at one per 0.05s is 1.2s, the deadline of the read is 0.2s"""
        reader, writer = self.socket_pair()
        stop = drip_bytes(writer, b'h' * 24)
        try:
            start = time.perf_counter()
            with pytest.raises(AdbConnectionTimeout):
                AdbProtocolTCP.recv_exact(reader, 24)
            elapsed = time.perf_counter() - start
        finally:
            stop()
            reader.close()
            writer.close()

        assert 0.15 < elapsed < 0.8

    def test_a_payload_that_drips_is_given_up_on_in_time(self):
        """The payload of a message is part of the same deadline"""
        reader, writer = self.socket_pair()
        message = packed(WRTE, 1, 1, b'x' * 30)
        # the header arrives at once, the 30 bytes of payload over 1.5s
        writer.sendall(message[:24])
        stop = drip_bytes(writer, message[24:])
        try:
            start = time.perf_counter()
            with pytest.raises(AdbConnectionTimeout):
                AdbProtocolTCP().message_recv(reader)
            elapsed = time.perf_counter() - start
        finally:
            stop()
            reader.close()
            writer.close()

        assert elapsed < 0.8

    def test_the_idle_wait_is_unlimited_but_a_message_is_not(self):
        """The dispatch thread waits for an idle device, not for half a header"""
        reader, writer = self.socket_pair()
        # the header started arriving, the rest of it drips for 1.15s
        writer.sendall(b'x')
        stop = drip_bytes(writer, b'x' * 23)
        try:
            start = time.perf_counter()
            with pytest.raises(AdbConnectionTimeout):
                AdbProtocolTCP.recv_exact(reader, 24, header_timeout=False)
            elapsed = time.perf_counter() - start
        finally:
            stop()
            reader.close()
            writer.close()

        assert elapsed < 0.8

    def test_a_message_that_fits_in_the_timeout_is_read(self):
        """A slow link that delivers the message in time is not an error"""
        reader, writer = self.socket_pair(timeout=1.0)
        stop = drip_bytes(writer, b'x' * 24, interval=0.01)
        try:
            assert AdbProtocolTCP.recv_exact(reader, 24) == b'x' * 24
        finally:
            stop()
            reader.close()
            writer.close()

    def test_the_timeout_of_the_socket_is_left_alone(self):
        """The read is bounded without shortening the timeout of the socket

        The socket of a connection is shared with the threads that send on it,
        and a send reads the same timeout. A read that set the remaining time
        of its deadline would fail the write of another thread.
        """
        reader, writer = self.socket_pair(timeout=0.3)
        stop = drip_bytes(writer, b'x' * 8)
        try:
            with pytest.raises(AdbConnectionTimeout):
                AdbProtocolTCP.recv_exact(reader, 24)
            timeout_after = reader.gettimeout()
        finally:
            stop()
            reader.close()
            writer.close()

        assert timeout_after == 0.3
