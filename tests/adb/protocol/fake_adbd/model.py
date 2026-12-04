"""
The service semantics of a fake adbd, shared by both device layers.

A service is a name, an output and the moment its stream ends: `shell` is the
one this fake implements, and the two device layers of this package agree on it
here. The socket device adds the transport and the connection lifecycle, the
memory device answers a client without either. Neither of them owns a second
copy of this module's rules, so the two can not drift apart.

The module does not import `alasio.adb.protocol`: a mirror built on the code
under test would repeat the bugs of the client and could never catch one.
"""

import threading
from time import monotonic, sleep

from tests.adb.protocol.fake_adbd.wire import ADB_MAX_PAYLOAD, ADB_VERSION

# Packet ids of the shell protocol v2
SHELL_STDOUT = 1
SHELL_STDERR = 2
SHELL_EXIT = 3

# Banner of a device with shell_v2, in the format adbd sends it: the type of the
# peer, the properties and the features
DEFAULT_FEATURES = b'shell_v2,cmd,stat_v2,ls_v2,fixed_push_mkdir,apex,abb'
DEFAULT_BANNER = (
    b'device::ro.product.name=fake;ro.product.model=FAKE;'
    b'ro.product.device=fake;features=' + DEFAULT_FEATURES
)
# Banner of a device older than Android 7, which has no shell_v2 at all
LEGACY_FEATURES = b'cmd,stat_v2,ls_v2,fixed_push_mkdir,apex'
LEGACY_BANNER = (
    b'device::ro.product.name=legacy;ro.product.model=LEGACY;'
    b'ro.product.device=legacy;features=' + LEGACY_FEATURES
)


class ServiceRefused(Exception):
    """The device has no such service, adbd answers OPEN with CLSE."""


def split_service(service):
    """
    Split a service name the way adbd parses it.

    Args:
        service (str): Service name sent by the host, e.g. "shell,v2:echo hi"

    Returns:
        tuple: (name, options, command), the command is None when the service
            has no colon at all
    """
    name, sep, command = service.partition(':')
    if not sep:
        command = None
    parts = name.split(',')
    return parts[0], parts[1:], command


def shell_v2_stream(stdout=b'', stderr=b'', exitcode=0, frame_size=4096):
    """
    Frame the output of a command the way the shell protocol v2 does.

    Args:
        stdout (bytes): Bytes the command writes on its standard output
        stderr (bytes): Bytes the command writes on its standard error
        exitcode (int): Exit code of the command, one byte on the wire
        frame_size (int): Largest payload of one frame. Defaults to 4096.

    Returns:
        bytes: The framed stream, ending with the frame of the exit code
    """
    packets = []
    for packet_id, payload in ((SHELL_STDOUT, stdout), (SHELL_STDERR, stderr)):
        for start in range(0, len(payload), frame_size):
            piece = payload[start:start + frame_size]
            packets.append(bytes([packet_id]) + len(piece).to_bytes(4, 'little') + piece)
    packets.append(bytes([SHELL_EXIT]) + (1).to_bytes(4, 'little') + bytes([exitcode & 0xFF]))
    return b''.join(packets)


class ShellReply:
    """
    What the fake device answers to one shell command.
    """

    def __init__(self, stdout=b'', stderr=b'', exitcode=0, delay=0.0, close=True):
        """
        Args:
            stdout (bytes): Standard output of the command
            stderr (bytes): Standard error of the command
            exitcode (int): Exit code of the command, one byte on the wire
            delay (float): Seconds to sleep before answering. Defaults to 0.
            close (bool): True to close the stream after the answer, False to
                leave it open, so the host can time out on it
        """
        self.stdout = stdout
        self.stderr = stderr
        self.exitcode = exitcode
        self.delay = delay
        self.close = close


class ServiceSession:
    """
    One service the device created: the bytes it sends and how the stream ends.
    """

    def __init__(self, payload, close=True, delay=0.0):
        """
        Args:
            payload (bytes): Bytes the device sends on the stream
            close (bool): True to close the stream after the payload
            delay (float): Seconds to sleep before answering
        """
        self.payload = payload
        self.close = close
        self.delay = delay


def default_responder(command, shell_v2):
    """
    Answer a shell command that writes nothing and exits with 0.

    Args:
        command (str): Command the host sent
        shell_v2 (bool): True when the stream uses the shell protocol v2

    Returns:
        ShellReply: The answer of the device
    """
    return ShellReply()


