"""
Tests for alasio.backend.app.asgi.create_config.

Focus: the hypercorn SSL wiring. hypercorn Config uses `keyfile` /
`certfile` field names (not uvicorn-style `ssl_keyfile` /
`ssl_certfile`); assigning the wrong names would silently create plain
instance attributes and leave the port plaintext.
"""

import pytest
from exceptiongroup import ExceptionGroup

from alasio.backend.app.asgi import BindError, _find_bind_error, _log_bind_occupants, create_config
from alasio.backend.auth.password import WEAK_PASSWORD_MESSAGE, is_weak_password
from alasio.logger import logger


class FakeBackend:
    def __init__(self, ssl, pwd=None):
        self.Host = ''
        self.Port = 0
        self.Password = pwd
        self.WebuiSSLKey = '/path/key.pem' if ssl else None
        self.WebuiSSLCert = '/path/cert.pem' if ssl else None


class FakeDeployData:
    def __init__(self, ssl, pwd=None):
        self.Backend = FakeBackend(ssl, pwd)
        # create_config reads `DeployConfig().config.data`
        self.data = self
        # create_config reads the strength flag off the config object
        # (YamlConfigWithPassword.weak_password)
        self.weak_password = bool(pwd) and is_weak_password(pwd)
        # create_config reformats the config after reading it
        self.write_calls = 0

    def show(self):
        # create_config logs the deploy config through `.config.show()`
        pass

    def write(self, skip_same=True):
        # create_config rewrites the config so read errors / comments are
        # normalized (YamlConfig.write); the fake only records the call
        self.write_calls += 1
        return False


class FakeDeployConfig:
    def __init__(self, ssl, pwd=None):
        self.config = FakeDeployData(ssl, pwd)


class TestCreateConfig:
    def test_ssl_sets_hypercorn_keyfile_certfile(self, monkeypatch):
        """SSL configured: hypercorn must be given keyfile/certfile."""
        monkeypatch.setattr(
            'alasio.backend.app.asgi.apply_hypercorn_exclusivity_patch', lambda: None)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.DeployConfig',
            lambda: FakeDeployConfig(ssl=True),
        )

        config = create_config([])

        # the field names hypercorn actually reads
        assert config.keyfile == '/path/key.pem'
        assert config.certfile == '/path/cert.pem'
        assert config.ssl_enabled

    def test_no_ssl_leaves_plaintext(self, monkeypatch):
        """No SSL configured: hypercorn stays plaintext."""
        monkeypatch.setattr(
            'alasio.backend.app.asgi.apply_hypercorn_exclusivity_patch', lambda: None)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.DeployConfig',
            lambda: FakeDeployConfig(ssl=False),
        )

        config = create_config([])

        assert config.keyfile is None
        assert config.certfile is None
        assert not config.ssl_enabled

    def test_reformats_deploy_yaml_after_read(self, monkeypatch):
        """The loaded config is written back, so the file is normalized
        (comments / read errors) before the backend serves"""
        monkeypatch.setattr(
            'alasio.backend.app.asgi.apply_hypercorn_exclusivity_patch', lambda: None)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        fake = FakeDeployConfig(ssl=False)
        monkeypatch.setattr('alasio.backend.app.asgi.DeployConfig', lambda: fake)

        create_config([])

        assert fake.config.write_calls == 1


class TestCreateConfigPasswordWarning:
    """
    A password failing the strength rule is not rejected by the yaml
    validation (a validation failure would fall back to the default and
    drop the password the user set); it is kept as is and reported with
    a startup warning, the admission gate refuses remote access with it.
    """

    def make_config(self, monkeypatch, pwd):
        """
        Args:
            monkeypatch:
            pwd (str | None): The configured Backend.Password

        Returns:
            Config: The hypercorn config built by create_config
        """
        monkeypatch.setattr(
            'alasio.backend.app.asgi.apply_hypercorn_exclusivity_patch', lambda: None)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.DeployConfig',
            lambda: FakeDeployConfig(ssl=False, pwd=pwd),
        )
        return create_config([])

    def test_weak_password_warns(self, monkeypatch):
        """A too weak password is warned about, the backend still serves."""
        with logger.mock_capture_writer() as capture:
            config = self.make_config(monkeypatch, '1234567')
        assert capture.fd.any_contains(WEAK_PASSWORD_MESSAGE)
        assert config.bind

    @pytest.mark.parametrize('pwd', [
        # no password configured
        None,
        '',
        # the boundary and above pass the rule
        '12345678',
        'a strong passphrase',
    ])
    def test_no_warning(self, monkeypatch, pwd):
        with logger.mock_capture_writer() as capture:
            self.make_config(monkeypatch, pwd)
        assert not capture.fd.any_contains(WEAK_PASSWORD_MESSAGE)


