"""
Tests of the tcp transport against a fake adbd in another process.

The other files of this package speak to a fake device in the interpreter of the
test: both ends of the connection share a GIL, a traceback and a scheduler, and
a defect that hides behind that sharing can not show itself there. The device of
these tests runs in a process of its own, so the connection is the one two
machines have, limited only by the loopback.

Two things are only observable here:

- the end of a connection as the device sees it, a FIN (`eof`) and not a RST
  (`reset`) for every disconnect(), which is what a real adbd logs as a closed
  connection;
- the client ending on an event the kernel delivers to its process, not on
  something the interpreter of the device arranged for it.
"""

import time

import pytest

from alasio.adb.protocol.const import AdbConnectionClosed, ShellResult
from alasio.adb.protocol.tcp_protocol import AdbProtocolTCP
from alasio.logger import logger
from tests.adb.protocol.fake_adbd.process import FakeAdbdProcess

pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture
def adbd():
    """
    A fake adbd in a process of its own.

    Yields:
        FakeAdbdProcess: The running device
    """
    device = FakeAdbdProcess()
    try:
        yield device
    finally:
        device.close()


def connect(adbd):
    """
    Connect a client to the device.

    Args:
        adbd (FakeAdbdProcess): Device to connect to

    Returns:
        AdbProtocolTCP: Connected client
    """
    client = AdbProtocolTCP(port=adbd.port)
    client.connect()
    return client


def ends_of(adbd, count, timeout=10):
    """
    Read the ends of the connections of the device.

    The device records the end of a connection in the thread that served it,
    just after the close that woke the client, so the record of the last
    connection may still be in flight when disconnect() returns.

    Args:
        adbd (FakeAdbdProcess): Device to read
        count (int): Number of ends expected
        timeout (float): Seconds to wait. Defaults to 10.

    Returns:
        list: How every connection ended, e.g. `['eof']`
    """
    deadline = time.perf_counter() + timeout
    while True:
        ends = adbd.report()['connection_ends']
        if len(ends) >= count:
            return ends
        assert time.perf_counter() < deadline, f'the device recorded {ends} of {count} ends'
        time.sleep(0.002)


def wait_for(predicate, timeout=10, message=None):
    """
    Wait until a predicate holds.

    Args:
        predicate (callable): None-ary callable, True when the state is the one waited for
        timeout (float): Seconds to wait. Defaults to 10.
        message (str): Message of the failure. Defaults to None.

    Raises:
        AssertionError: When the predicate never held
    """
    deadline = time.perf_counter() + timeout
    while not predicate():
        assert time.perf_counter() < deadline, message or 'the state was never reached'
        time.sleep(0.002)


class TestProcessPeer:
    """A device in another process, over a real tcp connection"""

    def test_a_command_returns_the_output(self, adbd):
        """A command crosses the socket and comes back as shell v2 output"""
        client = connect(adbd)
        try:
            with client.open_stream('shell,v2:echo hello') as stream:
                data = stream.recv_until_close(timeout=10)
        finally:
            client.disconnect()

        result = ShellResult.from_shell_v2(data)
        assert result.stdout == b'echo hello\n'
        assert result.exitcode == 0
        report = adbd.report()
        assert report['opens'] == ['shell,v2:echo hello']
        assert report['violations'] == []

    def test_disconnect_ends_the_connection_with_a_fin(self, adbd):
        """The device reads the end of the connection as an end of file

        A close that still holds unread data sends a RST instead, which a
        device does not read as a connection that ended.
        """
        client = connect(adbd)
        client.disconnect()

        report = adbd.report()
        assert report['connections'] == 1
        assert ends_of(adbd, 1) == ['eof']

    def test_disconnect_does_not_wait_for_the_timeout(self, adbd):
        """The dispatch thread ends on the FIN of the device, not on a timeout"""
        client = connect(adbd)
        thread = client._recv_thread
        sock = client._sock

        start = time.perf_counter()
        client.disconnect()
        elapsed = time.perf_counter() - start

        # the fallback of a device that does not answer waits the whole join
        # timeout, the FIN of this one arrives in the time of the loopback
        assert elapsed < 2
        assert thread is not None
        assert thread.is_alive() is False
        assert sock.fileno() == -1
        assert client._sock is None
        assert ends_of(adbd, 1) == ['eof']

    @pytest.mark.manual_connection_logs
    def test_a_connection_the_device_dropped_is_rebuilt(self, adbd):
        """A device that restarts does not leave the client dead forever"""
        port = adbd.port
        client = AdbProtocolTCP(port=port)
        with logger.mock_capture_writer() as capture:
            client.connect()
            try:
                adbd.drop()
                wait_for(lambda: not client.is_connected, message='the client did not notice the dropped link')

                # a connection that is known to be dead is not used for a request
                # that would only time out
                with pytest.raises(AdbConnectionClosed):
                    client.open_stream('shell:x')

                client.connect()
                with client.open_stream('shell,v2:echo again') as stream:
                    data = stream.recv_until_close(timeout=10)
            finally:
                client.disconnect()

        def normalize(line):
            marker = ' is broken, receiving ended: '
            return line.split(marker, 1)[0] + marker if marker in line else line

        # the warning of a CLSE that could not be answered depends on the OS:
        # the device may close the socket before the answer is written
        actual = [normalize(line) for line in capture.concat().splitlines()
                  if not line.startswith('WARNING | Failed to answer the CLSE of stream ')]
        wanted = [normalize(line) for line in f"""\
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
WARNING | Connection to 127.0.0.1:{port} is broken, receiving ended: AdbConnectionClosed: No data when receiving header
INFO | Connecting to 127.0.0.1:{port}
INFO | Connected to 127.0.0.1:{port}
INFO | Disconnecting to 127.0.0.1:{port}
INFO | Disconnected to 127.0.0.1:{port}
""".splitlines()]
        assert sorted(actual) == sorted(wanted)

        assert ShellResult.from_shell_v2(data).stdout == b'echo again\n'
        report = adbd.report()
        assert report['connections'] == 2
        assert ends_of(adbd, 2)[-1] == 'eof'

    def test_many_rounds_leave_nothing_behind(self, adbd):
        """Every connection of a device that answers the close ends clean"""
        client = AdbProtocolTCP(port=adbd.port)
        threads = []
        for _ in range(10):
            client.connect()
            threads.append(client._recv_thread)
            client.disconnect()

        assert [thread.is_alive() for thread in threads] == [False] * 10
        report = adbd.report()
        assert report['connections'] == 10
        assert report['violations'] == []
        assert ends_of(adbd, 10) == ['eof'] * 10
