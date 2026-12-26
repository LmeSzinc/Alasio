"""
The two device layers answer a client the same way.

The memory device and the socket device are two transports of one device model.
A high level client must not be able to tell them apart: the shell result, the
properties and the refusal of a service are the same, and so is the list of
services the device saw. A difference is a drift of the model, which is what
this file exists to catch.
"""

import pytest

from alasio.adb.protocol.const import AdbStreamClosed, ShellResult
from alasio.adb.protocol.tcp import AdbTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.memory import FakeAdbdMemory
from tests.adb.protocol.fake_adbd.model import LEGACY_BANNER, ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd

pytestmark = [
    pytest.mark.parallel,
]

GETPROP = b'[ro.build.version.sdk]: [32]\n[ro.product.brand]: [HUAWEI]\n'
TRANSPORTS = ('memory', 'socket')


def make(transport, **device_kwargs):
    """
    Build a device of one transport and the client that speaks to it.

    Args:
        transport (str): 'memory' or 'socket'
        device_kwargs (dict): Arguments of the fake device

    Returns:
        tuple: (device, client), the client is not connected yet
    """
    if transport == 'memory':
        device = FakeAdbdMemory(**device_kwargs)
        return device, device.client()
    device = FakeAdbd(**device_kwargs)
    return device, AdbTCP(port=device.port)


def collect(transport, action, **device_kwargs):
    """
    Run one action against a device of one transport.

    Args:
        transport (str): 'memory' or 'socket'
        action (callable): callable(client), its result is returned
        device_kwargs (dict): Arguments of the fake device

    Returns:
        tuple: (result of the action, services the device opened)
    """
    device, client = make(transport, **device_kwargs)
    try:
        client.connect()
        result = action(client)
    finally:
        client.disconnect()
        device.close()
    return result, list(device.opens)


def collect_writes(transport, action, **device_kwargs):
    """
    Run one action and return what the device received as well.

    Args:
        transport (str): 'memory' or 'socket'
        action (callable): callable(client), its result is returned
        device_kwargs (dict): Arguments of the fake device

    Returns:
        tuple: (result of the action, services opened, write payloads)
    """
    device, client = make(transport, **device_kwargs)
    try:
        client.connect()
        result = action(client)
    finally:
        client.disconnect()
        device.close()
    return result, list(device.opens), list(device.writes)


class TestShellParity:
    """A shell command answered by both layers"""

    def test_a_shell_v2_reply(self):
        """stdout, stderr and the exit code are the same on both transports"""
        reply = ShellReply(stdout=b'out\n', stderr=b'err\n', exitcode=7)
        kwargs = {'responder': lambda command, shell_v2: reply}

        memory, memory_opens = collect('memory', lambda client: client.shell('echo hi'), **kwargs)
        socket, socket_opens = collect('socket', lambda client: client.shell('echo hi'), **kwargs)

        assert memory == ShellResult(stdout=b'out\n', stderr=b'err\n', exitcode=7, shell_v2=True)
        assert socket == memory
        assert memory_opens == socket_opens == ['shell,v2:echo hi']

    def test_a_shell_v1_reply(self):
        """A device without shell_v2 merges the channels on both transports"""
        reply = ShellReply(stdout=b'out\n', stderr=b'err\n', exitcode=3)
        kwargs = {
            'banner': LEGACY_BANNER,
            'version': 0x01000000,
            'responder': lambda command, shell_v2: reply,
        }

        memory, memory_opens = collect('memory', lambda client: client.shell('mix'), **kwargs)
        socket, socket_opens = collect('socket', lambda client: client.shell('mix'), **kwargs)

        assert memory == ShellResult(stdout=b'out\nerr\n', stderr=b'', exitcode=0, shell_v2=False)
        assert socket == memory
        assert memory_opens == socket_opens == ['shell:mix']

    def test_a_command_without_output(self):
        """A silent command is an empty result on both transports"""
        memory, _ = collect('memory', lambda client: client.shell('true'))
        socket, _ = collect('socket', lambda client: client.shell('true'))

        assert memory == ShellResult(stdout=b'', stderr=b'', exitcode=0, shell_v2=True)
        assert socket == memory

    def test_the_cached_properties(self):
        """The property map of the device is the same on both transports"""
        kwargs = {'responder': lambda command, shell_v2: ShellReply(stdout=GETPROP)}

        memory, memory_opens = collect('memory', lambda client: client.props.props, **kwargs)
        socket, socket_opens = collect('socket', lambda client: client.props.props, **kwargs)

        assert memory == {
            'ro.build.version.sdk': '32',
            'ro.product.brand': 'HUAWEI',
        }
        assert socket == memory
        assert memory_opens == socket_opens == ['shell:getprop']

    @pytest.mark.manual_connection_logs
    def test_the_sdk_level(self):
        """The level read from the properties is the same on both transports"""
        kwargs = {'responder': lambda command, shell_v2: ShellReply(stdout=GETPROP)}

        device, client = make('memory', **kwargs)
        try:
            client.connect()
            with logger.mock_capture_writer() as capture:
                memory = client.sdk_ver
        finally:
            client.disconnect()
            device.close()
        assert capture.concat() == 'INFO | [sdk_ver]: 32\n'

        device, client = make('socket', **kwargs)
        port = device.port
        try:
            with logger.mock_capture_writer() as capture:
                client.connect()
                socket = client.sdk_ver
                client.disconnect()
        finally:
            device.close()
        assert capture.concat() == f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | [sdk_ver]: 32
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
"""
        assert memory == 32
        assert socket == memory


class TestWriteParity:
    """A write of the client, on both transports"""

    def test_a_write_to_a_stream(self):
        """The device receives the same payload and the same stream name"""
        kwargs = {'responder': lambda command, shell_v2: ShellReply(close=False)}

        def action(client):
            with client.open_stream('shell,v2,raw:cat') as stream:
                client.sendto_stream(stream, b'hello')

        memory = collect_writes('memory', action, **kwargs)
        socket = collect_writes('socket', action, **kwargs)

        assert memory == socket == (None, ['shell,v2,raw:cat'], [b'hello'])

    def test_a_large_write(self):
        """A write over the payload of the device is split the same way"""
        kwargs = {
            'responder': lambda command, shell_v2: ShellReply(close=False),
            'max_payload': 4096,
        }

        def action(client):
            with client.open_stream('shell:cat') as stream:
                client.sendto_stream(stream, b'x' * 10000)

        memory = collect_writes('memory', action, **kwargs)
        socket = collect_writes('socket', action, **kwargs)

        assert memory[2] == [b'x' * 4096, b'x' * 4096, b'x' * 1808]
        assert socket == memory


class TestRefusalParity:
    """A service the device does not create"""

    def test_a_refused_service(self):
        """Both transports raise the same error and record the OPEN"""

        def refuse(service):
            return service.startswith('bogus')

        def action(client):
            with pytest.raises(AdbStreamClosed) as e:
                client.open_stream('bogus:cmd')
            return type(e.value).__name__

        memory, memory_opens = collect('memory', action, refuse=refuse)
        socket, socket_opens = collect('socket', action, refuse=refuse)

        assert memory == socket == 'AdbStreamClosed'
        assert memory_opens == socket_opens == ['bogus:cmd']
