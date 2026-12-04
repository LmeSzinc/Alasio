"""
The handshake of a connection and the address it is opened to.

A connect either ends in a CNXN of a device or in an error that names what went
wrong: a refused port, an address that does not resolve, a peer that is not an
adbd.
"""

import socket
import time

import pytest

import alasio.adb.protocol.keygen as keygen
import alasio.adb.protocol.tcp_protocol as tcp_protocol
from alasio.adb.protocol.const import (
    ADB_MAX_PAYLOAD, ADB_MAX_PAYLOAD_V1, ADB_VERSION, ADB_VERSION_SKIP_CHECKSUM, AdbAddressInvalid, AdbAuthKeyMissing,
    AdbConnectionFailed, AdbConnectionTimeout, AdbMessageInvalid
)
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from tests.adb.protocol.fake_adbd.socket import FakeAdbd

pytestmark = [
    pytest.mark.parallel,
]


class TestHandshake:
    """The handshake of a real connection and the payload it advertises"""

    def test_the_handshake_of_a_real_connection(self):
        """The CNXN the client sends advertises the version and the features"""
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                hello = adbd.hello
                version = adbd.client_version
                max_payload = adbd.client_max_payload
            finally:
                client.disconnect()

        assert hello.startswith(b'host::features=')
        assert b'shell_v2' in hello
        assert version == ADB_VERSION
        assert version >= ADB_VERSION_SKIP_CHECKSUM
        assert max_payload == ADB_MAX_PAYLOAD

    def test_the_max_payload_of_the_device_is_the_send_limit(self):
        """The client never sends more than the device advertised"""
        with FakeAdbd(max_payload=4096) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert client._max_payload == 4096
            finally:
                client.disconnect()

    def test_a_device_that_advertises_more_than_we_accept(self):
        """The payload we advertise caps what we accept, not the device"""
        with FakeAdbd(max_payload=1024 * 1024) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert client._max_payload == ADB_MAX_PAYLOAD
            finally:
                client.disconnect()

    def test_a_device_that_declares_no_payload(self):
        """A CNXN of 0 is an adbd of the first protocol, which reads 4096

        An old adbd does not fill the field at all. Reading the 0 as a limit
        would make the client fall back to 256KB, more than that device reads
        in one message.
        """
        with FakeAdbd(max_payload=0) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert client._max_payload == ADB_MAX_PAYLOAD_V1
            finally:
                client.disconnect()