class FakeAdbdModel:
    """
    The service-level behavior shared by the memory and socket devices.

    Attributes:
        banner (bytes): Payload of the CNXN answer of the device
        version (int): Protocol version in the CNXN answer
        max_payload (int): Payload the device advertises in its CNXN
        responder (callable): (command, shell_v2) -> ShellReply of a shell call
        refuse (callable): service -> True to answer OPEN with CLSE
        frame_size (int): Largest payload of one frame of shell_v2

    Recordings:
        opens (list): Service names of every OPEN, in order
        writes (list): Payloads of every WRTE of the host
        client_closes (list): (arg0, arg1) of every CLSE of the host
    """

    def __init__(self, banner=DEFAULT_BANNER, version=ADB_VERSION, max_payload=ADB_MAX_PAYLOAD,
                 responder=None, refuse=None, frame_size=4096):
        """
        Args:
            banner (bytes): Payload of the CNXN answer. Defaults to a device
                with shell_v2.
            version (int): Protocol version of the CNXN answer. Defaults to
                0x01000000.
            max_payload (int): Payload the device accepts and advertises.
                Defaults to ADB_MAX_PAYLOAD.
            responder (callable): (command, shell_v2) -> ShellReply. Defaults to
                a command that writes nothing and exits with 0.
            refuse (callable): service -> bool, True to refuse the service the
                way adbd refuses one it can not create. Defaults to None, which
                accepts every service.
            frame_size (int): Largest payload of one frame of shell_v2.
                Defaults to 4096.
        """
        self.banner = banner
        self.version = version
        self.max_payload = max_payload
        self.responder = responder if responder is not None else default_responder
        self.refuse = refuse
        self.frame_size = frame_size

        # service-level recordings
        self.opens = []
        self.writes = []
        self.client_closes = []
        self._lock = threading.RLock()
        self._remote_id = 1000

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self):
        """Release the service-level resources of the device."""

    def wait_for(self, predicate, timeout=5, message=None):
        """
        Wait until a recording of the device satisfies a predicate.

        Args:
            predicate (callable): None-ary callable, True when the state is the
                one the test waits for
            timeout (float): Seconds to wait. Defaults to 5.
            message (str): Message of the assertion. Defaults to None.

        Returns:
            bool: True when the predicate held before the timeout

        Raises:
            AssertionError: When the predicate never held
        """
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return True
            sleep(0.002)
        assert predicate(), message or 'the device never reached the expected state'
        return True

    def accepts(self, service):
        """
        Check whether the device creates a service.

        Args:
            service (str): Service name of the OPEN

        Returns:
            bool: True when the device accepts the service
        """
        if self.refuse is None:
            return True
        return not self.refuse(service)

    def record_open(self, service):
        """
        Record one OPEN, including a service the device later refuses.

        Args:
            service (str): Service name of the OPEN, without its null byte
        """
        with self._lock:
            self.opens.append(service)

    def open_service(self, service):
        """
        Build the answer of one service, or refuse it.

        Args:
            service (str): Service name of the OPEN, without its null byte

        Returns:
            ServiceSession: The bytes to send and how the stream ends

        Raises:
            ServiceRefused: When the device has no such service
        """
        if not self.accepts(service):
            raise ServiceRefused(service)
        name, options, command = split_service(service)
        if name != 'shell':
            # osap, abb, sync and exec are services of their own, this device
            # only mirrors the shell
            raise ServiceRefused(service)
        reply = self.responder(command, 'v2' in options)
        if 'v2' in options:
            payload = shell_v2_stream(reply.stdout, reply.stderr, reply.exitcode, self.frame_size)
        else:
            # a shell without v2 has no channel for the standard error, adbd
            # merges both into the output of the stream
            payload = reply.stdout + reply.stderr
        return ServiceSession(payload, close=reply.close, delay=reply.delay)

    def record_write(self, data):
        """
        Record one WRTE of the host.

        Args:
            data (bytes): Payload of the write

        Returns:
            int: Number of writes the device received so far
        """
        with self._lock:
            self.writes.append(data)
            return len(self.writes)

    def record_client_close(self, local_id, remote_id):
        """
        Record one CLSE of the host.

        Args:
            local_id (int): Stream id of the host
            remote_id (int): Stream id of the device
        """
        with self._lock:
            self.client_closes.append((local_id, remote_id))

    def _allocate_remote_id(self):
        """
        Allocate the id of the next stream of the device.

        Returns:
            int: The stream id this device gives the next service
        """
        with self._lock:
            self._remote_id += 1
            return self._remote_id
