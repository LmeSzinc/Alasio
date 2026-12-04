"""
A fake adbd that answers in memory: the client side of the service model.

The device of this module has no listener, no thread and no connection: a
service is answered the moment it is opened, and the bytes of a reply are
handed to the caller as they are. That is what the tests of a high level client
use, `AdbTCP.shell()`, `props` and `sdk_ver`, because they are about what the
client does with an answer and not about the wire that carried it.

The service semantics are not repeated here: `FakeAdbdMemory` is a
`FakeAdbdModel`, the same base class the socket device of this package extends,
so both devices answer a service the same way. The wire, the handshake, AUTH
and the connection lifecycle have no counterpart here on purpose, see
`fake_adbd.socket` for those.

Unlike the other modules of this package this one imports `alasio.adb.protocol`:
it is a stand-in for the client's transport, not a mirror of the protocol, so it
may use the client's own types and exceptions.
"""

from alasio.adb.protocol.cnxn import DeviceFeatures
from alasio.adb.protocol.const import (
    ADB_STREAM_RECV_BUFFER_SIZE, AdbConnectionClosed, AdbStreamClosed, AdbStreamTimeout
)
from alasio.adb.protocol.tcp import AdbTCP
from tests.adb.protocol.fake_adbd.model import FakeAdbdModel, ServiceRefused


class MemoryStream:
    """
    One opened stream of the memory device.

    The external surface is the one of `AdbStreamTCP`: a caller reads it until
    the device closes it, takes what it holds, and closes it with the block it
    was opened in.
    """

    def __init__(self, local_id, remote_id, service, device, session):
        """
        Args:
            local_id (int): Stream id of the client
            remote_id (int): Stream id of the device
            service (str): Service name of the stream
            device (FakeAdbdMemory): Device that answers the stream
            session (ServiceSession): Answer of the device
        """
        self.local_id = local_id
        self.remote_id = remote_id
        self.service = service
        self.state = 'opened'
        self.aborted = False
        self._device = device
        self._session = session
        self._payload = session.payload

    def __str__(self):
        return (f'{self.__class__.__name__}(remote_id={self.remote_id}, local_id={self.local_id}, '
                f'state={self.state}, service={self.service})')

    __repr__ = __str__

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            self.close()
        except (AdbConnectionClosed, AdbStreamTimeout):
            # a close that fails must not replace the error of the block
            if exc_type is None:
                raise

    def recv_until_close(self, timeout=20):
        """
        Return the answer of the device once the stream ended.

        The wait is modeled by its result, not by the clock: a reply that takes
        longer than the timeout is reported as a timeout at once, and the bytes
        stay here for a later call. A stream the device leaves open times out as
        well, which is what a caller that does not read `take_data()` sees.

        Args:
            timeout (int | float): Seconds the caller is willing to wait.
                Defaults to 20.

        Returns:
            bytes: Everything the device sent

        Raises:
            AdbStreamTimeout: When the reply does not arrive in time, or when
                the device leaves the stream open
            AdbConnectionClosed: When the client disconnected under the stream
        """
        if self.aborted:
            raise AdbConnectionClosed(f'Connection lost while receiving the stream: {self}')
        if self.state == 'closed':
            return b''
        if timeout < self._session.delay:
            raise AdbStreamTimeout('Timeout when receiving stream until close')
        if not self._session.close:
            # the device sent its output and kept the stream open: the bytes
            # stay for take_data(), a read until close can not return them
            raise AdbStreamTimeout('Timeout when receiving stream until close')
        data = self._payload
        self._payload = b''
        self.state = 'closed'
        return data

    def take_data(self):
        """
        Take the bytes the device sent and let a later read start after them.

        Returns:
            bytes: Everything held, empty bytes for nothing
        """
        data = self._payload
        self._payload = b''
        return data

    def close(self):
        """Close the stream the way the client closes one on the wire."""
        if self.state == 'closed':
            return
        if not self.remote_id:
            return
        self._device.record_client_close(self.local_id, self.remote_id)
        self.state = 'closed'


