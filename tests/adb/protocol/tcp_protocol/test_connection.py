"""
Opening, writing and closing a stream of a connection.

The stream ids, the validation of the arguments, the split of a large write at
the payload of the device and the half close of a stream that ended.
"""

import time

import pytest

from alasio.adb.protocol.const import OPEN, AdbConnectionClosed, AdbConnectionTimeout, AdbStreamClosed
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP, AdbStreamTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd
from tests.adb.protocol.tcp_protocol.helpers import _NullSock, decode_message, make_stream

pytestmark = [
    pytest.mark.parallel,
]


class TestStreamIds:
    """The local stream ids of a connection are never handed out twice

    A device may still send a message of a stream that ended, and a reused id
    would put that message on the stream of an unrelated caller: a late CLSE
    would close a stream that is reading the output of its command, and a late
    OKAY would open one that the device refused. adbd itself only ever hands out
    the next id of a counter, and so does the client.
    """

    def test_the_first_ids(self):
        """A connection starts at 1"""
        protocol = AdbProtocolTCP()

        assert [protocol._stream_id_allocate() for _ in range(8)] == [1, 2, 3, 4, 5, 6, 7, 8]

    def test_the_counter_keeps_growing(self):
        """The 17th stream gets 17, not the id of a stream that ended"""
        protocol = AdbProtocolTCP()
        allocated = [protocol._stream_id_allocate() for _ in range(40)]

        assert len(set(allocated)) == 40
        assert allocated == list(range(1, 41))

    def test_a_closed_stream_does_not_free_its_id(self):
        """The id of a stream that ended stays out of the pool for good"""
        protocol = AdbProtocolTCP()
        first = protocol._stream_id_allocate()

        assert protocol._stream_id_allocate() == first + 1
        assert protocol._stream_id_allocate() == first + 2

    def test_a_long_lived_connection_never_repeats(self):
        """A thousand streams of one connection are a thousand ids"""
        protocol = AdbProtocolTCP()
        allocated = {protocol._stream_id_allocate() for _ in range(1000)}

        assert len(allocated) == 1000


class TestOpenStream:
    """Opening a stream"""

    def test_times_out_when_the_device_never_answers(self):
        """A device that does not answer OPEN is given up on at the timeout"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        protocol.timeout = 0.2

        start = time.perf_counter()
        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo')
        elapsed = time.perf_counter() - start

        assert 0.15 < elapsed < 2.0

    def test_sends_open_before_waiting(self):
        """The service name is sent as the payload of OPEN"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        protocol.timeout = 0.05

        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo hi')

        assert len(sock.sent) == 1
        command, arg0, arg1, length, checksum, magic, data = decode_message(sock.sent[0])
        assert command == OPEN
        assert arg0 == 1
        assert arg1 == 0
        assert data == b'shell:echo hi\x00'
        assert length == len(data)
        assert checksum == sum(data) & 0xFFFFFFFF
        assert magic == int.from_bytes(OPEN, 'little') ^ 0xFFFFFFFF

    def test_drops_the_stream_when_the_open_fails(self):
        """A failed open leaves no stream behind"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        protocol.timeout = 0.05

        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo')

        assert protocol._stream_dict == {}

    def test_abandons_the_id_of_a_failed_open(self):
        """The id of a failed open is never handed out again

        The device may still answer the OPEN after the timeout, with an OKAY of
        a stream it created. A reused id would put that answer on the stream of
        an unrelated caller.
        """
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        protocol.timeout = 0.05

        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo')

        # the id of the failed open is spent, the next open gets the next one
        assert protocol._stream_id_next == 2

    def test_rejects_a_receive_buffer_that_is_not_positive(self):
        """A stream that may buffer nothing would never acknowledge a write"""
        protocol = AdbProtocolTCP()

        for recv_buffer_size in (0, -1):
            with pytest.raises(ValueError) as e:
                protocol.open_stream('shell:echo', recv_buffer_size=recv_buffer_size)
            assert 'positive' in str(e.value)

    def test_rejects_a_null_byte_in_the_service(self):
        """The service name ends at the first null, a null inside truncates it"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()

        with pytest.raises(ValueError) as e:
            protocol.open_stream('shell:echo hi\x00rm -rf /')

        assert 'null byte' in str(e.value)
        assert protocol._stream_dict == {}
        assert _NullSock().sent == []

    def test_rejects_a_trailing_null_byte(self):
        """A null byte is refused wherever it sits, the caller adds none

        The null that ends the service name is added by the client. A caller
        that passes one would get a second one on the wire, the device would
        read an empty command, so every null is refused instead of trimmed.
        """
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock

        with pytest.raises(ValueError):
            protocol.open_stream('shell:echo\x00')

        assert sock.sent == []
        assert protocol._stream_dict == {}

    def test_one_null_terminator_on_the_wire(self):
        """The payload of OPEN is the service and exactly one null"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        protocol.timeout = 0.05

        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo')

        assert decode_message(sock.sent[0])[6] == b'shell:echo\x00'

    def test_raises_when_not_connected(self):
        """An open without a connection says so instead of failing on None"""
        protocol = AdbProtocolTCP()

        with pytest.raises(AdbConnectionClosed) as e:
            protocol.open_stream('shell:echo')

        assert 'Not connected' in str(e.value)

    def test_raises_when_the_connection_is_broken(self):
        """A connection the device closed is refused before anything is sent"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        protocol._broken = True

        with pytest.raises(AdbConnectionClosed) as e:
            protocol.open_stream('shell:echo')

        assert 'broken' in str(e.value)


