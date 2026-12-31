"""
The teardown of the socket device.

The device of this file is the one on a port, `fake_adbd.socket`. Its lifecycle
is the subject: a closed device ends the thread of every connection it serves
and the accept loop, neither of which ends by itself, because a blocked call
keeps waiting. Linux wakes neither the `accept()` of a listener nor the
`recv()` of a connection when the descriptor is shut down or closed, and
windows and the bsds wake the accept of a closed listener but not a `recv()`
of a shut down connection. Both waits are therefore bounded, and the device
reads its own closed flag between two of them: that is the one mechanism that
holds on every platform. A teardown that waits for a blocked call to return
pays its join timeout instead, which is why the same suite ran minutes faster
on windows, with no test failing and no line in the log to show it.

A connection is torn down in an order of its own: half close first, so the peer
reads an end of stream, then join the thread that reads it, then close the
descriptor. A close that follows its own shutdown at once frees a descriptor a
reader still uses and can drop the FIN before the peer reads it.

The tests below pin both: no timeout is waited for, nothing dials the device to
wake it up, and no descriptor is closed under a live reader.
"""

import socket
import threading
import time

import pytest

from tests.adb.protocol.fake_adbd import socket as fake_adbd_socket
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd
from tests.adb.protocol.fake_adbd.wire import (
    ADB_MAX_PAYLOAD, CLSE, CNXN, HEADER, HEADER_SIZE, OKAY, OPEN, encode_message
)

pytestmark = [
    pytest.mark.parallel,
]

# Seconds a close of the device may take. The device does no work on the way
# out, it closes what it opened and ends what it started, so this bounds the
# difference between a poll and a timeout rather than the speed of a machine.
CLOSE_TIMEOUT = 1.0


def connect(adbd):
    """
    Connect a peer that stays silent, the way a client of the suite does.

    Args:
        adbd (FakeAdbd): Device to connect to

    Returns:
        socket.socket: The connection, held open by the caller
    """
    # the count has to be read before the connect: a device on this machine
    # takes the connection within microseconds, and a count read afterwards
    # would already include it and wait for one that never comes
    served = len(adbd._threads)
    sock = socket.create_connection(('127.0.0.1', adbd.port), timeout=CLOSE_TIMEOUT)
    try:
        # the device takes the connection, its serve thread now blocks on the
        # handshake this peer never sends
        adbd.wait_for(lambda: len(adbd._threads) > served, message='the device did not take the connection')
    except BaseException:
        sock.close()
        raise
    return sock


def live_threads(adbd):
    """
    Threads of the device that are still running.

    Args:
        adbd (FakeAdbd): Device to read

    Returns:
        list: The threads that did not end
    """
    return [thread for thread in adbd._threads + [adbd._accept_thread] if thread.is_alive()]