class TestConnectFailure:
    """The handshake that does not end in a CNXN"""

    def test_a_refused_connect(self, monkeypatch):
        """A connect the system refuses is reported as refused, not as a timeout

        socket.timeout is an OSError, a handler that catches OSError first would
        report a refused connection as a slow one. The OS itself is not used to
        raise it: a firewall that drops the SYN of a dead loopback port answers
        with a timeout, which is a property of the machine and not of adb.
        """

        class RefusingSocket:
            """A socket whose connect is refused, the way a dead port answers"""

            def __init__(self, *args, **kwargs):
                pass

            def settimeout(self, value):
                pass

            def setsockopt(self, *args):
                pass

            def connect(self, address):
                raise ConnectionRefusedError(10061, 'No connection could be made')

            def close(self):
                pass

            def shutdown(self, how):
                pass

        monkeypatch.setattr(tcp_protocol.socket, 'socket', RefusingSocket)
        client = AdbProtocolTCP(port=5555)
        client.timeout = 1

        with pytest.raises(ConnectionRefusedError):
            client.connect()

        assert client._sock is None

    def test_a_device_that_echoes_the_handshake(self):
        """A port that reflects what it reads is not an adbd behind a CNXN

        A local echo service, or a proxy forwarded to itself, sends the CNXN of
        the host back. A handshake that only reads the command word accepts it,
        and every command behind it times out on a connection that reports
        itself as healthy.
        """
        with FakeAdbd() as adbd:
            adbd.echo_handshake = True
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbMessageInvalid) as e:
                client.connect()

        assert 'CNXN of the host' in str(e.value)
        assert client.is_connected is False
        assert client._sock is None
        assert client.features.features == []
        assert adbd.connections == 1

    def test_a_device_that_never_answers(self):
        """A silent device is a timeout, not a closed connection

        socket.timeout is an OSError, a handler that catches OSError first
        reports a slow device as a closed one.
        """
        with FakeAdbd() as adbd:
            adbd.silent = True
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 0.3

            with pytest.raises(AdbConnectionTimeout):
                client.connect()

        assert client._sock is None

    def test_a_device_that_drips_the_handshake(self):
        """A peer that dribbles the banner is given up on at the timeout

        The timeout of a read used to be counted per recv() call, so a peer
        that sent a byte just before each one held connect() for as long as
        the handshake is long, and the callers of the connection behind it.
        """
        with FakeAdbd(banner=b'device::features=shell_v2') as adbd:
            # 24 bytes of header and 25 bytes of banner, a byte per 0.05s,
            # which is 2.4s for a timeout of 0.2s
            adbd.drip = 0.05
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 0.2

            start = time.perf_counter()
            with pytest.raises(AdbConnectionTimeout):
                client.connect()
            elapsed = time.perf_counter() - start

        assert elapsed < 1.0
        assert client._sock is None

    def test_a_connect_that_times_out(self, monkeypatch):
        """The connect itself is bounded by the timeout of the connection"""
        calls = []

        class TimeoutSocket:
            """A socket whose connect times out, the way an unreachable host does"""

            def __init__(self, *args, **kwargs):
                calls.append('socket')

            def settimeout(self, value):
                calls.append(value)

            def setsockopt(self, *args):
                pass

            def connect(self, address):
                raise socket.timeout('timed out')

            def close(self):
                pass

            def shutdown(self, how):
                pass

        monkeypatch.setattr(tcp_protocol.socket, 'socket', TimeoutSocket)
        client = AdbProtocolTCP(host='192.0.2.1', port=5555)
        client.timeout = 0.2

        with pytest.raises(AdbConnectionTimeout):
            client.connect()

        assert client._sock is None
        # the timeout was set before the connect, which is what bounds it
        assert calls == ['socket', 0.2]

    def test_a_device_that_requires_authentication_without_a_key(self, monkeypatch):
        """A secure device fails the connect when this user has no adb key"""

        def no_key():
            raise AdbAuthKeyMissing('No adb key at /nonexistent')

        monkeypatch.setattr(keygen, 'load_user_key', no_key)
        with FakeAdbd() as adbd:
            adbd.auth_required = True
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1

            with pytest.raises(AdbAuthKeyMissing):
                client.connect()

        assert adbd.auth_challenges == 1
        assert client._sock is None

    def test_a_failed_handshake_leaves_no_state(self):
        """The features and the payload of a dead handshake are the defaults"""
        with FakeAdbd() as adbd:
            adbd.fault_on_reply = 'bad_magic'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 1
            client._max_payload = 42
            client.features = 'stale'

            with pytest.raises(AdbMessageInvalid):
                client.connect()

        assert client._max_payload == ADB_MAX_PAYLOAD
        assert client.features.features == []

    def test_a_device_of_another_protocol_version(self):
        """The version of the device is not checked, the checksum is"""
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                with client.open_stream('shell:x') as stream:
                    assert stream.recv_until_close(timeout=5) == b''
            finally:
                client.disconnect()

        assert adbd.violations == []


