"""
A client against a device on a port, end to end.

The device answers the way adbd does, so these tests run the whole chain: the
handshake, the OPEN, the writes of the device and the close.
"""

import threading

import pytest

from alasio.adb.protocol.const import AdbStreamClosed, AdbStreamTimeout, ShellResult
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd

pytestmark = [
    pytest.mark.parallel,
]


class TestProtocolRoundTrip:
    """The protocol against a device that speaks it"""

    def test_a_stream_returns_the_output_of_the_device(self):
        """One open reads the stream to the close"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'hello\n')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with client.open_stream('shell,v2:echo hello') as stream:
                    data = stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        result = ShellResult.from_shell_v2(data)
        assert result.stdout == b'hello\n'
        assert result.exitcode == 0
        assert adbd.opens == ['shell,v2:echo hello']
        assert adbd.violations == []

    def test_the_device_is_held_back_when_the_reader_does_not_keep_up(self):
        """A device of a stream without a window stalls instead of filling memory

        The client buffers a write and holds its acknowledgement back. The
        device, which sends the next write only after that acknowledgement,
        stops. When the reader takes the output the device resumes and the whole
        output arrives: a held back acknowledgement slows a device down, it does
        not lose its output.
        """
        output = b'x' * 20000
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=output)) as adbd:
            adbd.wait_write_okay = True
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell,v2:x', recv_buffer_size=10)
                assert stream._recv_buffer_size == 10
                # the first write fills the buffer and is left unacknowledged
                assert adbd.wait_for(lambda: stream._pending_size > 0)
                # the device waits for the acknowledgement and records the
                # stall; a device that could keep writing would send a second
                # write instead
                assert adbd.wait_for(lambda: stream.remote_id in adbd.write_stalls)
                assert adbd.stream_writes == 1
                # the reader takes the output, the device resumes and finishes
                data = stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        # 20000 bytes in frames of 4096 plus the header of each frame and the
        # exit code packet, sent in writes of 4096
        assert adbd.stream_writes == 5
        assert ShellResult.from_shell_v2(data).stdout == output
        assert adbd.violations == []

    def test_a_read_that_times_out_continues_where_it_stopped(self):
        """A retried read returns the output of the device once, in order

        The output a read took is kept when the read times out, because its
        acknowledgement was paid already: back in the buffer it would ask the
        device for a second copy. A device that never closes proves that retries
        neither lose nor repeat the output.
        """
        output = b'x' * 200_000
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=output, close=False)) as adbd:
            adbd.wait_write_okay = True
            # 200000 bytes in writes of the reply chunk size
            writes = len(range(0, len(output), adbd.reply_chunk_size))
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell:x', recv_buffer_size=4096)
                # the device sends its whole output and never closes
                with pytest.raises(AdbStreamTimeout):
                    stream.recv_until_close(timeout=1)
                assert adbd.stream_writes == writes
                for _ in range(3):
                    with pytest.raises(AdbStreamTimeout):
                        stream.recv_until_close(timeout=0.05)
                data = stream.take_data()
            finally:
                client.disconnect()

            assert adbd.stream_writes == writes

        assert data == output
        assert adbd.violations == []

    def test_repeated_streams_reuse_the_connection(self):
        """The connection outlives the streams, one connect serves many calls"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'x')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                for _ in range(20):
                    with client.open_stream('shell:x') as stream:
                        assert stream.recv_until_close(timeout=5) == b'x'
                # every stream id was released: the next call reuses a free one
                assert client._stream_dict == {}
                assert adbd.connections == 1
            finally:
                client.disconnect()

    def test_a_refused_service_raises(self):
        """A CLSE instead of an OKAY means the device has no such service"""
        with FakeAdbd(refuse=lambda service: service.startswith('bogus')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with pytest.raises(AdbStreamClosed) as e:
                    client.open_stream('bogus:cmd')
                assert 'refused' in str(e.value)
                assert client._stream_dict == {}
            finally:
                client.disconnect()

    def test_a_command_that_ends_before_the_open_returns_keeps_its_output(self):
        """The device may close the stream before the client looks at it

        The OKAY, the output and the CLSE of a short command arrive back to
        back. The open may observe the stream as opened or already closed, and
        neither may be reported as a refused service, the output is there.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'fast')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                stream = client.open_stream('shell,v2:fast')
                assert stream.state in ('opened', 'closed')
                assert stream.remote_id != 0
                result = ShellResult.from_shell_v2(stream.recv_until_close(timeout=5))
                assert result.stdout == b'fast'
                assert result.exitcode == 0
            finally:
                client.disconnect()

    def test_no_two_concurrent_streams_share_an_id(self):
        """Forty streams at once, every one of them gets its own output

        The local ids of the connection are a pool, a stream that is still open
        must never have the id of another one, or the output of a command lands
        on the stream of a different caller.
        """
        count = 40

        def responder(command, shell_v2):
            return ShellReply(stdout=command.encode())

        with FakeAdbd(responder=responder) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            barrier = threading.Barrier(count, timeout=10)
            output = {}
            errors = []

            def run(index):
                command = 'echo %d' % index
                try:
                    barrier.wait()
                    with client.open_stream('shell,v2:%s' % command) as stream:
                        output[index] = ShellResult.from_shell_v2(stream.recv_until_close(timeout=10)).stdout
                except Exception as e:
                    errors.append((index, e))

            threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)

            client.disconnect()

        assert errors == []
        assert output == {i: ('echo %d' % i).encode() for i in range(count)}
        assert adbd.violations == []

    def test_the_service_of_a_unicode_command(self):
        """A command is utf-8 on the wire, a chinese one survives"""
        command = 'echo 你好'

        with FakeAdbd(responder=lambda cmd, shell_v2: ShellReply(stdout=(cmd or '').encode())) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with client.open_stream('shell,v2:' + command) as stream:
                    data = stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        assert adbd.opens == [command and 'shell,v2:' + command]
        assert data.startswith(bytes([1]))
        assert command.encode() in data

    def test_the_device_sees_a_valid_set_of_messages(self):
        """Every message the client sends passes the checks of the device"""
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'y' * 100)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                for _ in range(5):
                    with client.open_stream('shell:y') as stream:
                        stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        assert adbd.violations == []
        assert adbd.opens_without_nul == []
        # a stream the device sends is acknowledged
        assert adbd.write_okays >= 5
