"""
The memory device: a service answered without a socket or a thread.

The device is a `FakeAdbdModel` whose client is a `MemoryAdbTCP`, a `AdbTCP`
whose transport methods are replaced. These tests pin the replacement alone:
the service answered, the records kept and the absence of anything that needs a
port.
"""

import socket

import pytest

from alasio.adb.protocol.const import AdbConnectionClosed, AdbStreamClosed, AdbStreamTimeout, ShellResult
from tests.adb.protocol.fake_adbd.memory import FakeAdbdMemory, MemoryAdbTCP
from tests.adb.protocol.fake_adbd.model import DEFAULT_BANNER, LEGACY_BANNER, ShellReply

pytestmark = [
    pytest.mark.parallel,
]

GETPROP = b'[ro.build.version.sdk]: [32]\n[ro.product.brand]: [HUAWEI]\n'


class TestShell:
    """A command through the high level client, answered in memory"""

    def test_the_three_channels_of_a_shell_v2_command(self):
        """stdout, stderr and the exit code come back separated"""
        reply = ShellReply(stdout=b'out\n', stderr=b'err\n', exitcode=42)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                result = client.shell('cmd')

        assert result == ShellResult(stdout=b'out\n', stderr=b'err\n', exitcode=42, shell_v2=True)
        assert adbd.opens == ['shell,v2:cmd']

    def test_a_command_without_output(self):
        """A silent command is an empty result, not a timeout"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                result = client.shell('true')

        assert result == ShellResult(stdout=b'', stderr=b'', exitcode=0, shell_v2=True)

    def test_the_merged_output_of_a_legacy_device(self):
        """A device without shell_v2 merges the channels and has no exit code"""
        reply = ShellReply(stdout=b'out\n', stderr=b'err\n', exitcode=3)
        with FakeAdbdMemory(banner=LEGACY_BANNER, responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                assert client.features.shell_v2 is False
                result = client.shell('mix')

        assert adbd.opens == ['shell:mix']
        assert result == ShellResult(stdout=b'out\nerr\n', stderr=b'', exitcode=0, shell_v2=False)

    def test_shell_v2_can_be_turned_off(self):
        """A caller may ask for the plain shell on a modern device"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                client.shell('echo hi', shell_v2=False)

        assert adbd.opens == ['shell:echo hi']

    def test_a_device_without_the_feature_uses_the_plain_shell(self):
        """The feature list of the banner decides, not the version"""
        banner = b'device::ro.product.name=x;features=cmd,stat_v2'
        with FakeAdbdMemory(banner=banner) as adbd:
            with adbd.client() as client:
                client.shell('echo hi')

        assert adbd.opens == ['shell:echo hi']

    def test_the_timeout_of_the_call_is_the_timeout_of_the_read(self):
        """A reply that takes longer than the call times out"""
        reply = ShellReply(stdout=b'late', delay=1.0)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                with pytest.raises(AdbStreamTimeout):
                    client.shell('slow', timeout=0.1)

    def test_a_command_that_writes_a_lot(self):
        """The payload is handed back whole, whatever its size"""
        payload = bytes(range(256)) * 300
        with FakeAdbdMemory(responder=lambda command, shell_v2: ShellReply(stdout=payload)) as adbd:
            with adbd.client() as client:
                result = client.shell('cat big')

        assert result.stdout == payload

    def test_the_properties_of_the_device(self):
        """getprop is answered by the same service model"""
        with FakeAdbdMemory(responder=lambda command, shell_v2: ShellReply(stdout=GETPROP)) as adbd:
            with adbd.client() as client:
                props = client.props
                assert props.get_int('ro.build.version.sdk') == 32
                assert props.get_str('ro.product.brand') == 'HUAWEI'
                assert client.props is props

        assert adbd.opens == ['shell:getprop']


