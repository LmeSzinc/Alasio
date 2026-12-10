"""
Tests for alasio.ext.proc.netstat against real sockets and processes.

The unit tests drive the matching rules with a fake connection table; these use
the socket table of the machine, which is the thing the module is meant to read.
Every socket is created by the test itself, so the tests need no privilege and
do not depend on what else runs on the machine: a port is taken from the os,
bound, and the answer is asked for that port only. Every case names the protocol
it created: a tcp port and a udp port of the same number are two unrelated
sockets, and another process of the machine may hold the other one.

The last case spawns a child process that holds a listener, which is the shape
of the real use: the process that owns the port is not the process that asks.
"""
import os
import socket
import subprocess
import sys

import pytest

from alasio.ext.proc.netstat import _is_listening, iter_listening_pid, process_connections

pytestmark = pytest.mark.parallel

# A child process that takes a tcp port from the os, announces the pid of the
# interpreter and the port, and holds the port until its stdin is closed
LISTENING_CHILD = """
import os
import socket
import sys

sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.bind(('127.0.0.1', 0))
sock.listen(5)
print(os.getpid(), sock.getsockname()[1], flush=True)
sys.stdin.read()
"""


@pytest.fixture
def sockets():
    """
    Create sockets and close them after the test

    Returns:
        callable: Creates a socket of the given type, binds it to the given
            address and answers it
    """
    created = []

    def install(family=socket.AF_INET, type=socket.SOCK_STREAM, address='127.0.0.1'):
        sock = socket.socket(family, type)
        try:
            sock.bind((address, 0))
            if type == socket.SOCK_STREAM:
                sock.listen(5)
        except OSError:
            sock.close()
            raise
        created.append(sock)
        return sock

    yield install

    for sock in created:
        sock.close()


def port_of(sock):
    """
    Args:
        sock (socket.socket): Bound socket

    Returns:
        int: Port the socket is bound to
    """
    return sock.getsockname()[1]


class TestIterListeningPidOnThisProcess:
    """The sockets of the process that asks."""

    def test_reports_the_owner_of_a_tcp_listener(self, sockets):
        listener = sockets()
        assert list(iter_listening_pid('127.0.0.1:%s' % port_of(listener), kind='tcp')) == [os.getpid()]

    def test_reports_the_owner_of_a_udp_socket(self, sockets):
        sock = sockets(type=socket.SOCK_DGRAM)
        assert list(iter_listening_pid('127.0.0.1:%s' % port_of(sock), kind='udp')) == [os.getpid()]

    def test_reports_the_owner_of_a_wildcard_listener(self, sockets):
        """A listener of 0.0.0.0 answers on 127.0.0.1 as well"""
        listener = sockets(address='0.0.0.0')
        assert list(iter_listening_pid('127.0.0.1:%s' % port_of(listener), kind='tcp')) == [os.getpid()]

    def test_reports_the_owner_of_a_wildcard_udp_socket(self, sockets):
        sock = sockets(type=socket.SOCK_DGRAM, address='0.0.0.0')
        assert list(iter_listening_pid('127.0.0.1:%s' % port_of(sock), kind='udp')) == [os.getpid()]

    def test_accepts_the_bracketed_ipv6_form(self, sockets):
        try:
            listener = sockets(family=socket.AF_INET6, address='::1')
        except OSError as err:
            pytest.skip('this machine has no usable ipv6 loopback: %s' % err)
        address = '[::1]:%s' % port_of(listener)
        assert list(iter_listening_pid(address, kind='tcp')) == [os.getpid()]

    def test_a_port_nobody_listens_on_is_empty(self, sockets):
        """The port is taken from the os and given back before the question"""
        listener = sockets()
        port = port_of(listener)
        listener.close()
        assert list(iter_listening_pid('127.0.0.1:%s' % port, kind='tcp')) == []

    def test_a_connected_client_does_not_own_the_port(self, sockets):
        """
        A client has a local port as well, but it is not listening on it

        The local port of a connected socket is reported by the os as any other
        socket of the process, so only the listen state keeps it out of the
        answer.
        """
        listener = sockets()
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            client.connect(('127.0.0.1', port_of(listener)))
            client_port = client.getsockname()[1]
            assert list(iter_listening_pid('127.0.0.1:%s' % client_port, kind='tcp')) == []
        finally:
            client.close()


class TestProcessConnectionsOfThisProcess:
    """The per-process reader of the platform, which the fallback is built on."""

    def test_reads_the_sockets_of_this_process(self, sockets):
        """
        The reader answers the listener of the process that asks

        The system wide table is not used here: this is the same call the
        fallback makes for one pid, without any Process object in between.
        """
        listener = sockets()
        port = port_of(listener)
        connections = process_connections(os.getpid(), 'inet')
        assert connections
        assert any(
            getattr(conn.laddr, 'port', None) == port and _is_listening(conn)
            for conn in connections
        )

    def test_answers_no_pid(self, sockets):
        """The caller knows which process it asked about"""
        sockets()
        connections = process_connections(os.getpid(), 'inet')
        assert all(not hasattr(conn, 'pid') for conn in connections)


def end_of(child):
    """
    End a child that waits on its stdin and collect it

    Closing the pipe ends the interpreter that runs the script, and with it the
    launcher that a virtual environment may have put in front of it.

    Args:
        child (subprocess.Popen): Child spawned by the listener fixture
    """
    child.stdin.close()
    child.wait(timeout=10)


class TestIterListeningPidOfAnotherProcess:
    """The socket of a child process, which is the shape of the real use."""

    @pytest.fixture
    def listener_child(self):
        """
        A child process that listens on a tcp port of its own

        The child announces the pid of the interpreter together with the port,
        because a virtual environment on windows runs the interpreter as a
        child of the python.exe that Popen started: the socket belongs to the
        announced pid, not to the one that was returned.

        Yields:
            "tuple[subprocess.Popen, int, int]": The child, the pid that owns
                the port, and the port
        """
        child = subprocess.Popen(
            [sys.executable, '-c', LISTENING_CHILD],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            universal_newlines=True,
        )
        try:
            line = child.stdout.readline().split()
            assert len(line) == 2, 'the child did not announce its pid and port'
            yield child, int(line[0]), int(line[1])
        finally:
            end_of(child)
            child.stdout.close()

    def test_reports_the_pid_of_the_owner(self, listener_child):
        """The owner is the child, not the process that asks the question"""
        _, pid, port = listener_child
        pids = list(iter_listening_pid('127.0.0.1:%s' % port, kind='tcp'))
        assert pids == [pid]
        assert os.getpid() not in pids

    def test_the_child_stops_owning_the_port_when_it_ends(self, listener_child):
        child, pid, port = listener_child
        address = '127.0.0.1:%s' % port
        assert list(iter_listening_pid(address, kind='tcp')) == [pid]
        end_of(child)
        assert list(iter_listening_pid(address, kind='tcp')) == []