class TestLogBindOccupants:
    """Tests for the bind failure diagnostic _log_bind_occupants()."""

    def test_logs_pid_and_cmdline(self, monkeypatch):
        """The owner of the port and its command line are logged at error level"""
        calls = []

        def iter_listening_pid(bind):
            calls.append(bind)
            return [1234]

        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', iter_listening_pid)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.get_cmdline',
            lambda pid: ['C:/Python/python.exe', '-m', 'alasio.backend'],
        )

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['0.0.0.0:8000'])

        assert calls == ['0.0.0.0:8000']
        assert capture.concat() == """\
ERROR | Port 0.0.0.0:8000 is occupied by pid=1234 cmdline=['C:/Python/python.exe', '-m', 'alasio.backend']
"""

    def test_logs_the_pid_when_the_cmdline_cannot_be_read(self, monkeypatch):
        """A pid without a readable command line still names the owner"""
        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', lambda bind: [1234])
        monkeypatch.setattr('alasio.backend.app.asgi.get_cmdline', lambda pid: [])

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['127.0.0.1:8000'])

        assert capture.concat() == """\
ERROR | Port 127.0.0.1:8000 is occupied by pid=1234 cmdline=<unreadable>
"""

    def test_logs_when_no_pid_is_found(self, monkeypatch):
        """The port may be held by another user or its process may not be visible"""
        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', lambda bind: [])

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['127.0.0.1:8000'])

        assert capture.concat() == """\
ERROR | No listening process found for 127.0.0.1:8000
"""

    def test_logs_a_parse_error_and_continues(self, monkeypatch):
        """An address that cannot be parsed is logged, the next bind is still read"""
        def iter_listening_pid(bind):
            if bind == 'localhost:8000':
                raise ValueError('Invalid ip in address: "localhost:8000"')
            return [1234]

        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', iter_listening_pid)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.get_cmdline',
            lambda pid: ['C:/Python/python.exe'],
        )

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['localhost:8000', '127.0.0.1:8001'])

        assert capture.concat() == """\
ERROR | Failed to identify the process listening on localhost:8000: ValueError: Invalid ip in address: "localhost:8000"
ERROR | Port 127.0.0.1:8001 is occupied by pid=1234 cmdline=['C:/Python/python.exe']
"""

    def test_logs_every_pid_once_per_line(self, monkeypatch):
        """Every owner of the port is reported on its own line"""
        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', lambda bind: [1234, 5678])
        cmdlines = {
            1234: ['a.exe'],
            5678: ['b.exe', '--port', '8000'],
        }
        monkeypatch.setattr('alasio.backend.app.asgi.get_cmdline', lambda pid: cmdlines[pid])

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['127.0.0.1:8000'])

        assert capture.concat() == """\
ERROR | Port 127.0.0.1:8000 is occupied by pid=1234 cmdline=['a.exe']
ERROR | Port 127.0.0.1:8000 is occupied by pid=5678 cmdline=['b.exe', '--port', '8000']
"""

    def test_skips_binds_without_an_ip_and_port(self, monkeypatch):
        """A unix socket or an inherited fd has no listening process to look up"""
        def iter_listening_pid(bind):
            raise AssertionError('unexpected lookup of %s' % bind)

        monkeypatch.setattr('alasio.backend.app.asgi.iter_listening_pid', iter_listening_pid)

        with logger.mock_capture_writer() as capture:
            _log_bind_occupants(['unix:/tmp/alasio.sock', 'fd://3'])

        assert capture.concat() == ''


