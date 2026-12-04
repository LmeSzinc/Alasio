"""
The stream of the tcp transport: reading it to the close, buffering its output
and holding back the acknowledgement of a device that the reader can not keep
up with.
"""

import threading
import time

import pytest

import alasio.adb.protocol.tcp_protocol as tcp_protocol
from alasio.adb.protocol.const import (
    ADB_STREAM_CHUNK_LIMIT, ADB_STREAM_CHUNK_SIZE, ADB_STREAM_RECV_BUFFER_SIZE, OKAY, WRTE, AdbConnectionTimeout,
    AdbStreamTimeout
)
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from tests.adb.protocol.tcp_protocol.helpers import (
    _NullSock, acknowledged, buffered, decode_message, make_stream, sent_commands, wake_repeatedly
)

pytestmark = [
    pytest.mark.parallel,
]


class TestRecvUntilClose:
    """Reading a stream until the device closes it"""

    def test_returns_the_buffered_data_when_the_stream_closes(self):
        """Every message received before the close is returned in order"""
        stream = make_stream()
        stream.add_data(b'abc')
        stream.add_data(b'def')
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=1) == b'abcdef'

    def test_clears_the_buffer_after_returning_it(self):
        """The buffer is drained, a second read does not repeat the data"""
        stream = make_stream()
        stream.add_data(b'abc')
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=1) == b'abc'
        assert buffered(stream) == b''

    def test_a_closed_stream_needs_no_timeout(self):
        """The data of a closed stream is returned even with a timeout of zero"""
        stream = make_stream()
        stream.add_data(b'abc')
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) == b'abc'

    def test_an_empty_closed_stream_returns_nothing(self):
        """A command without output returns empty bytes, not a timeout"""
        stream = make_stream(state='closed')

        assert stream.recv_until_close(timeout=0) == b''

    def test_many_chunks_are_joined_in_order(self):
        """A device sends the output of a command in many writes"""
        stream = make_stream()
        for chunk in (b'a', b'bb', b'ccc'):
            stream.add_data(chunk)
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=1) == b'abbccc'

    def test_a_single_write_comes_back_as_the_same_object(self):
        """The output of one write is not copied on its way through the stream

        A screenshot is a few hundred kilobytes in one write. The reader of the
        connection already built those bytes, so the stream hands that very
        object back instead of copying it into a buffer and out again.
        """
        payload = b'x' * 300_000
        stream = make_stream()
        stream.add_data(payload)
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) is payload

    def test_many_writes_are_copied_once(self):
        """A message that spans writes is joined once, not once per write"""
        stream = make_stream()
        stream.add_data(b'x' * 256_000)
        stream.add_data(b'x' * 44_000)
        stream.state = 'closed'

        data = stream.recv_until_close(timeout=0)

        assert len(data) == 300_000
        assert data == b'x' * 300_000

    def test_times_out_when_the_stream_never_closes(self):
        """A stream that keeps sending without closing still times out"""
        stream = make_stream()
        stop = wake_repeatedly(stream)
        try:
            start = time.perf_counter()
            with pytest.raises(AdbStreamTimeout):
                stream.recv_until_close(timeout=0.2)
            elapsed = time.perf_counter() - start
        finally:
            stop()

        assert 0.15 < elapsed < 2.0

    def test_a_message_does_not_stand_for_the_close(self):
        """A signal of one write is not the close, the reader keeps waiting

        The signal is released by a helper thread while the reader waits, which
        is what the dispatch thread does for every write of the device.
        """
        stream = make_stream()
        stream.add_data(b'partial')
        signalled = threading.Event()

        def signal_once():
            # hold the event, then release it: one message of the device
            stream.recv_event.acquire()
            signalled.set()
            time.sleep(0.05)
            stream.recv_event.release()

        thread = threading.Thread(target=signal_once, daemon=True)
        thread.start()
        try:
            assert signalled.wait(timeout=5)
            with pytest.raises(AdbStreamTimeout):
                stream.recv_until_close(timeout=0.2)
        finally:
            thread.join(timeout=5)