class MemoryAdbTCP(AdbTCP):
    """
    An `AdbTCP` whose transport is a `FakeAdbdMemory` instead of a socket.

    The methods that would touch a socket are replaced; everything else, the
    shell fallback of an old device and the cached properties included, is the
    production code the test is about.
    """

    def __init__(self, device, host='memory', port=0):
        """
        Args:
            device (FakeAdbdMemory): Device that answers this client
            host (str): Address reported by the object, kept for a log line
            port (int): Port reported by the object, kept for a log line
        """
        super().__init__(host=host, port=port)
        self._device = device
        self._connected = False
        self._streams = []
        self.features = DeviceFeatures.from_cnxn(device.banner)

    def connect(self):
        """Mark the client connected, a second call is a no-op."""
        self._connected = True

    def disconnect(self):
        """Release the streams and mark the client disconnected."""
        self._connected = False
        for stream in self._streams:
            stream.aborted = True
            stream.state = 'closed'
        self._streams = []

    @property
    def is_connected(self):
        """
        Whether the client can answer a call.

        Returns:
            bool: True between connect() and disconnect()
        """
        return self._connected

    def _require_connected(self):
        """
        Refuse a call on a client that was not connected.

        Raises:
            AdbConnectionClosed: When the client is not connected
        """
        if not self._connected:
            raise AdbConnectionClosed(f'Not connected to {self.host}:{self.port}, call connect() first')

    def open_stream(self, service, recv_buffer_size=ADB_STREAM_RECV_BUFFER_SIZE):
        """
        Open a service of the memory device.

        Args:
            service (str): Command like "shell:echo hello"
            recv_buffer_size (int): Bytes of output to buffer, accepted for the
                same call shape as the socket client. The memory device answers
                in one go, so no back pressure is modeled

        Returns:
            MemoryStream: The opened stream

        Raises:
            ValueError: When the buffer size is not positive, or the service
                name contains a null byte
            AdbConnectionClosed: When the client is not connected
            AdbStreamClosed: When the device refuses the service
        """
        if recv_buffer_size <= 0:
            raise ValueError(f'Receive buffer size must be positive: {recv_buffer_size}')
        if '\x00' in service:
            raise ValueError(f'Service name can not contain a null byte: {service!r}')
        self._require_connected()

        self._device.record_open(service)
        try:
            session = self._device.open_service(service)
        except ServiceRefused:
            raise AdbStreamClosed(f'Device refused the service: {service}') from None
        stream = MemoryStream(
            local_id=self._stream_id_allocate(),
            remote_id=self._device.allocate_remote_id(),
            service=service,
            device=self._device,
            session=session,
        )
        self._streams.append(stream)
        return stream

    def sendto_stream(self, stream, data):
        """
        Write data to a stream, a chunk per payload the device accepts.

        Args:
            stream (MemoryStream): Open stream to write
            data (bytes): Data to write, empty data sends nothing

        Raises:
            AdbConnectionClosed: When the client is not connected
            AdbStreamClosed: When the stream is not open any more
        """
        self._require_connected()
        if stream.state != 'opened':
            raise AdbStreamClosed(f'Cannot send to a stream in state {stream.state}: {stream}')
        if not stream.remote_id:
            raise AdbStreamClosed(f'Cannot send to a stream without remote_id: {stream}')

        chunk_size = self._device.max_payload
        for start in range(0, len(data), chunk_size):
            self._device.record_write(data[start:start + chunk_size])


class FakeAdbdMemory(FakeAdbdModel):
    """
    A device that answers services in memory, without a socket or a thread.

    The switches and recordings are the ones of `FakeAdbdModel`: a responder, a
    refusal and the list of services opened, writes received and streams the
    client closed.
    """

    def client(self):
        """
        Build a client wired to this device.

        Returns:
            MemoryAdbTCP: Client that answers through this device
        """
        return MemoryAdbTCP(self)

    def allocate_remote_id(self):
        """
        Allocate the id of the next stream of the device.

        Returns:
            int: The stream id this device gives the next service
        """
        return self._allocate_remote_id()
