"""
Which processes listen on a given ip and port.

It is meant for two callers, neither of them wired yet: the device search would
tell a running emulator from a port that is only left over in the configuration,
and the backend would name the process that holds a port it failed to bind,
whose own error only carries the address. The module stays internal to the
package until one of them lands, see the note at the end of this docstring.

The socket table is read once through psutil, then matched by address, port and
listen state. A listener may be bound to the address that was asked for or to
the wildcard of the same family, and a udp socket never listens: psutil reports
CONN_NONE for every one of them, so the listen state alone would hide them.

Nothing here builds a `psutil.Process`, and nothing builds the platform class
behind it either: the package exists to skip that wrapper, which creates a
lock, reads the creation time of every process it is built for and re-checks
the pid before every call. `process_connections()` is therefore bound per
platform at import time, and its body is the only call the class method makes:

- windows, sunos and aix answer one pid through the `_pid` argument of the
  module function;
- linux answers it through the reader instance behind the module function,
  whose class and instance names changed in psutil 7;
- macos answers it through the C extension, whose function changed name too.

BSD answers the system wide table from the C extension directly, so it has no
per-process reader and a refused table cannot be recovered there.

This module is exported by `alasio.ext.proc.__init__` as `iter_listening_pid`:
it is the function of the module a caller is meant to use. The parsing and the
listen check stay private, and `process_connections()` stays importable from
this module for a caller that wants the sockets of one process.
"""
import ipaddress
import socket
import sys

import psutil
from psutil import _psplatform as psplatform
from psutil._common import conn_tmap, conn_to_ntuple

if psutil.WINDOWS or psutil.SUNOS or psutil.AIX:
    # pids come from the platform module, sockets from the module function
    CAN_READ_ONE_PROCESS = True

    def process_connections(pid, kind):
        return psplatform.net_connections(kind, _pid=pid)

elif psutil.LINUX:
    CAN_READ_ONE_PROCESS = True

    # psutil 7 renamed the reader instance behind net_connections()
    _connections = getattr(psplatform, '_net_connections', None) or psplatform._connections

    def process_connections(pid, kind):
        return _connections.retrieve(kind, pid)

elif psutil.MACOS:
    CAN_READ_ONE_PROCESS = True

    # psutil 7 renamed the C function of the per-process reader
    _proc_connections = getattr(psplatform.cext, 'proc_net_connections', None) or psplatform.cext.proc_connections

    def process_connections(pid, kind):
        families, types = conn_tmap[kind]
        return [
            conn_to_ntuple(fd, fam, type_, laddr, raddr, status, psplatform.TCP_STATUSES)
            for fd, fam, type_, laddr, raddr, status in _proc_connections(pid, families, types)
        ]

elif psutil.BSD:
    # The system wide table comes from the C extension directly, there is no
    # per-process reader to fall back on
    CAN_READ_ONE_PROCESS = False

    def process_connections(pid, kind):
        raise NotImplementedError('per process connections on platform %s' % sys.platform)

else:  # pragma: no cover
    raise NotImplementedError('platform %s is not supported' % sys.platform)


def _parse_address(address):
    """
    Split an "ip:port" address into an ip address and a port

    Both "127.0.0.1:5555" and "[::1]:5555" are accepted. The bracketed form is
    how an ipv6 address is written when a port follows it, the adb serial of a
    network device included; the bare "::1:5555" also works because the port is
    the text after the last colon.

    A host name is not accepted ("localhost:5555" is an error): resolving one
    would put a dns timeout into a scan that runs on startup.

    The address is checked here rather than on first iteration, so a caller
    that wraps the call in a try block catches a malformed address there.

    Args:
        address (str): "ip:port"

    Returns:
        "tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]": The parsed
            address and port

    Raises:
        ValueError: If the address is not "ip:port", the ip is not an ip
            address, or the port is not a number in 0..65535
    """
    if address.startswith('['):
        host, sep, rest = address[1:].partition(']')
        if not sep or not rest.startswith(':'):
            raise ValueError('Invalid address format: "%s"' % address)
        port = rest[1:]
    else:
        host, sep, port = address.rpartition(':')
        if not sep:
            raise ValueError('Invalid address format: "%s"' % address)

    try:
        port = int(port)
    except ValueError:
        raise ValueError('Invalid port in address: "%s"' % address) from None
    if not 0 <= port <= 65535:
        raise ValueError('Port out of range in address: "%s"' % address)

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError('Invalid ip in address: "%s"' % address) from None
    return ip, port