class TestRefusal:
    """A service the device does not create"""

    def test_a_refused_shell(self):
        """A refusal reaches the caller as a closed stream"""
        with FakeAdbdMemory(refuse=lambda service: True) as adbd:
            with adbd.client() as client:
                with pytest.raises(AdbStreamClosed):
                    client.shell('echo hi')

        assert adbd.opens == ['shell,v2:echo hi']

    def test_a_service_the_device_does_not_know(self):
        """The device only mirrors the shell here"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                with pytest.raises(AdbStreamClosed):
                    client.open_stream('sync:send')


class TestStream:
    """The stream object of the memory device"""

    def test_an_empty_command_returns_empty_bytes(self):
        """A command without output is not mistaken for a timeout"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                with client.open_stream('shell:true') as stream:
                    assert stream.recv_until_close(timeout=0) == b''

    def test_a_stream_the_device_leaves_open_times_out(self):
        """The output of a stream that never closes is not returned as a reply"""
        reply = ShellReply(stdout=b'data', close=False)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                stream = client.open_stream('shell:cat')
                try:
                    with pytest.raises(AdbStreamTimeout):
                        stream.recv_until_close(timeout=20)

                    # the bytes are still there, a caller that takes them reads
                    # them once
                    assert stream.take_data() == b'data'
                    assert stream.take_data() == b''
                finally:
                    stream.close()

    def test_a_reply_that_is_late_is_kept_for_a_later_read(self):
        """A timeout does not lose the answer of the device"""
        reply = ShellReply(stdout=b'late', delay=0.5)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                stream = client.open_stream('shell:slow')
                try:
                    with pytest.raises(AdbStreamTimeout):
                        stream.recv_until_close(timeout=0.1)

                    assert stream.recv_until_close(timeout=1.0) == b'late'
                finally:
                    stream.close()

    def test_a_closed_stream_returns_empty_bytes(self):
        """A stream that was already read does not repeat its output"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                with client.open_stream('shell:echo') as stream:
                    stream.recv_until_close(timeout=20)
                    assert stream.recv_until_close(timeout=20) == b''

    def test_closing_a_stream_is_recorded(self):
        """The CLSE of the client names both sides of the stream"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                with client.open_stream('shell:echo') as stream:
                    local_id, remote_id = stream.local_id, stream.remote_id

        assert adbd.client_closes == [(local_id, remote_id)]

    def test_closing_a_stream_twice_sends_one_close(self):
        """A second close is a no-op"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                stream = client.open_stream('shell:echo')
                stream.close()
                stream.close()

        assert len(adbd.client_closes) == 1

    def test_a_disconnect_ends_an_open_stream(self):
        """A stream of a client that disconnected does not wait for a reply"""
        reply = ShellReply(stdout=b'x', close=False)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            client = adbd.client()
            client.connect()
            stream = client.open_stream('shell:cat')
            client.disconnect()

            assert stream.state == 'closed'
            with pytest.raises(AdbConnectionClosed):
                stream.recv_until_close(timeout=20)


class TestWrite:
    """A write of the client, recorded without a socket"""

    def test_a_write_is_recorded(self):
        """The payload of a write is what the device receives"""
        reply = ShellReply(close=False)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                with client.open_stream('shell,v2,raw:cat') as stream:
                    client.sendto_stream(stream, b'hello')

        assert adbd.writes == [b'hello']

    def test_a_write_larger_than_the_payload_is_split(self):
        """A write is split at the payload the device accepts"""
        reply = ShellReply(close=False)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply, max_payload=4096) as adbd:
            with adbd.client() as client:
                with client.open_stream('shell,v2,raw:cat') as stream:
                    client.sendto_stream(stream, b'x' * 10000)

        assert adbd.writes == [b'x' * 4096, b'x' * 4096, b'x' * 1808]

    def test_an_empty_write_sends_nothing(self):
        """Writing no data is a no-op, an empty WRTE is not a message"""
        reply = ShellReply(close=False)
        with FakeAdbdMemory(responder=lambda command, shell_v2: reply) as adbd:
            with adbd.client() as client:
                with client.open_stream('shell,v2,raw:cat') as stream:
                    client.sendto_stream(stream, b'')

        assert adbd.writes == []

    def test_a_closed_stream_takes_no_write(self):
        """A stream the device closed is refused before anything is recorded"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                stream = client.open_stream('shell:echo')
                stream.close()

                with pytest.raises(AdbStreamClosed):
                    client.sendto_stream(stream, b'hello')

        assert adbd.writes == []


class TestClientSurface:
    """The methods of the client that do not touch the device"""

    def test_the_client_starts_disconnected(self):
        """A client is connected only after connect()"""
        with FakeAdbdMemory() as adbd:
            client = adbd.client()
            assert client.is_connected is False

            client.connect()
            assert client.is_connected is True

            client.disconnect()
            assert client.is_connected is False

    def test_connect_and_disconnect_are_idempotent(self):
        """A second call of either is a no-op"""
        with FakeAdbdMemory() as adbd:
            client = adbd.client()
            client.connect()
            client.connect()
            client.disconnect()
            client.disconnect()

            assert client.is_connected is False

    def test_a_call_without_a_connection_is_an_error(self):
        """A caller that forgot connect() is told so"""
        with FakeAdbdMemory() as adbd:
            client = adbd.client()
            with pytest.raises(AdbConnectionClosed):
                client.open_stream('shell:echo')

    def test_the_arguments_of_an_open_are_checked(self):
        """The buffer size and the null byte are refused the way the socket client does"""
        with FakeAdbdMemory() as adbd:
            with adbd.client() as client:
                with pytest.raises(ValueError) as e:
                    client.open_stream('shell:echo', recv_buffer_size=0)
                assert 'positive' in str(e.value)

                with pytest.raises(ValueError) as e:
                    client.open_stream('shell:echo\x00')
                assert 'null byte' in str(e.value)

    def test_the_features_come_from_the_banner(self):
        """The client parses the banner of the device, not a list of its own"""
        with FakeAdbdMemory() as adbd:
            client = adbd.client()

        assert client.features.shell_v2 is True
        assert b'shell_v2' in client.features.features


class TestNoSocket:
    """Nothing of the socket device is needed to answer a service"""

    def test_the_device_has_no_connection_layer(self):
        """No listener, no thread and no address: there is nothing to connect to"""
        with FakeAdbdMemory() as adbd:
            assert not hasattr(adbd, '_server')
            assert not hasattr(adbd, '_threads')
            assert not hasattr(adbd, 'port')

    def test_a_shell_does_not_open_a_socket(self, monkeypatch):
        """The whole path runs with every way of creating a socket refused"""

        def refuse(*args, **kwargs):
            raise AssertionError('the memory device opened a socket')

        monkeypatch.setattr(socket, 'socket', refuse)
        monkeypatch.setattr(socket, 'create_connection', refuse)

        with FakeAdbdMemory(responder=lambda command, shell_v2: ShellReply(stdout=b'ok')) as adbd:
            with adbd.client() as client:
                assert client.shell('echo').stdout == b'ok'

    def test_the_socket_attributes_of_a_connection_are_absent(self):
        """A memory client has no descriptor and no dispatch thread"""
        with FakeAdbdMemory() as adbd:
            client = adbd.client()
            client.connect()

            assert isinstance(client, MemoryAdbTCP)
            assert client._sock is None
            assert client._recv_thread is None

    def test_the_default_banner_is_a_modern_device(self):
        """The default device is one with shell_v2"""
        assert b'shell_v2' in DEFAULT_BANNER