class TestReceiveBuffer:
    """The stream holds back the acknowledgement of a device it can not keep up with

    The classic stream protocol carries one write at a time and has no window:
    a device sends the next write only after the previous one was acknowledged.
    Holding that acknowledgement back is what slows a device down. A client
    that acknowledges every write as it arrives is pulled along by the device,
    whatever it does with the output.
    """

    def test_the_default_buffer_is_one_message(self):
        """The default buffer is the payload of one message of adbd"""
        assert ADB_STREAM_RECV_BUFFER_SIZE == 1024 * 1024
        assert make_stream()._recv_buffer_size == ADB_STREAM_RECV_BUFFER_SIZE

    def test_a_write_that_fits_is_acknowledged_at_once(self):
        """Below the buffer size the device is asked for more output"""
        stream = make_stream(recv_buffer_size=10)

        assert stream.add_data(b'1234') is True
        assert buffered(stream) == b'1234'
        assert stream._pending_size == 4
        assert stream._okay_debt == 0

    def test_the_write_that_fills_the_buffer_is_held_back(self):
        """A write that reaches the buffer size is stored but not acknowledged"""
        stream = make_stream(recv_buffer_size=10)

        assert stream.add_data(b'1234') is True
        assert stream.add_data(b'5678') is True
        assert stream.add_data(b'90') is False
        assert buffered(stream) == b'1234567890'
        assert stream._pending_size == 10
        assert stream._okay_debt == 1

    def test_a_write_larger_than_the_buffer_is_held_back(self):
        """One write of a device can exceed the buffer, it is not split"""
        stream = make_stream(recv_buffer_size=10)

        assert stream.add_data(b'x' * 100) is False
        # the write is kept as one piece, not cut to fit the buffer
        assert buffered(stream) == b'x' * 100
        assert stream._pending_size == 100

    def test_a_stored_write_is_not_copied(self):
        """A write goes into the buffer as the object the connection built

        A screenshot is a few hundred kilobytes in one write. Copying it into a
        bytearray on the way in is a copy that buys nothing: the bytes are
        already immutable and the buffer only holds them.
        """
        payload = b'x' * 300_000
        stream = make_stream()

        stream.add_data(payload)

        assert stream._chunks[0] is payload
        assert stream._run == []

    def test_small_writes_are_held_back_until_they_are_worth_an_object(self):
        """Small writes wait in the tail instead of taking an object each"""
        stream = make_stream()
        write = b'x' * 512

        for _ in range(ADB_STREAM_CHUNK_SIZE // len(write) - 1):
            stream.add_data(write)

        assert stream._chunks == []
        assert stream._run_size == ADB_STREAM_CHUNK_SIZE - len(write)

        stream.add_data(write)

        assert len(stream._chunks) == 1
        assert len(stream._chunks[0]) == ADB_STREAM_CHUNK_SIZE
        assert stream._run == []
        assert stream._run_size == 0
        assert buffered(stream) == write * (ADB_STREAM_CHUNK_SIZE // len(write))

    def test_a_write_that_is_worth_an_object_is_never_combined(self):
        """A large transfer is not copied into a second object

        Combining the writes of a large transfer would copy the whole of it once
        more for nothing: a write of a chunk size or more already holds far more
        than the object header it costs.
        """
        stream = make_stream()
        payload = b'x' * ADB_STREAM_CHUNK_SIZE
        writes = ADB_STREAM_CHUNK_LIMIT * 2

        stream.add_data(b'small')
        for _ in range(writes):
            stream.add_data(payload)

        # the small write is combined out of the tail, and every large write is
        # the very object the connection built
        assert stream._run == []
        assert stream._chunks[0] == b'small'
        assert len(stream._chunks) == writes + 1
        assert all(chunk is payload for chunk in stream._chunks[1:])

    def test_a_device_that_writes_a_byte_at_a_time_is_still_bounded(self):
        """Byte by byte writes do not hold one object per byte"""
        stream = make_stream()

        for _ in range(ADB_STREAM_CHUNK_LIMIT):
            stream.add_data(b'x')

        assert len(stream._chunks) == 1
        assert stream._chunks[0] == b'x' * ADB_STREAM_CHUNK_LIMIT
        assert stream._run == []
        assert buffered(stream) == b'x' * ADB_STREAM_CHUNK_LIMIT

    def test_the_combined_writes_still_take_every_byte(self):
        """Combining keeps the order and hands the output back in one piece"""
        stream = make_stream()
        writes = [b'a', b'bb', b'ccc'] * ADB_STREAM_CHUNK_LIMIT

        for write in writes:
            stream.add_data(write)
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) == b''.join(writes)

    def test_a_long_read_does_not_hold_one_object_per_write(self):
        """The objects of the output are bounded by its size, not its writes

        The output stays in the stream until the read sees the close, so without
        combining a command that writes in small pieces would be held as one
        object per write however long the read runs.
        """
        stream = make_stream()
        writes = 1000

        for _ in range(writes):
            stream.add_data(b'x' * 10)
            stream._consume()

        assert len(stream._chunks) + len(stream._run) <= writes // ADB_STREAM_CHUNK_LIMIT + ADB_STREAM_CHUNK_LIMIT
        assert buffered(stream) == b'x' * (writes * 10)

    def test_a_combined_object_is_never_combined_again(self):
        """The bytes of a small write are copied once, not once per run

        A run that is combined into an object is finished with: a second pass
        over it would copy the output again for every run of the command.
        """
        stream = make_stream()
        write = b'x' * 512
        run = ADB_STREAM_CHUNK_SIZE // len(write)

        for _ in range(run):
            stream.add_data(write)
        combined = stream._chunks[0]

        for _ in range(run):
            stream.add_data(write)

        assert stream._chunks[0] is combined
        assert len(stream._chunks) == 2
        assert buffered(stream) == write * (run * 2)

    def test_the_reader_releases_the_write_it_made_room_for(self):
        """Taking the output acknowledges the write that was held back"""
        stream = make_stream(recv_buffer_size=10)
        stream.add_data(b'1234567890')

        assert stream.take_data() == b'1234567890'
        assert stream.protocol.acknowledged == [(stream, 1)]
        assert stream._okay_debt == 0

    def test_a_release_waits_for_room(self):
        """An acknowledgement is not released into a buffer that is still full"""
        stream = make_stream(recv_buffer_size=10)
        stream.add_data(b'1234567890')

        # the buffer is full, a release now would let the device write into it
        assert stream._payable_debt() == 0
        assert stream._okay_debt == 1

    def test_taking_an_empty_buffer_acknowledges_nothing(self):
        """A reader that wakes without data does not pull in a write"""
        stream = make_stream(recv_buffer_size=10)

        assert stream.take_data() == b''
        assert stream.protocol.acknowledged == []

    def test_output_a_read_consumed_is_taken_by_hand_in_order(self):
        """A caller that drains the stream itself gets consumed output too"""
        stream = make_stream(recv_buffer_size=10)
        stream.add_data(b'old')
        stream._consume()
        stream.add_data(b'new')

        assert stream.take_data() == b'oldnew'
        assert buffered(stream) == b''
        assert stream._pending_size == 0

    def test_a_timeout_keeps_the_output_it_consumed(self):
        """A read that never sees the close loses nothing

        The output is consumed while the read waits, so a full buffer can not
        stall the device into a close it never sends. Consuming leaves the output
        in the stream, so the timeout has nothing to put back.
        """
        stream = make_stream(recv_buffer_size=10)
        stop = wake_repeatedly(stream)
        try:
            stream.add_data(b'1234567890')
            with pytest.raises(AdbStreamTimeout):
                stream.recv_until_close(timeout=0.1)
        finally:
            stop()

        # the output is still there, paid for and no longer holding the device
        assert buffered(stream) == b'1234567890'
        assert stream._pending_size == 0
        assert stream.take_data() == b'1234567890'

    def test_the_close_takes_the_write_that_came_with_it(self):
        """The last write of a device may arrive together with its close"""
        stream = make_stream(recv_buffer_size=10)
        stream.add_data(b'1234567890')
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) == b'1234567890'
        assert buffered(stream) == b''