class TestSendToStream:
    """Writing to a stream"""

    @staticmethod
    def open_cat(client):
        """
        Open a stream that stays open, the way a command reading stdin does

        Args:
            client (AdbProtocolTCP): Connected client

        Returns:
            AdbStreamTCP: The open stream
        """
        return client.open_stream('shell,v2,raw:cat')

    def make_client(self, adbd, timeout=1):
        """
        Connect a client to a device

        Args:
            adbd (FakeAdbd): The device
            timeout (float): Timeout of the connection. Defaults to 1.

        Returns:
            AdbProtocolTCP: The connected client
        """
        client = AdbProtocolTCP(port=adbd.port)
        client.timeout = timeout
        client.connect()
        return client

    def test_one_write_is_acknowledged(self):
        """The device answers a WRTE with an OKAY, the call returns after it"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = self.make_client(adbd)
            try:
                with self.open_cat(client) as stream:
                    client.sendto_stream(stream, b'hello')
                assert adbd.writes == [b'hello']
                assert adbd.violations == []
            finally:
                client.disconnect()

    def test_the_payload_of_the_device_is_not_exceeded(self):
        """A write larger than the max payload of the device is split"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False), max_payload=4096) as adbd:
            client = self.make_client(adbd)
            try:
                with self.open_cat(client) as stream:
                    client.sendto_stream(stream, b'x' * 10000)
                assert adbd.writes == [b'x' * 4096, b'x' * 4096, b'x' * 1808]
                assert adbd.violations == []
            finally:
                client.disconnect()

    def test_a_device_that_declares_no_payload_is_not_exceeded(self):
        """A write to a device that advertised 0 is split at 4096, not 256KB

        An adbd of the first protocol leaves the field of its CNXN empty and
        drops a message larger than 4096 together with the connection.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False), max_payload=0) as adbd:
            client = self.make_client(adbd)
            try:
                with self.open_cat(client) as stream:
                    client.sendto_stream(stream, b'x' * 10000)
                assert adbd.writes == [b'x' * 4096, b'x' * 4096, b'x' * 1808]
                assert adbd.violations == []
            finally:
                client.disconnect()

    def test_an_empty_write_sends_nothing(self):
        """Writing no data is a no-op, an empty WRTE is not a message"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = self.make_client(adbd)
            try:
                with self.open_cat(client) as stream:
                    client.sendto_stream(stream, b'')
                assert adbd.writes == []
            finally:
                client.disconnect()

    def test_a_device_that_does_not_acknowledge(self):
        """A write without an OKAY times out"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            adbd.answer_write_okay = False
            client = self.make_client(adbd)
            try:
                stream = self.open_cat(client)
                # only the write is waited on with a short timeout: the handshake
                # and the OPEN are answered by the fake adbd on a thread of a busy
                # machine, where the patience of a real device is what is needed
                timeout = client.timeout
                client.timeout = 0.3
                try:
                    with pytest.raises(AdbConnectionTimeout):
                        client.sendto_stream(stream, b'hello')
                finally:
                    client.timeout = timeout
                stream.close()
            finally:
                client.disconnect()

    def test_a_closed_stream_is_refused(self):
        """A stream the device closed takes no more data"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        stream = make_stream(state='closed')
        stream.remote_id = 5

        with pytest.raises(AdbStreamClosed) as e:
            protocol.sendto_stream(stream, b'hello')

        assert 'state' in str(e.value)

    def test_a_stream_without_a_remote_id_is_refused(self):
        """The device assigned no id, there is nothing to write to"""
        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        stream = make_stream(state='opened')

        with pytest.raises(AdbStreamClosed) as e:
            protocol.sendto_stream(stream, b'hello')

        assert 'remote_id' in str(e.value)

    def test_writing_without_a_connection(self):
        """A write without a connection says so"""
        protocol = AdbProtocolTCP()
        stream = make_stream(state='opened')
        stream.remote_id = 5

        with pytest.raises(AdbConnectionClosed):
            protocol.sendto_stream(stream, b'hello')

    def test_a_command_that_exits_while_it_is_written_to(self):
        """A closed stream is reported at once, not waited for until a timeout

        A shell command may exit before the host finished writing: the device
        answers the next WRTE with a CLSE. The caller has to see a closed
        stream, not a timeout of the whole connection a few seconds later.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell:cat')
                adbd.close_after_writes = 1

                start = time.perf_counter()
                with pytest.raises(AdbStreamClosed) as e:
                    client.sendto_stream(stream, b'x' * 10)
                elapsed = time.perf_counter() - start

                assert stream.state == 'closed'
                assert elapsed < 1
                assert 'after 0 of 10 bytes' in str(e.value)
            finally:
                client.disconnect()

    def test_a_stream_that_closes_between_two_chunks(self):
        """The bytes acknowledged before the close are reported"""
        payload = b'0' * 4096 + b'1' * 4096 + b'2' * 1808

        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False), max_payload=4096) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell:cat')
                # the first chunk is acknowledged, the second one closes it
                adbd.close_after_writes = 2

                with pytest.raises(AdbStreamClosed) as e:
                    client.sendto_stream(stream, payload)

                # the first chunk is acknowledged before the device closes
                assert 'after 4096 of 10000 bytes' in str(e.value)
                assert adbd.writes == [payload[:4096], payload[4096:8192]]
            finally:
                client.disconnect()


class TestCloseStream:
    """Closing a stream"""

    def test_the_device_is_asked_and_waits_for_the_answer(self):
        """The CLSE carries the two ids, the close ends on the CLSE of the device"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell:cat')
                local_id, remote_id = stream.local_id, stream.remote_id
                stream.close()
                assert adbd.client_closes == [(local_id, remote_id)]
                assert stream.state == 'closed'
                assert client._stream_dict == {}
            finally:
                client.disconnect()

    def test_a_device_that_never_confirms(self):
        """A close the device does not confirm times out"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            adbd.answer_close_clse = False
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 0.3
            client.connect()
            try:
                stream = client.open_stream('shell:cat')
                with pytest.raises(AdbConnectionTimeout):
                    stream.close()
            finally:
                client.disconnect()

    def test_a_closed_stream_sends_nothing(self):
        """Closing twice does not send a second CLSE"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        stream = make_stream(state='closed')

        protocol.close_stream(stream)

        assert sock.sent == []

    def test_a_stream_without_a_remote_id_is_not_closable(self):
        """A stream the device never opened is left alone"""
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        stream = make_stream(state='opening')

        with logger.mock_capture_writer() as capture:
            protocol.close_stream(stream)

        assert sock.sent == []
        assert capture.fd.any_contains('without remote_id')

    def test_the_error_of_the_block_wins(self):
        """A close that fails does not replace the error of the with block"""
        protocol = AdbProtocolTCP()
        stream = AdbStreamTCP(1, 'shell:cat', protocol=protocol)
        stream.state = 'closed'

        with pytest.raises(ValueError):
            with stream:
                raise ValueError('the real error')

    def test_a_close_that_fails_is_reported(self):
        """A close of a stream that is not connected is an error"""
        protocol = AdbProtocolTCP()
        stream = AdbStreamTCP(1, 'shell:cat', protocol=protocol)
        stream.state = 'opened'
        stream.remote_id = 5

        with pytest.raises(AdbConnectionClosed):
            with stream:
                pass


