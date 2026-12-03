"""
Tests for alasio.ext.proc.netstat.

The module answers "which pids listen on this ip and port". Two callers rely on
it: the device search tells a running emulator from a stale port, and the
backend names the process holding a port it failed to bind. The tests here drive
the parsing, the matching rules and the per-platform readers with a fake socket
table, so every branch runs on every platform; the sockets and the child process
of the machine are used in test_netstat_real.py.

The matching rules are the reason this module exists at all. A listener may be
bound to the address that was asked for or to the wildcard of the same family,
a udp socket has no listen state (psutil reports CONN_NONE for it, not
CONN_LISTEN), and a socket that is not listening on that port must never be
reported as the owner of it.

The other reason is the cost: this package exists to skip `psutil.Process`, and
the fallback of a platform that refuses the system wide table must not build
one either. `process_connections()` is bound at import time, so its branches and
the fallback built on them are driven by loading the module again on a fake
platform, the same way the other modules of the package are tested.

The parse and the listen check are private helpers: only iter_listening_pid() is
the public api of the module, and it is the one the package exports.
"""
import importlib.util
import socket
import types
from collections import namedtuple

import psutil
import pytest

from alasio.ext.proc import netstat as netstat_module
from alasio.ext.proc.netstat import _parse_address, iter_listening_pid

pytestmark = pytest.mark.parallel

# The two namedtuples of the psutil connection table this module reads
Addr = namedtuple('Addr', 'ip port')
Conn = namedtuple('Conn', 'fd family type laddr raddr status pid')

# AF_UNIX is missing on windows before python 3.9, the local address of a unix
# socket is a path instead of an ip and port
AF_UNIX = getattr(socket, 'AF_UNIX', 1)

# The psutil flags the module branches on at import time
PLATFORM_FLAGS = ('WINDOWS', 'LINUX', 'MACOS', 'BSD', 'SUNOS', 'AIX')


def tcp(pid, ip, port, family=socket.AF_INET, status=psutil.CONN_LISTEN):
    """
    A tcp row of the connection table

    Args:
        pid (int): Owning process, None when the owner is not readable
        ip (str): Local address
        port (int): Local port
        family (int): Address family. Defaults to AF_INET.
        status (str): psutil connection status. Defaults to CONN_LISTEN.

    Returns:
        Conn: The row
    """
    return Conn(-1, family, socket.SOCK_STREAM, Addr(ip, port), (), status, pid)


def udp(pid, ip, port, family=socket.AF_INET):
    """
    A udp row of the connection table

    A udp socket has no listen state, psutil answers CONN_NONE for it.

    Args:
        pid (int): Owning process, None when the owner is not readable
        ip (str): Local address
        port (int): Local port
        family (int): Address family. Defaults to AF_INET.

    Returns:
        Conn: The row
    """
    return Conn(-1, family, socket.SOCK_DGRAM, Addr(ip, port), (), psutil.CONN_NONE, pid)


@pytest.fixture
def system(monkeypatch):
    """
    Replace the psutil platform module the socket table is read at call time

    Only the lookups made on every call are replaced here. `process_connections()`
    is bound at import time, so the tests of it and of the fallback use the
    `netstat_on` fixture instead.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs a table and answers the calls in the order they were
            made, as (kind, pid) where pid is -1 for the system wide table
    """
    def install(connections=None, error=None, processes=None):
        """
        Args:
            connections (list): Rows the system wide table answers
            error (Exception): Error the system wide table raises instead
            processes (dict): Pids the fallback would walk, unused by the calls
                this fixture replaces but kept so both fixtures read alike

        Returns:
            list: Calls made to the fake platform, as (kind, pid)
        """
        processes = processes or {}
        calls = []

        def net_connections(kind, _pid=-1):
            calls.append((kind, _pid))
            if error is not None:
                raise error
            return list(connections or [])

        fake = types.SimpleNamespace(
            net_connections=net_connections,
            pids=lambda: sorted(processes),
        )
        monkeypatch.setattr(netstat_module, 'psplatform', fake)
        return calls

    return install


