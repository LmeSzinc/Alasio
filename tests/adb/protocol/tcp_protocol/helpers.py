"""
Stand-ins and message tools shared by the tests of the tcp transport.

A stream only asks its protocol to close it and to acknowledge writes, a device
is replaced by a socket that records what it is sent, and the bytes of a message
are built and read without a connection. Every one of them is here rather than
in a test module, so the tests that use it do not each own a copy.
"""

import threading
import time

from alasio.adb.protocol.const import ADB_STREAM_RECV_BUFFER_SIZE
from alasio.adb.protocol.tcp_protocol import MESSAGE_STRUCT, AdbStreamTCP
from tests.adb.protocol.fake_adbd.wire import encode_message


class ProtocolStub:
    """A stream only asks its protocol to close it and to acknowledge writes"""

    def __init__(self):
        self.closed = []
        self.acknowledged = []

    def close_stream(self, stream):
        self.closed.append(stream)

    def acknowledge_stream(self, stream, count=1, sock=None):
        self.acknowledged.append((stream, count))


class NullSock:
    """A socket that records what the protocol sends and never answers"""

    def __init__(self):
        self.sent = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(data)

    def shutdown(self, how):
        pass

    def close(self):
        self.closed = True


class BrokenSock(NullSock):
    """A socket whose peer is gone: every write fails the way a closed pipe does"""

    def sendall(self, data):
        raise BrokenPipeError(32, 'Broken pipe')


def make_stream(state='opened', recv_buffer_size=ADB_STREAM_RECV_BUFFER_SIZE, protocol=None):
    """
    Build a stream without a connection

    Args:
        state (str): Initial state of the stream
        recv_buffer_size (int): Bytes of output to buffer before the acknowledgement
            of the device is held back
        protocol (AdbProtocolTCP): Protocol the stream talks to, a stand-in that
            only records the calls by default

    Returns:
        AdbStreamTCP: The stream
    """
    if protocol is None:
        protocol = ProtocolStub()
    stream = AdbStreamTCP(local_id=1, service='shell:echo', protocol=protocol,
                          recv_buffer_size=recv_buffer_size)
    stream.state = state
    return stream


def wake_repeatedly(stream, interval=0.005):
    """
    Wake the reader with a message every interval, like the dispatch thread

    Args:
        stream (AdbStreamTCP): The stream to wake
        interval (float): Seconds between two messages

    Returns:
        callable: Stops the waker and joins its thread
    """
    stop = threading.Event()

    def run():
        while not stop.wait(interval):
            try:
                stream.recv_event.release()
            except RuntimeError:
                pass

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def stop_it():
        stop.set()
        thread.join(timeout=5)

    return stop_it


def drip_bytes(sock, data, interval=0.05):
    """
    Send bytes one at a time, a byte every interval, like a slow link

    A peer of this shape sends each byte just before the timeout of the read
    that waits for it, which is what a timeout counted per recv() call never
    ends.

    Args:
        sock (socket.socket): Socket to write
        data (bytes): Bytes to send
        interval (float): Seconds between two bytes. Defaults to 0.05.

    Returns:
        callable: Stops the writer and joins its thread
    """
    stop = threading.Event()

    def run():
        start = time.perf_counter()
        for index in range(len(data)):
            # a fixed rate, whatever the granularity of sleep on this system
            delay = start + index * interval - time.perf_counter()
            if delay > 0 and stop.wait(delay):
                return
            if stop.is_set():
                return
            try:
                sock.sendall(data[index:index + 1])
            except OSError:
                return

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def stop_it():
        stop.set()
        thread.join(timeout=5)

    return stop_it


def decode_message(raw):
    """
    Decode one message of the adb transport, independently of the client

    Args:
        raw (bytes): Header and payload of a message

    Returns:
        tuple: (command, arg0, arg1, length, checksum, magic, payload)
    """
    command, arg0, arg1, length, checksum, magic = MESSAGE_STRUCT.unpack(raw[:24])
    return command.to_bytes(4, 'little'), arg0, arg1, length, checksum, magic, raw[24:]


def packed(command, arg0, arg1, data=b'', magic=None, checksum=None):
    """
    Build one message the way a device builds it, for the tests of the client

    Args:
        command (bytes): Command name
        arg0 (int): First argument
        arg1 (int): Second argument
        data (bytes): Payload
        magic (int): Magic to write instead of the correct one
        checksum (int): Checksum to write instead of the correct one

    Returns:
        bytes: The message
    """
    return encode_message(command, arg0, arg1, data, magic=magic, checksum=checksum)


def sent_commands(sock):
    """
    Commands of the messages a socket stand-in recorded

    Args:
        sock (NullSock): Socket that recorded the messages

    Returns:
        list: Commands, in order
    """
    return [decode_message(raw)[0] for raw in sock.sent]


def buffered(stream):
    """
    Bytes waiting in the buffer of a stream

    Args:
        stream (AdbStreamTCP): Stream to read the buffer of

    Returns:
        bytes: Buffered output, in order
    """
    return b''.join(stream._chunks) + b''.join(stream._run)


def acknowledged(stream):
    """
    Acknowledgements a stream sent, as the number of writes each one covers

    Args:
        stream (AdbStreamTCP): Stream to read the record of

    Returns:
        list: Counts, in order
    """
    return [count for _, count in stream.protocol.acknowledged]


# The names the tests were written with, kept so a test body reads the same
# after the stand-ins moved out of the test module
_Protocol = ProtocolStub
_NullSock = NullSock