class TestHalfClose:
    """A stream ends when both sides sent a CLSE

    adbd keeps the stream of a command that ended until the host answers with a
    CLSE of its own. A host that never answers leaves a stream on the device,
    and the device refuses the next OPEN that carries the local id of it.
    """

    def test_the_close_of_the_device_is_answered(self):
        """A command that ends on its own is answered, the device frees it"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'x')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with client.open_stream('shell,v2:x') as stream:
                    local_id, remote_id = stream.local_id, stream.remote_id
                    assert stream.recv_until_close(timeout=5)

                adbd.wait_for(lambda: adbd.client_closes == [(local_id, remote_id)])
            finally:
                client.disconnect()

    def test_a_refused_service_is_not_answered(self):
        """A stream the device never created has nothing to close"""
        with FakeAdbd(refuse=lambda service: service.startswith('bogus')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with pytest.raises(AdbStreamClosed):
                    client.open_stream('bogus:cmd')
                with client.open_stream('shell:ok') as stream:
                    local_id, remote_id = stream.local_id, stream.remote_id
                    stream.recv_until_close(timeout=5)

                adbd.wait_for(lambda: adbd.client_closes == [(local_id, remote_id)])
            finally:
                client.disconnect()

    def test_a_close_is_sent_once(self):
        """The stream the caller closes is not closed a second time"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                first = client.open_stream('shell:cat')
                a = (first.local_id, first.remote_id)
                first.close()

                second = client.open_stream('shell:cat')
                b = (second.local_id, second.remote_id)
                second.close()

                adbd.wait_for(lambda: adbd.client_closes == [a, b])
                # a second CLSE would be recorded as another entry
                time.sleep(0.1)
                assert adbd.client_closes == [a, b]
                assert adbd.violations == []
            finally:
                client.disconnect()