class TestBindError:
    """Tests for the custom bind failure exception."""

    def test_wraps_binds_and_original_error(self):
        cause = OSError(10048, 'address in use')
        error = BindError(['127.0.0.1:8000'], cause)
        assert isinstance(error, OSError)
        assert error.binds == ['127.0.0.1:8000']
        assert error.error is cause
        assert str(error) == "Failed to bind ['127.0.0.1:8000']: OSError: [Errno 10048] address in use"


class TestFindBindError:
    """Tests for finding a BindError inside hypercorn exception groups."""

    @staticmethod
    def make_bind_error():
        """
        Build a BindError around a plain OSError

        Returns:
            BindError: Bind error for the test
        """
        return BindError(['127.0.0.1:8000'], OSError(10048, 'address in use'))

    def test_finds_bind_error_in_nested_groups(self):
        error = self.make_bind_error()
        exc = ExceptionGroup('outer', [ExceptionGroup('inner', [error])])
        assert _find_bind_error(exc) is error

    def test_accepts_a_bare_bind_error(self):
        error = self.make_bind_error()
        assert _find_bind_error(error) is error

    def test_returns_none_for_another_failure(self):
        exc = ExceptionGroup('outer', [ValueError('broken')])
        assert _find_bind_error(exc) is None

    def test_returns_none_for_a_plain_oserror(self):
        exc = ExceptionGroup('outer', [OSError(13, 'permission denied')])
        assert _find_bind_error(exc) is None


class TestBindAnnounce:
    """
    After a successful bind the backend must announce command:started to
    the supervisor pipe, so recv_loop's startup window (and with it the
    stdin listener) starts without waiting out startup_timeout.
    """

    def test_create_sockets_announces_started(self, monkeypatch, free_port):
        import builtins
        import multiprocessing

        parent_conn, child_conn = multiprocessing.Pipe()
        monkeypatch.setattr(builtins, '__mpipe_conn__', child_conn, raising=False)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.DeployConfig',
            lambda: FakeDeployConfig(ssl=False),
        )

        config = create_config(['--host', '127.0.0.1', '--port', str(free_port)])
        sockets = config.create_sockets()
        try:
            assert parent_conn.poll(timeout=1)
            assert parent_conn.recv_bytes() == b'command:started'
        finally:
            for sock in sockets.secure_sockets + sockets.insecure_sockets:
                sock.close()
            parent_conn.close()
            child_conn.close()

    def test_bind_failure_does_not_announce(self, monkeypatch):
        """
        A bind failure (port in use) must raise without announcing: the
        startup window stays open, so the supervisor treats the crash as a
        startup failure instead of restart-looping.
        """
        import builtins
        import multiprocessing
        import socket
        import sys

        # Occupy a port so create_sockets' bind must fail. On Windows the
        # blocker needs SO_EXCLUSIVEADDRUSE: a plain bind could otherwise
        # succeed against it (the port preemption the exclusivity patch
        # exists to prevent).
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == 'win32':
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        blocker.bind(('127.0.0.1', 0))
        blocker.listen()
        port = blocker.getsockname()[1]

        parent_conn, child_conn = multiprocessing.Pipe()
        monkeypatch.setattr(builtins, '__mpipe_conn__', child_conn, raising=False)
        monkeypatch.setattr('alasio.ext.env.set_project_root', lambda root: None)
        monkeypatch.setattr(
            'alasio.backend.app.asgi.DeployConfig',
            lambda: FakeDeployConfig(ssl=False),
        )

        config = create_config(['--host', '127.0.0.1', '--port', str(port)])
        try:
            with pytest.raises(BindError) as info:
                config.create_sockets()
            assert info.value.binds == [f'127.0.0.1:{port}']
            assert isinstance(info.value.error, OSError)
            assert not isinstance(info.value.error, BindError)
            assert info.value.__cause__ is info.value.error
            # no announce: the startup window must stay open on bind failure.
            # announce_started() lives in create_sockets() and runs after the
            # bind, so nothing can be written once it raised
            assert not parent_conn.poll()
        finally:
            blocker.close()
            parent_conn.close()
            child_conn.close()