def _is_listening(conn):
    """
    Check if a connection row is a socket that owns its local port

    A tcp listener answers CONN_LISTEN. A udp socket has no listen state at all,
    psutil answers CONN_NONE for every one of them, so the family decides
    whether the row is an ip socket that owns its port.

    Args:
        conn (psutil.sconn): Row of psutil.net_connections()

    Returns:
        bool: True if the row listens on its local address and port
    """
    if conn.status == psutil.CONN_LISTEN:
        return True
    return conn.status == psutil.CONN_NONE and conn.family in (socket.AF_INET, socket.AF_INET6)


def _owns_address(conn, ip, port):
    """
    Check if a row of the socket table listens on the address

    Args:
        conn (psutil.sconn): Row of the table
        ip ("ipaddress.IPv4Address | ipaddress.IPv6Address"): Address asked for
        port (int): Port asked for

    Returns:
        bool: True if the row owns the local address and port
    """
    laddr = conn.laddr
    # A unix socket has a path instead of an ip and a port
    if getattr(laddr, 'port', None) != port:
        return False
    if not _is_listening(conn):
        return False
    try:
        listen_ip = ipaddress.ip_address(laddr.ip)
    except ValueError:
        # A scoped or otherwise unparsable address is not the one asked for
        return False
    # The exact address, or the wildcard of the same family
    return listen_ip == ip or (listen_ip.is_unspecified and listen_ip.version == ip.version)


def _iter_table_pids(connections, ip, port):
    """
    Iter the owners of the address in a system wide socket table

    Args:
        connections (list): Rows of the table
        ip ("ipaddress.IPv4Address | ipaddress.IPv6Address"): Address asked for
        port (int): Port asked for

    Yields:
        int: Pid of a process that listens on the address, once per process
    """
    seen = set()
    for conn in connections:
        pid = conn.pid
        # A socket of another user carries no pid, it cannot be named
        if pid is None or pid in seen:
            continue
        if _owns_address(conn, ip, port):
            seen.add(pid)
            yield pid


def _iter_process_pids(kind, ip, port):
    """
    Iter the owners of the address by reading the processes one by one

    This is the fallback of a platform that refuses the system wide table to
    the current user, macOS in particular. A process that cannot be read is
    skipped, so an empty answer may mean that nothing is listening rather than
    that nothing was visible.

    The idle processes of windows (0 and 4) are not skipped here, unlike in
    process_iter(): reading their sockets does not fail -- windows answers the
    sockets they really own -- and pid 4 listens on some ports (445, 5357) that
    a caller diagnosing a bind failure wants named instead of missing.

    Args:
        kind (str): See psutil.net_connections()
        ip ("ipaddress.IPv4Address | ipaddress.IPv6Address"): Address asked for
        port (int): Port asked for

    Yields:
        int: Pid of a process that listens on the address, once per process
    """
    for pid in psplatform.pids():
        try:
            connections = process_connections(pid, kind)
        except (psutil.Error, OSError):
            # Gone, owned by another user, or unreadable for another reason
            continue
        if any(_owns_address(conn, ip, port) for conn in connections):
            yield pid


def iter_listening_pid(address, kind='inet'):
    """
    Iter pids that listening to given address

    Args:
        address (str): "ip:port", "[ipv6]:port" or "ipv6:port"
        kind (str): See psutil.net_connections()

    Returns:
        "generator[int]": Pid of every process that listens on the address,
            once per process. A listener whose owner cannot be read (another
            user, or a privileged process) is not reported: a caller that must
            not mistake such a port for a free one has to probe the port
            itself.

    Raises:
        ValueError: If the address is malformed or kind is not one psutil accepts
        psutil.AccessDenied: If the platform refuses the socket table and has
            no per-process reader to fall back on
    """
    ip, port = _parse_address(address)
    if kind not in conn_tmap:
        raise ValueError('Invalid kind "%s", valid ones are: %s' % (kind, ', '.join(sorted(conn_tmap))))
    try:
        connections = psplatform.net_connections(kind)
    except psutil.AccessDenied:
        # macOS refuses the system wide table to a non-root caller, while the
        # sockets of the processes of the current user stay readable
        if not CAN_READ_ONE_PROCESS:
            raise
        return _iter_process_pids(kind, ip, port)
    return _iter_table_pids(connections, ip, port)
