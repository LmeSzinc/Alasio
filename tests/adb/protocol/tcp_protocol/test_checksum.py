"""
The checksum field across the versions of the transport.

From 0x01000001 on the field is optional: a device of that version sends 0
instead of the sum of the payload, and the receiver skips the check before it
computes anything. This file pins both directions of that rule.
"""

import socket

import pytest

import alasio.adb.protocol.tcp_protocol as tcp_protocol
from alasio.adb.protocol.const import (
    ADB_MAX_PAYLOAD, ADB_VERSION, ADB_VERSION_SKIP_CHECKSUM, CNXN, OKAY, OPEN, WRTE, AdbMessageInvalid, ShellResult
)
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd
from tests.adb.protocol.tcp_protocol.helpers import packed

pytestmark = [
    pytest.mark.parallel,
]


# The builtin the module under test calls for the checksum of a payload, kept
# before a test replaces the name inside the module
_BUILTIN_SUM = sum


def counting_sum(calls):
    """
    Build a sum() that records the length of every bytes handed to it.

    The module computes the checksum of a payload with sum(). A test replaces
    the name inside the module with this one, to tell whether the pass over the
    payload happened at all.

    Args:
        calls (list): List the lengths are appended to

    Returns:
        callable: A sum() that records the call and adds up
    """

    def counted(iterable, *args):
        calls.append(len(iterable))
        return _BUILTIN_SUM(iterable, *args)

    return counted