class TestClose:
    """A closed device stops everything it started"""

    def test_the_threads_of_the_device_end(self):
        """The accept loop ends while a peer still holds a connection

        The accept thread blocks in `accept()`, which a teardown does not
        interrupt on linux, so a close that waits for the call to return pays
        the join timeout there.
        """
        adbd = FakeAdbd()
        peer = connect(adbd)
        try:
            adbd.close()
            alive = live_threads(adbd)
        finally:
            peer.close()

        assert alive == []

    def test_the_loop_ends_before_its_listener_is_closed(self, monkeypatch):
        """The accept loop reads the closed flag, it does not get the close

        A close of the listener can not be what ends the loop: on linux the
        blocked accept() keeps waiting and the join then pays its timeout. The
        loop has to be out before the descriptor goes.
        """
        adbd = FakeAdbd()
        peer = connect(adbd)
        was_alive = []
        real_close = socket.socket.close

        def close(sock):
            if sock is adbd._server:
                was_alive.append(adbd._accept_thread.is_alive())
            return real_close(sock)

        monkeypatch.setattr(socket.socket, 'close', close)
        try:
            adbd.close()
        finally:
            peer.close()

        assert was_alive == [False]

    def test_the_drop_returns_after_its_reader_recorded(self):
        """A drop is over when the end of its connection is recorded

        The platforms end the read of a closed socket at very different speeds,
        so a drop that returned before its reader was out would let the end of
        the old connection be recorded after the end of the connection that
        follows it. The device that dropped a connection and took the next one
        right after it would then report its ends out of order, and a test that
        reads the last of them reads the wrong connection.

        The value recorded for a dropped connection is not asserted: a platform
        reports the read of a socket its own process closed as an end or as an
        error, and neither is the contract. That the record is in place when the
        call returns is.
        """
        adbd = FakeAdbd()
        try:
            peer = connect(adbd)
            try:
                adbd.drop_connections()
                recorded = list(adbd.connection_ends)
                # the end is recorded before the serve thread returns, so the
                # thread can still be on its way out when the drop returns;
                # wait for it instead of reading is_alive() at once
                adbd.wait_for(
                    lambda: not any(thread.is_alive() for thread in adbd._threads),
                    message='the reader of the dropped connection did not end',
                )
                reader_alive = any(thread.is_alive() for thread in adbd._threads)
            finally:
                peer.close()
        finally:
            adbd.close()

        assert len(recorded) == 1
        assert reader_alive is False

    def test_a_connection_is_closed_after_its_reader_ended(self, monkeypatch):
        """shutdown, then join, then close: never a close under a live reader

        The half close is what ends a reader, and the descriptor has to outlive
        that reader: a close of another thread frees the descriptor the reader
        still uses, and it can drop the FIN before the peer reads it.
        """
        adbd = FakeAdbd()
        peer = connect(adbd)
        reader = adbd._threads[0]
        seen = []
        real_close = socket.socket.close

        def close(sock):
            if any(sock is held for held in adbd._sockets) and threading.current_thread() is not reader:
                seen.append(reader.is_alive())
            return real_close(sock)

        monkeypatch.setattr(socket.socket, 'close', close)
        try:
            adbd.close()
        finally:
            monkeypatch.undo()
            peer.close()

        # the reader closes its own socket on the way out, which is not a close
        # under a reader. Every other close of that socket came after the join
        assert seen == [False]

    def test_the_peer_reads_an_end_of_stream(self):
        """A closed device ends the connection with a FIN, not with a reset"""
        adbd = FakeAdbd()
        peer = connect(adbd)
        try:
            adbd.close()
            peer.settimeout(CLOSE_TIMEOUT)
            assert peer.recv(1) == b''
        finally:
            peer.close()

    def test_close_returns_without_waiting_for_a_timeout(self):
        """The loop ends on its own poll, not on the join timeout"""
        adbd = FakeAdbd()
        peer = connect(adbd)
        try:
            start = time.perf_counter()
            adbd.close()
            elapsed = time.perf_counter() - start
        finally:
            peer.close()

        assert elapsed < CLOSE_TIMEOUT

    def test_the_bounded_wait_is_short(self):
        """The poll interval stays far below a timeout of the suite"""
        assert fake_adbd_socket.ACCEPT_POLL_INTERVAL < 0.05

    def test_the_close_dials_nothing(self, monkeypatch):
        """The teardown needs no connection of its own to the device

        A dial of the listener is one way to end a blocked accept: it shows up
        as a connection the device has to take and drop, and it needs the
        device's own address to be reachable.
        """

        def refuse(*args, **kwargs):
            raise AssertionError('the teardown dialed the device')

        adbd = FakeAdbd()
        peer = connect(adbd)
        try:
            monkeypatch.setattr(fake_adbd_socket.socket, 'create_connection', refuse)
            monkeypatch.setattr(fake_adbd_socket.socket.socket, 'connect', refuse)
            adbd.close()
        finally:
            monkeypatch.undo()
            peer.close()

        assert live_threads(adbd) == []

    def test_the_listener_is_released(self):
        """A closed device frees the port it listened on"""
        adbd = FakeAdbd()

        adbd.close()

        assert adbd._server.fileno() == -1

    def test_an_ipv6_device_ends(self):
        """A device on ::1 is closed the same way, whatever its family"""
        try:
            adbd = FakeAdbd(host='::1')
        except OSError as e:
            pytest.skip(f'this machine has no IPv6 loopback: {e}')

        adbd.close()

        assert live_threads(adbd) == []
        assert adbd.connections == 0


def recv_exact(sock, size):
    """
    Read exactly `size` bytes of one connection.

    Args:
        sock (socket.socket): Connection to the device
        size (int): Bytes to read

    Returns:
        bytes: The bytes, in order
    """
    chunks = []
    while size:
        chunk = sock.recv(size)
        assert chunk, 'the device closed the connection'
        chunks.append(chunk)
        size -= len(chunk)
    return b''.join(chunks)


def recv_message(sock):
    """
    Read one message of the device.

    Args:
        sock (socket.socket): Connection to the device

    Returns:
        tuple: (command, arg0, arg1, data)
    """
    header = recv_exact(sock, HEADER_SIZE)
    value, arg0, arg1, length, _, _ = HEADER.unpack(header)
    return value.to_bytes(4, 'little'), arg0, arg1, recv_exact(sock, length)


class TestCloseAnswer:
    """The CLSE of a stream that both sides closed"""

    def test_the_answer_of_the_host_is_not_answered_again(self):
        """adbd forgets a stream once both sides sent their CLSE

        The device closes a stream when its command ends and the host answers
        with a CLSE of its own. A device that answered that CLSE a second time
        would leave a message on the wire for a stream the host no longer
        knows, on a connection the host may already be closing.
        """
        with FakeAdbd(responder=lambda command, shell_v2: ShellReply(stdout=b'x')) as adbd:
            sock = socket.create_connection(('127.0.0.1', adbd.port), timeout=CLOSE_TIMEOUT)
            try:
                sock.sendall(encode_message(CNXN, 0x01000000, ADB_MAX_PAYLOAD, b'host::\x00'))
                assert recv_message(sock)[0] == CNXN

                sock.sendall(encode_message(OPEN, 1, 0, b'shell:echo\x00'))
                command, remote_id, _, _ = recv_message(sock)
                assert command == OKAY

                # a command that ended sends its output and its own CLSE
                while True:
                    command, arg0, _, _ = recv_message(sock)
                    if command == CLSE:
                        break
                assert arg0 == remote_id

                # the host answers the CLSE of the device, nothing answers that
                sock.sendall(encode_message(CLSE, 1, remote_id))
                sock.settimeout(0.3)
                with pytest.raises(socket.timeout):
                    sock.recv(1)
            finally:
                sock.close()