class TestInterruptedRead:
    """A read that times out keeps its output and goes on where it stopped

    A read consumes the output as it arrives, because a full buffer would stall
    the device into a close it never sends. Consuming pays for the writes of the
    device but leaves the output in the stream: putting it back would make the
    device send it a second time, one message per timeout.
    """

    @staticmethod
    def timed_out():
        """
        A stream whose read timed out with the write it consumed

        Returns:
            AdbStreamTCP: Stream with 10 B consumed by the interrupted read
        """
        stream = make_stream(recv_buffer_size=10)
        stop = wake_repeatedly(stream)
        try:
            stream.add_data(b'0123456789')
            with pytest.raises(AdbStreamTimeout):
                stream.recv_until_close(timeout=0.05)
        finally:
            stop()
        return stream

    def test_the_interrupted_read_pays_for_the_write_it_consumed(self):
        """Consuming a write of a full buffer acknowledges it"""
        stream = self.timed_out()

        assert acknowledged(stream) == [1]
        assert buffered(stream) == b'0123456789'
        assert stream._pending_size == 0

    def test_a_retry_pays_for_nothing_it_already_consumed(self):
        """The output of the interrupted read is never asked for twice"""
        stream = self.timed_out()
        stop = wake_repeatedly(stream)
        try:
            for _ in range(3):
                with pytest.raises(AdbStreamTimeout):
                    stream.recv_until_close(timeout=0.05)
        finally:
            stop()

        assert acknowledged(stream) == [1]
        assert buffered(stream) == b'0123456789'
        assert stream._pending_size == 0

    def test_a_retry_returns_the_consumed_output_first(self):
        """What the interrupted read consumed comes before what arrives later"""
        stream = self.timed_out()
        stream.add_data(b'abcdefghij')
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) == b'0123456789abcdefghij'

    def test_the_output_is_delivered_once(self):
        """A read after the one that timed out does not repeat its output"""
        stream = self.timed_out()
        stream.state = 'closed'

        assert stream.recv_until_close(timeout=0) == b'0123456789'
        stream.add_data(b'late')
        assert stream.recv_until_close(timeout=0) == b'late'

    def test_taking_the_output_by_hand_leaves_nothing_behind(self):
        """A caller that drains the stream itself does not get it a second time"""
        stream = self.timed_out()

        assert stream.take_data() == b'0123456789'
        stream.state = 'closed'
        assert stream.recv_until_close(timeout=0) == b''