class TestAddress:
    """The address forms connect() accepts

    The transport is TCP, so every address the OS can be asked for works: a
    name that answers with both families, an IPv6 literal, and a host with the
    blanks a copy out of a config leaves around it.
    """

    def test_an_ipv6_device(self):
        """A device on an IPv6 literal is reached, handshake and command"""
        try:
            adbd = FakeAdbd(host='::1')
        except OSError as e:
            pytest.skip(f'this machine has no IPv6 loopback: {e}')

        with adbd:
            client = AdbProtocolTCP('::1', adbd.port)
            client.connect()
            try:
                assert client.is_connected is True
                with client.open_stream('shell:echo') as stream:
                    assert stream.recv_until_close(timeout=5) == b''
            finally:
                client.disconnect()

        assert adbd.connections == 1
        assert adbd.violations == []

    def test_the_blanks_around_the_host_are_dropped(self):
        """A host copied with the blanks of a config still reaches the device

        The resolver reads the blank as part of the name and answers
        `getaddrinfo failed` for a host that is otherwise right there.
        """
        with FakeAdbd() as adbd:
            client = AdbProtocolTCP(f'  {adbd.host}\t', adbd.port)
            assert client.host == adbd.host
            client.connect()
            try:
                assert client.is_connected is True
            finally:
                client.disconnect()

    def test_a_host_that_does_not_resolve(self, monkeypatch):
        """A name the resolver does not know is an address error, not a timeout"""

        def fail(*args, **kwargs):
            raise socket.gaierror(11001, 'getaddrinfo failed')

        monkeypatch.setattr(tcp_protocol.socket, 'getaddrinfo', fail)
        client = AdbProtocolTCP('no-such-host.invalid', 5555)

        with pytest.raises(AdbAddressInvalid) as e:
            client.connect()

        assert "Can not resolve no-such-host.invalid:5555" in str(e.value)
        assert '11001' in str(e.value)
        assert client.is_connected is False
        assert client._sock is None

    def test_an_empty_host(self):
        """An empty host is a wrong address, not a wait on every interface"""
        client = AdbProtocolTCP('  ', 5555)

        with pytest.raises(AdbAddressInvalid) as e:
            client.connect()

        assert 'Invalid address :5555' in str(e.value)
        assert 'the host is empty' in str(e.value)
        assert client._sock is None

    def test_a_name_the_resolver_can_not_carry(self):
        """A host the idna codec refuses is an address error, not a UnicodeError

        The resolver encodes a name with idna before it asks the DNS, and a
        label over 63 characters fails that encoding.
        """
        client = AdbProtocolTCP('a' * 64, 5555)

        with pytest.raises(AdbAddressInvalid) as e:
            client.connect()

        assert 'label too long' in str(e.value)
        assert client._sock is None

    def test_a_port_that_does_not_fit_the_field(self, monkeypatch):
        """A port the resolver refuses is an address error too

        getaddrinfo raises OverflowError for a port outside of 0-65535 on
        Linux and macOS, while Windows wraps it: a wrong address must not
        escape as a bare OverflowError.
        """

        def fail(*args, **kwargs):
            raise OverflowError('port must be 0-65535')

        monkeypatch.setattr(tcp_protocol.socket, 'getaddrinfo', fail)
        client = AdbProtocolTCP('127.0.0.1', 99999)

        with pytest.raises(AdbAddressInvalid) as e:
            client.connect()

        assert 'Invalid address 127.0.0.1:99999' in str(e.value)
        assert '0-65535' in str(e.value)
        assert client._sock is None

    def test_a_network_that_carries_no_connection(self, monkeypatch):
        """An OS error of the connect is a failed connection, not a closed one"""

        class UnreachableSocket:
            """A socket whose network does not carry the connect"""

            def __init__(self, *args, **kwargs):
                pass

            def settimeout(self, value):
                pass

            def connect(self, address):
                raise OSError(10051, 'A socket operation was attempted to an unreachable network')

            def close(self):
                pass

        monkeypatch.setattr(tcp_protocol.socket, 'socket', UnreachableSocket)
        client = AdbProtocolTCP('127.0.0.1', 5555)

        with pytest.raises(AdbConnectionFailed) as e:
            client.connect()

        assert '10051' in str(e.value)
        assert 'unreachable' in str(e.value)
        assert client.is_connected is False
        assert client._sock is None