class TestChecksumVersion:
    """The checksum field of the version that does not require one

    From 0x01000001 on the checksum is optional: a device of that version sends
    0 instead of the sum of the payload, and the receiver skips the check before
    it computes anything. Version 0x01000000 has no such right: an old adbd that
    sends 0 is a device that computed nothing. The host plays by the same rule
    on the way out, where the sum is a pass over every payload of the connection
    that the device would only ignore.
    """

    @staticmethod
    def recv_one(version, message):
        """
        Receive one message of a socket pair, as a connection of a version

        Args:
            version (int): Protocol version of the connection
            message (bytes): Bytes the device sends

        Returns:
            tuple: (payload of the message, protocol of the receive)
        """
        protocol = AdbProtocolTCP()
        protocol._protocol_version = version
        reader, writer = socket.socketpair()
        writer.sendall(message)
        try:
            _, arg0, _, payload = protocol.message_recv(reader)
        finally:
            reader.close()
            writer.close()
        return payload, protocol

    def test_the_client_speaks_the_version_that_may_skip_it(self):
        """The CNXN carries 0x01000001, a modern device then stops summing"""
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert adbd.client_version == ADB_VERSION
                assert client._protocol_version == ADB_VERSION_SKIP_CHECKSUM
            finally:
                client.disconnect()

        assert ADB_VERSION >= ADB_VERSION_SKIP_CHECKSUM

    def test_the_connection_uses_the_lower_of_the_two_versions(self):
        """An old device answers with its own version, the connection keeps it

        The checksum of that connection is mandatory in both directions.
        """
        with FakeAdbd() as adbd:
            assert adbd.version == 0x01000000
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert client._protocol_version == 0x01000000
            finally:
                client.disconnect()

    def test_a_device_that_sends_no_checksum(self):
        """A device of 0x01000001 that leaves the field at 0 is accepted"""
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM,
                      responder=lambda command, shell_v2: ShellReply(stdout=b'x\n')) as adbd:
            adbd.zero_checksum = True
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 2
            client.connect()
            try:
                assert client._protocol_version == ADB_VERSION_SKIP_CHECKSUM
                with client.open_stream('shell,v2:echo x') as stream:
                    result = ShellResult.from_shell_v2(stream.recv_until_close(timeout=5))
                assert result.stdout == b'x\n'
            finally:
                client.disconnect()

    def test_a_checksum_of_that_version_is_not_verified(self):
        """A wrong checksum of a connection that may omit it is not an error

        The field proves nothing there, so the value is never read. The bytes
        are still covered by the checksum of TCP.
        """
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM,
                      responder=lambda command, shell_v2: ShellReply(stdout=b'x\n')) as adbd:
            adbd.fault_on_reply = 'bad_checksum'
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 2
            client.connect()
            try:
                with client.open_stream('shell,v2:echo x') as stream:
                    result = ShellResult.from_shell_v2(stream.recv_until_close(timeout=5))
                assert result.stdout == b'x\n'
            finally:
                client.disconnect()

    def test_the_sum_is_not_computed_for_that_version(self, monkeypatch):
        """The branch is taken before the sum, not after it

        Computing the sum of a payload and then ignoring it costs the same as
        the check, a pass over every byte of every message of the connection.
        """
        calls = []
        monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)

        payload, protocol = self.recv_one(ADB_VERSION_SKIP_CHECKSUM,
                                          packed(WRTE, 1, 1, b'hello', checksum=0xDEADBEEF))

        assert payload == b'hello'
        assert calls == []
        assert protocol._protocol_version == ADB_VERSION_SKIP_CHECKSUM

    def test_the_sum_is_computed_for_an_old_version(self, monkeypatch):
        """The payload of a connection that requires it is summed and checked"""
        calls = []
        monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)

        payload, _ = self.recv_one(0x01000000, packed(WRTE, 1, 1, b'hello'))

        assert payload == b'hello'
        assert calls == [5]

    def test_an_old_device_may_not_skip_the_checksum(self):
        """A device of 0x01000000 that sends 0 is refused"""
        with pytest.raises(AdbMessageInvalid) as e:
            self.recv_one(0x01000000, packed(WRTE, 1, 1, b'hello', checksum=0))

        assert 'Checksum' in str(e.value)

    def test_the_sum_of_a_sent_message_is_skipped_on_that_version(self, monkeypatch):
        """The messages of a modern connection carry 0 instead of the sum

        Every write of the connection would pay a pass over its payload for a
        field the device reads nothing in.
        """
        calls = []
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM,
                      responder=lambda command, shell_v2: ShellReply(stdout=b'x\n')) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 2
            client.connect()
            try:
                assert client._send_checksum is False
                monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)
                with client.open_stream('shell,v2:echo x') as stream:
                    assert stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        assert calls == []
        assert adbd.violations == []

    def test_the_sum_of_a_large_write_is_skipped_on_that_version(self, monkeypatch):
        """A write of 128 KiB carries 0 as well, not only a small message"""
        calls = []
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM,
                      responder=lambda command, shell_v2: ShellReply(close=False)) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 2
            client.connect()
            try:
                with client.open_stream('shell,v2:cat') as stream:
                    monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)
                    client.sendto_stream(stream, b'x' * (128 * 1024))
            finally:
                client.disconnect()

        assert calls == []
        assert adbd.violations == []

    def test_the_sum_of_a_sent_message_is_computed_on_an_old_version(self, monkeypatch):
        """A device of 0x01000000 verifies the field, the client fills it in"""
        calls = []
        service = 'shell,v2:echo x'
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'x\n')) as adbd:
            assert adbd.version == 0x01000000
            client = AdbProtocolTCP(port=adbd.port)
            client.timeout = 2
            client.connect()
            try:
                assert client._send_checksum is True
                monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)
                with client.open_stream(service) as stream:
                    assert stream.recv_until_close(timeout=5)
            finally:
                client.disconnect()

        # the OPEN carries the sum of its service name, the device reads it
        assert len(service.encode() + b'\x00') in calls
        assert adbd.violations == []

    def test_the_handshake_carries_the_sum_on_every_version(self, monkeypatch):
        """The version of the device is unknown when the CNXN leaves the host

        A device of 0x01000001 would not read the field, an old one refuses a
        CNXN without it, and nothing tells the two apart before the answer.
        """
        calls = []
        monkeypatch.setattr(tcp_protocol, 'sum', counting_sum(calls), raising=False)

        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM) as adbd:
            client = AdbProtocolTCP(port=adbd.port)
            client.connect()
            try:
                assert client._send_checksum is False
            finally:
                client.disconnect()

        # the banner of the CNXN, and only it
        assert calls == [len(adbd.hello)]

    def test_the_flag_follows_the_device_of_the_new_connection(self):
        """A reconnect to an older device sums again

        The version of a connection is remembered on the object, a device on
        the same address may answer with another one at the next connect.
        """
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM) as modern, FakeAdbd() as old:
            client = AdbProtocolTCP(port=modern.port)
            client.timeout = 2
            client.connect()
            try:
                assert client._send_checksum is False
            finally:
                client.disconnect()

            client.port = old.port
            client.connect()
            try:
                assert client._protocol_version == 0x01000000
                assert client._send_checksum is True
            finally:
                client.disconnect()

    def test_an_old_device_with_a_wrong_checksum(self):
        """A device of 0x01000000 that sends a wrong checksum is refused"""
        with pytest.raises(AdbMessageInvalid) as e:
            self.recv_one(0x01000000, packed(WRTE, 1, 1, b'hello', checksum=0x1))

        assert 'Checksum' in str(e.value)

    def test_a_handshake_of_an_old_device_without_checksum(self):
        """The version of the CNXN itself decides, not the one stored

        An old device that answers with version 0x01000000 and a checksum of 0
        is refused even before the connection version is set.
        """
        protocol = AdbProtocolTCP()
        protocol._protocol_version = ADB_VERSION_SKIP_CHECKSUM
        reader, writer = socket.socketpair()
        writer.sendall(packed(CNXN, 0x01000000, ADB_MAX_PAYLOAD, b'device::features=shell_v2', checksum=0))
        try:
            with pytest.raises(AdbMessageInvalid):
                protocol.message_recv(reader)
        finally:
            reader.close()
            writer.close()

    def test_a_handshake_of_a_new_device_without_checksum(self):
        """A banner of 0x01000001 without a checksum is the normal answer"""
        payload, _ = self.recv_one(
            ADB_VERSION_SKIP_CHECKSUM,
            packed(CNXN, ADB_VERSION_SKIP_CHECKSUM, ADB_MAX_PAYLOAD, b'device::features=shell_v2', checksum=0),
        )

        assert payload == b'device::features=shell_v2'

    def test_a_modern_device_accepts_a_zero_checksum_from_the_host(self):
        """The field is optional in both directions on such a connection

        Verified against a real device: adbd of 0x01000001 answered a CNXN, an
        OPEN and a WRTE whose checksum field is 0. The fake device must accept
        them too, or it would be stricter than the device it mirrors and a test
        would keep a host from using the same right.
        """
        with FakeAdbd(version=ADB_VERSION_SKIP_CHECKSUM) as adbd:
            reader = AdbProtocolTCP()
            sock = socket.create_connection(('127.0.0.1', adbd.port), timeout=5)
            try:
                sock.sendall(packed(CNXN, ADB_VERSION_SKIP_CHECKSUM, ADB_MAX_PAYLOAD,
                                    b'host::features=shell_v2', checksum=0))
                command, _, _, _ = reader.message_recv(sock)
                assert command == CNXN

                sock.sendall(packed(OPEN, 1, 0, b'shell,v2:echo hi\x00', checksum=0))
                command, _, _, _ = reader.message_recv(sock)
                assert command == OKAY
            finally:
                sock.close()

        assert adbd.violations == []
        assert adbd.opens == ['shell,v2:echo hi']