class TestTimeoutClock:
    """The timeout accounting must not read the wall clock

    The remaining timeout is computed by subtracting an elapsed time. A wall
    clock corrected by NTP by 60s would add or remove 60s from a timeout of a
    few hundred milliseconds: the wait would hang for a minute, or give up at
    once. perf_counter() is monotonic, so a correction cannot reach it.
    """

    def test_the_module_does_not_read_the_wall_clock(self):
        """The module keeps no reference to the wall clock"""
        assert not hasattr(tcp_protocol, 'time')

    def test_a_forward_jump_does_not_cut_the_read_short(self, monkeypatch):
        """A forward correction of the wall clock must not end the read early

        The jump is forward because a regression then fails fast instead of
        hanging the suite for a minute.
        """
        if hasattr(tcp_protocol, 'time'):
            monkeypatch.setattr(tcp_protocol, 'time', lambda: time.perf_counter() + 60.0)

        stream = make_stream()
        stop = wake_repeatedly(stream)
        try:
            start = time.perf_counter()
            with pytest.raises(AdbStreamTimeout):
                stream.recv_until_close(timeout=0.2)
            elapsed = time.perf_counter() - start
        finally:
            stop()

        assert elapsed >= 0.15

    def test_a_forward_jump_does_not_cut_the_open_short(self, monkeypatch):
        """A forward correction of the wall clock must not end the open early"""
        if hasattr(tcp_protocol, 'time'):
            monkeypatch.setattr(tcp_protocol, 'time', lambda: time.perf_counter() + 60.0)

        protocol = AdbProtocolTCP()
        protocol._sock = _NullSock()
        protocol.timeout = 0.2

        start = time.perf_counter()
        with pytest.raises(AdbConnectionTimeout):
            protocol.open_stream('shell:echo')
        elapsed = time.perf_counter() - start

        assert elapsed >= 0.15


class TestWriteAcknowledgement:
    """The client asks a device for more output only when it has room"""

    @staticmethod
    def dispatch(recv_buffer_size, data):
        """
        Dispatch one write of a device to a stream of a given buffer size

        Args:
            recv_buffer_size (int): Bytes the stream buffers before it holds back
            data (bytes): Payload of the write

        Returns:
            tuple: (stream, socket that recorded what the client sent)
        """
        protocol = AdbProtocolTCP()
        sock = _NullSock()
        protocol._sock = sock
        stream = make_stream(recv_buffer_size=recv_buffer_size, protocol=protocol)
        stream.remote_id = 9
        protocol._stream_dict[stream.local_id] = stream

        protocol._dispatch_message(sock, WRTE, 9, stream.local_id, data)
        return stream, sock

    def test_a_write_that_fits_is_acknowledged(self):
        """The device is asked for the next write while the buffer has room"""
        stream, sock = self.dispatch(recv_buffer_size=10, data=b'1234')

        assert buffered(stream) == b'1234'
        assert sent_commands(sock) == [OKAY]

    def test_a_write_that_fills_the_buffer_is_not_acknowledged(self):
        """A write that fills the buffer is stored and left unacknowledged"""
        stream, sock = self.dispatch(recv_buffer_size=10, data=b'1234567890')

        assert buffered(stream) == b'1234567890'
        assert sent_commands(sock) == []

    def test_the_reader_acknowledges_when_it_takes_the_output(self):
        """The held back write is acknowledged by the reader, not the dispatcher"""
        stream, sock = self.dispatch(recv_buffer_size=10, data=b'1234567890')
        assert sent_commands(sock) == []

        assert stream.take_data() == b'1234567890'
        assert sent_commands(sock) == [OKAY]

    def test_the_acknowledgement_carries_the_ids_of_the_stream(self):
        """OKAY names both sides of the stream, the device needs the pair"""
        stream, sock = self.dispatch(recv_buffer_size=10, data=b'x' * 10)
        stream.take_data()

        command, arg0, arg1, length, checksum, magic, data = decode_message(sock.sent[0])
        assert command == OKAY
        assert arg0 == stream.local_id
        assert arg1 == stream.remote_id
        assert data == b''

    def test_the_reader_is_woken_for_a_write_it_has_to_acknowledge(self):
        """The wait is woken before the acknowledgement decision"""
        stream, sock = self.dispatch(recv_buffer_size=10, data=b'1234567890')

        assert stream.recv_event.acquire(blocking=False) is True