@pytest.fixture
def netstat_on(monkeypatch):
    """
    Load a fresh copy of netstat.py on a chosen platform

    The platform branch and the reader of `process_connections()` are picked at
    import time, so the module is executed again against a fake platform
    instead of patching the function it produced. The fake platform has no
    `Process` attribute on purpose: building one is the cost this package skips,
    and an accidental use fails here instead of in production.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture of pytest

    Returns:
        callable: Installs the fake platform and answers (module, calls)
    """
    def install(platform, connections=None, error=None, processes=None, linux=None,
                macos=None, extra=None):
        """
        Args:
            platform (str): The psutil flag to turn on, the others are off
            connections (list): Rows the system wide table answers
            error (Exception): Error the system wide table raises instead
            processes (dict): Pids to walk in the fallback, mapped to the answer
                of their reader or to the error it raises
            linux (callable): Reader of the linux branch, (kind, pid)
            macos (callable): C function of the macos branch, (pid, families, types)
            extra (dict): Attributes added to the fake platform as they are,
                used for the names of the older psutil releases

        Returns:
            "tuple[module, list]": The loaded module and the calls made to the
                fake platform, as (kind, pid)
        """
        processes = processes or {}
        calls = []

        def net_connections(kind, _pid=-1):
            calls.append((kind, _pid))
            if _pid != -1:
                answer = processes.get(_pid, [])
                if isinstance(answer, Exception):
                    raise answer
                return answer
            if error is not None:
                raise error
            return list(connections or [])

        fake = types.SimpleNamespace(
            net_connections=net_connections,
            pids=lambda: sorted(processes),
        )
        if linux is not None:
            fake._net_connections = types.SimpleNamespace(retrieve=linux)
        if macos is not None:
            fake.cext = types.SimpleNamespace(proc_net_connections=macos)
            # The raw status of the C extension, mapped like psutil maps it
            fake.TCP_STATUSES = {0: psutil.CONN_LISTEN}
        for name, value in (extra or {}).items():
            setattr(fake, name, value)
        for name in PLATFORM_FLAGS:
            monkeypatch.setattr(psutil, name, name == platform)
        monkeypatch.setattr(psutil, '_psplatform', fake)

        spec = importlib.util.spec_from_file_location(
            'alasio.ext.proc.netstat_%s' % platform.lower(), netstat_module.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, calls

    return install


class TestParseAddress:
    """Tests for _parse_address()."""

    @pytest.mark.parametrize('address, expected_ip, expected_port', [
        ('127.0.0.1:5555', '127.0.0.1', 5555),
        ('0.0.0.0:0', '0.0.0.0', 0),
        ('192.168.1.2:65535', '192.168.1.2', 65535),
        # The bracketed form is how an ipv6 address is written everywhere else,
        # the adb serial of a network device included
        ('[::1]:5555', '::1', 5555),
        ('[::]:7555', '::', 7555),
        # The bare form works because the port is the text after the last colon
        ('::1:5555', '::1', 5555),
        ('::1:0', '::1', 0),
    ])
    def test_parses_an_address(self, address, expected_ip, expected_port):
        import ipaddress

        ip, port = _parse_address(address)
        assert ip == ipaddress.ip_address(expected_ip)
        assert port == expected_port

    @pytest.mark.parametrize('address', [
        # Nothing to split
        '',
        '127.0.0.1',
        # Nothing before or after the separator
        ':5555',
        '127.0.0.1:',
        # A port is not a number, or does not fit a port
        '127.0.0.1:abc',
        '127.0.0.1:70000',
        '127.0.0.1:-1',
        # A host name is not an address, and the bracketed form needs its port
        'localhost:5555',
        '[::1]5555',
        '[::1]:',
    ])
    def test_refuses_a_malformed_address(self, address):
        with pytest.raises(ValueError):
            _parse_address(address)

    def test_the_error_is_raised_at_call_time(self, system):
        """The caller wraps the call, not the iteration, so this may not be lazy"""
        calls = system()
        with pytest.raises(ValueError):
            iter_listening_pid('127.0.0.1')
        assert calls == []


class TestIterListeningPid:
    """Tests for iter_listening_pid() against a fake connection table."""

    def test_reports_the_owner_of_a_tcp_listener(self, system):
        system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_reports_the_owner_of_a_wildcard_listener(self, system):
        """A listener of 0.0.0.0 answers on every address of its family"""
        system([tcp(1234, '0.0.0.0', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]
        assert list(iter_listening_pid('0.0.0.0:5555')) == [1234]

    def test_reports_the_owner_of_a_wildcard_ipv6_listener(self, system):
        system([tcp(1234, '::', 5555, family=socket.AF_INET6)])
        assert list(iter_listening_pid('[::1]:5555')) == [1234]
        assert list(iter_listening_pid('[::]:5555')) == [1234]

    def test_does_not_report_a_wildcard_of_another_family(self, system):
        """A v4 wildcard does not listen on a v6 address"""
        system([tcp(1234, '0.0.0.0', 5555)])
        assert list(iter_listening_pid('[::1]:5555')) == []

    def test_does_not_report_another_port(self, system):
        system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5556')) == []

    def test_does_not_report_another_address(self, system):
        system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.2:5555')) == []

    @pytest.mark.parametrize('status', [
        psutil.CONN_ESTABLISHED,
        psutil.CONN_TIME_WAIT,
        psutil.CONN_CLOSE,
    ])
    def test_does_not_report_a_connection_that_is_not_listening(self, system, status):
        """Only a listening socket owns its port, a client of it does not"""
        system([tcp(1234, '127.0.0.1', 5555, status=status)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == []

    def test_reports_the_owner_of_a_udp_socket(self, system):
        """A udp socket has no listen state, psutil answers CONN_NONE for it"""
        system([udp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_reports_the_owner_of_a_wildcard_udp_socket(self, system):
        system([udp(1234, '0.0.0.0', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_does_not_report_an_unix_socket(self, system):
        """A unix socket has a path instead of an ip and a port"""
        unix = Conn(-1, AF_UNIX, socket.SOCK_STREAM, '/tmp/a.sock', '', psutil.CONN_NONE, 1234)
        system([unix])
        assert list(iter_listening_pid('127.0.0.1:5555', kind='all')) == []

    def test_does_not_report_a_listener_of_another_family_as_udp(self, system):
        """CONN_NONE alone is not a udp socket"""
        other = Conn(-1, AF_UNIX, socket.SOCK_DGRAM, Addr('127.0.0.1', 5555), '', psutil.CONN_NONE, 1234)
        system([other])
        assert list(iter_listening_pid('127.0.0.1:5555')) == []

    def test_reports_a_pid_once(self, system):
        """The same process may hold several sockets on one port"""
        system([
            tcp(1234, '127.0.0.1', 5555),
            tcp(1234, '0.0.0.0', 5555),
            udp(1234, '127.0.0.1', 5555),
        ])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_reports_every_owner_of_the_port(self, system):
        system([
            tcp(1234, '127.0.0.1', 5555),
            tcp(5678, '127.0.0.1', 5555),
        ])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234, 5678]

    def test_does_not_report_a_listener_of_an_unknown_owner(self, system):
        """A socket the caller may not read has no pid, it is not reported"""
        system([tcp(None, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == []

    def test_passes_the_kind_through(self, system):
        calls = system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555', kind='tcp')) == [1234]
        assert calls == [('tcp', -1)]

    def test_defaults_to_inet(self, system):
        calls = system([tcp(1234, '127.0.0.1', 5555)])
        list(iter_listening_pid('127.0.0.1:5555'))
        assert calls == [('inet', -1)]


class TestProcessConnections:
    """The per-process readers, one per layout of psutil."""

    def test_windows_answers_through_the_pid_argument(self, netstat_on):
        """The class method is only `net_connections(kind, _pid=self.pid)`"""
        module, calls = netstat_on('WINDOWS', processes={1234: [tcp(None, '127.0.0.1', 5555)]})
        assert module.process_connections(1234, 'inet') == [tcp(None, '127.0.0.1', 5555)]
        assert calls == [('inet', 1234)]

    @pytest.mark.parametrize('platform', ['SUNOS', 'AIX'])
    def test_sunos_and_aix_share_the_windows_layout(self, netstat_on, platform):
        module, calls = netstat_on(platform, processes={1234: []})
        module.process_connections(1234, 'inet')
        assert calls == [('inet', 1234)]

    def test_linux_answers_through_the_instance_behind_the_module_function(self, netstat_on):
        """psutil 7 renamed the reader instance, both names are accepted"""
        seen = []

        def retrieve(kind, pid):
            seen.append((kind, pid))
            return [tcp(None, '127.0.0.1', 5555)]

        module, calls = netstat_on('LINUX', linux=retrieve)
        assert module.process_connections(1234, 'inet') == [tcp(None, '127.0.0.1', 5555)]
        assert seen == [('inet', 1234)]
        # Nothing reads the system wide table for this
        assert calls == []

    def test_linux_accepts_the_old_instance_name(self, netstat_on):
        """psutil <= 5.9 calls the instance _connections"""
        seen = []

        def retrieve(kind, pid):
            seen.append((kind, pid))
            return []

        module, _ = netstat_on('LINUX', extra={
            '_connections': types.SimpleNamespace(retrieve=retrieve),
        })
        assert module.process_connections(1234, 'inet') == []
        assert seen == [('inet', 1234)]

    def test_macos_answers_through_the_c_extension(self, netstat_on):
        seen = []

        def proc_net_connections(pid, families, types):
            seen.append((pid, families, types))
            return [(-1, socket.AF_INET, socket.SOCK_STREAM, ('127.0.0.1', 5555), (), 0)]

        module, _ = netstat_on('MACOS', macos=proc_net_connections)
        connections = module.process_connections(1234, 'inet')
        assert len(connections) == 1
        assert connections[0].laddr == Addr('127.0.0.1', 5555)
        assert connections[0].status == psutil.CONN_LISTEN
        assert seen == [(1234, [socket.AF_INET, socket.AF_INET6], [socket.SOCK_STREAM, socket.SOCK_DGRAM])]

    def test_macos_accepts_the_old_c_function_name(self, netstat_on):
        """psutil <= 5.9 calls the C function proc_connections"""
        seen = []

        def proc_connections(pid, families, types):
            seen.append(pid)
            return []

        module, _ = netstat_on('MACOS', extra={
            'cext': types.SimpleNamespace(proc_connections=proc_connections),
            'TCP_STATUSES': {},
        })
        assert module.process_connections(1234, 'inet') == []
        assert seen == [1234]

    def test_bsd_has_no_per_process_reader(self, netstat_on):
        """BSD answers the system wide table from the C extension directly"""
        module, _ = netstat_on('BSD')
        assert module.CAN_READ_ONE_PROCESS is False
        with pytest.raises(NotImplementedError):
            module.process_connections(1234, 'inet')

    @pytest.mark.parametrize('platform', ['WINDOWS', 'LINUX', 'MACOS', 'SUNOS', 'AIX'])
    def test_the_other_platforms_have_a_reader(self, netstat_on, platform):
        module, _ = netstat_on(platform, linux=lambda kind, pid: [],
                               macos=lambda pid, families, types: [])
        assert module.CAN_READ_ONE_PROCESS is True

    def test_the_reader_of_the_host_binds_at_import_time(self):
        """The branch is chosen once, by the platform flag of the running psutil"""
        from alasio.ext.proc import netstat

        assert netstat.CAN_READ_ONE_PROCESS is (psutil.WINDOWS or psutil.LINUX or psutil.MACOS
                                                or psutil.SUNOS or psutil.AIX)


class TestIterListeningPidWhenTheSystemTableIsDenied:
    """
    The fallback of the platforms that refuse the system wide table.

    macOS answers AccessDenied for psutil.net_connections() unless the caller is
    root, while the sockets of the processes of the current user stay readable
    one process at a time. Without the fallback the whole function would be
    unusable for the desktop client there.
    """

    def test_reads_the_processes_one_by_one(self, netstat_on):
        module, calls = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={
            1234: [tcp(None, '127.0.0.1', 5555)],
            5678: [tcp(None, '127.0.0.1', 5556)],
        })
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]
        # The table is still asked once, the fallback only takes over after it
        assert calls == [('inet', -1), ('inet', 1234), ('inet', 5678)]

    def test_reports_the_pid_of_the_process_it_read(self, netstat_on):
        """The per-process answer carries no pid, the loop is the one that knows it"""
        module, _ = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={
            1234: [tcp(None, '127.0.0.1', 5555)],
        })
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_reports_a_pid_once_for_several_sockets(self, netstat_on):
        module, _ = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={
            1234: [tcp(None, '127.0.0.1', 5555), tcp(None, '0.0.0.0', 5555)],
        })
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]

    @pytest.mark.parametrize('error', [
        psutil.AccessDenied(4),
        psutil.NoSuchProcess(4),
        psutil.ZombieProcess(4),
        # What the platform readers raise before psutil translates them
        PermissionError(13, 'Access is denied'),
        FileNotFoundError(2, 'No such process'),
    ])
    def test_skips_a_process_it_may_not_read(self, netstat_on, error):
        module, _ = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={
            4: error,
            1234: [tcp(None, '127.0.0.1', 5555)],
        })
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_reads_the_processes_through_the_linux_reader(self, netstat_on):
        seen = []

        def retrieve(kind, pid):
            seen.append((kind, pid))
            return [tcp(None, '127.0.0.1', 5555)] if pid == 1234 else []

        module, _ = netstat_on('LINUX', error=psutil.AccessDenied(),
                               processes={1234: [], 5678: []}, linux=retrieve)
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]
        assert seen == [('inet', 1234), ('inet', 5678)]

    def test_reads_the_processes_through_the_macos_c_extension(self, netstat_on):
        seen = []

        def proc_net_connections(pid, families, types):
            seen.append(pid)
            if pid == 1234:
                return [(-1, socket.AF_INET, socket.SOCK_STREAM, ('127.0.0.1', 5555), (), 0)]
            return []

        module, _ = netstat_on('MACOS', error=psutil.AccessDenied(),
                               processes={1234: [], 5678: []}, macos=proc_net_connections)
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]
        assert seen == [1234, 5678]

    def test_a_platform_without_a_reader_raises(self, netstat_on):
        """BSD has nothing to fall back to, the refusal is not hidden"""
        module, _ = netstat_on('BSD', error=psutil.AccessDenied(), processes={1234: []})
        with pytest.raises(psutil.AccessDenied):
            module.iter_listening_pid('127.0.0.1:5555')

    def test_nothing_readable_is_an_empty_answer(self, netstat_on):
        """A platform that denies every process answers nothing, not an error"""
        module, _ = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={})
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == []

    def test_another_error_is_not_swallowed(self, system):
        """Only a denied table is worth the fallback, a broken one is not"""
        system(error=RuntimeError('unexpected'))
        with pytest.raises(RuntimeError):
            iter_listening_pid('127.0.0.1:5555')


class TestConnectionKinds:
    """Tests for the kind argument, which the platform modules do not check."""

    @pytest.mark.parametrize('kind', ['tcp', 'tcp4', 'tcp6', 'udp', 'inet', 'inet4', 'inet6', 'all'])
    def test_accepts_the_kinds_of_psutil(self, system, kind):
        calls = system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555', kind=kind)) == [1234]
        assert calls == [(kind, -1)]

    @pytest.mark.parametrize('kind', ['tcp5', 'TCP', '', None])
    def test_refuses_another_kind(self, system, kind):
        calls = system([tcp(1234, '127.0.0.1', 5555)])
        with pytest.raises(ValueError):
            iter_listening_pid('127.0.0.1:5555', kind=kind)
        assert calls == []


class TestAvoidsTheProcessWrapper:
    """
    The package exists to skip the psutil.Process wrapper.

    The wrapper creates a lock, reads the creation time of every process it is
    built for, and re-checks that the pid was not reused before every call. A
    scan that builds one of them per process pays for all of it, which is the
    cost this package was written to avoid.
    """

    @pytest.fixture
    def forbidden(self, monkeypatch):
        """
        Make psutil.Process fail if anything builds one

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of pytest
        """
        def build(pid):
            raise AssertionError('psutil.Process(%s) was built' % pid)

        monkeypatch.setattr(psutil, 'Process', build)

    def test_the_system_table_needs_no_process(self, system, forbidden):
        system([tcp(1234, '127.0.0.1', 5555)])
        assert list(iter_listening_pid('127.0.0.1:5555')) == [1234]

    def test_the_fallback_needs_no_process(self, netstat_on, forbidden):
        module, _ = netstat_on('WINDOWS', error=psutil.AccessDenied(), processes={
            1234: [tcp(None, '127.0.0.1', 5555)],
        })
        assert list(module.iter_listening_pid('127.0.0.1:5555')) == [1234]

    @pytest.mark.parametrize('platform', ['WINDOWS', 'LINUX', 'MACOS', 'SUNOS', 'AIX'])
    def test_the_reader_of_every_platform_needs_no_process(self, netstat_on, forbidden, platform):
        module, _ = netstat_on(platform, processes={1234: []}, linux=lambda kind, pid: [],
                               macos=lambda pid, families, types: [])
        assert module.process_connections(1234, 'inet') == []


class TestPackageExport:
    """The package exports the function a caller is meant to use."""

    def test_the_package_exports_the_function(self):
        import alasio.ext.proc as proc

        assert proc.iter_listening_pid is iter_listening_pid
        assert 'iter_listening_pid' in proc.__all__

    def test_the_package_exports_nothing_else_of_the_module(self):
        """The parsing and the listen check are helpers of the module"""
        import alasio.ext.proc as proc

        assert not hasattr(proc, 'parse_address')
        assert not hasattr(proc, 'is_listening')
        assert not hasattr(proc, 'process_connections')
