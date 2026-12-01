"""
Tests for DeploymentGateMiddleware (merged admission + login gate).

The middleware is the single web entrance: rule A (no password -> only
electron token passes), rule B (lan mode -> lan sources only) and the
login layer (JWT cookie) run inside one middleware in a fixed order
(admission first, then login). It must never be split or reordered.

The login layer keeps the endpoints that authenticate themselves and the
requests carrying a valid electron token out: that token is the desktop
client's own credential, because the page it embeds lives in an iframe of
app://bundle where the browser never stores the SameSite=strict cookie.
"""

import json

import pytest

from alasio.backend.auth.auth import JWT_MANAGER
from alasio.backend.middleware.gate import DeploymentGateMiddleware, _request_netloc
from alasio.backend.mpipe.token_backend import token_table


class CaptureApp:
    """Records whether the inner app was reached."""

    def __init__(self):
        self.called = False

    async def __call__(self, scope, receive, send):
        self.called = True
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})


def make_scope(scope_type, path='/api/test', host='127.0.0.1', headers=None, scheme='http', query_string=b'',
               server=('127.0.0.1', 22267)):
    """
    Build a minimal ASGI scope.

    Args:
        scope_type (str): 'http' or 'websocket'
        path (str):
        host (str): The TCP peer address
        headers (list): Raw header pairs
        scheme (str): 'http', 'https', 'ws' or 'wss'
        query_string (bytes):
        server (tuple | None): The ASGI server address

    Returns:
        Scope:
    """
    return {
        'type': scope_type,
        'method': 'GET',
        'path': path,
        'headers': headers or [],
        'client': (host, 12345),
        'query_string': query_string,
        'scheme': scheme,
        'server': server,
    }


def make_http_scope(**kwargs):
    return make_scope('http', **kwargs)


def make_ws_scope(**kwargs):
    return make_scope('websocket', **kwargs)


async def call_gate(mw, scope):
    """
    Run the middleware against a scope and collect the sent messages.

    Args:
        mw (DeploymentGateMiddleware):
        scope (Scope):

    Returns:
        list: The messages sent through `send`
    """
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    await mw(scope, receive, send)
    return sent


def status_of(sent):
    """
    Args:
        sent (list): Messages sent by the middleware

    Returns:
        int | None: The http response status, or None if none was sent
    """
    for message in sent:
        if message['type'] == 'http.response.start':
            return message['status']
    return None


def body_of(sent):
    """
    Args:
        sent (list): Messages sent by the middleware

    Returns:
        bytes: The http response body, or b'' if none was sent
    """
    for message in sent:
        if message['type'] == 'http.response.body':
            return message['body']
    return b''


def ws_closed(sent):
    """
    Args:
        sent (list): Messages sent by the middleware

    Returns:
        int | None: The websocket close code, or None if not closed
    """
    for message in sent:
        if message['type'] == 'websocket.close':
            return message['code']
    return None


def redirect_of(sent):
    """
    Extract the redirect (http or websocket denial response) from the
    sent messages.

    Args:
        sent (list): Messages sent by the middleware

    Returns:
        tuple[int, dict] | None: (status, header dict) when a redirect
            response was sent, or None otherwise
    """
    for message in sent:
        if message['type'] in ('http.response.start', 'websocket.http.response.start'):
            return message['status'], dict(message.get('headers') or [])
    return None


class FakeBackend:
    def __init__(self, ssl):
        self.WebuiSSLCert = 'cert.pem' if ssl else ''
        self.WebuiSSLKey = 'key.pem' if ssl else ''


class FakeDeployData:
    def __init__(self, ssl):
        self.Backend = FakeBackend(ssl)


@pytest.fixture(autouse=True)
def reset_token_table():
    """The token table is a module-level singleton; clear it per test."""
    yield
    token_table._tokens.clear()


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    """Default: no password configured; tests override as needed."""
    # setitem on the instance dict shadows the cached_property without
    # evaluating it: setattr() reads the attribute to check it exists, which
    # would open the user deploy.yaml and gui.db
    # 32 bytes or more: pyjwt warns below the RFC 7518 Section 3.2 minimum for HS256
    monkeypatch.setitem(JWT_MANAGER.__dict__, 'secret', b'test-secret' * 4)
    monkeypatch.setitem(JWT_MANAGER.__dict__, 'pwd', '')
    yield
    monkeypatch.undo()


@pytest.fixture
def gate(monkeypatch):
    """Factory: build a middleware + CaptureApp pair with a fake deploy data."""

    def make(ssl=False):
        app = CaptureApp()
        mw = DeploymentGateMiddleware(app)
        monkeypatch.setattr(
            DeploymentGateMiddleware, '_deploy_data',
            staticmethod(lambda: FakeDeployData(ssl)),
        )
        return mw, app

    return make


def set_password(monkeypatch, pwd='secret-password'):
    # the default must pass the strength rule, otherwise every test that
    # needs a usable password would silently fall into rule A
    # the same as auth_env: never evaluate the cached_property, it reads the
    # user deploy.yaml / gui.db
    monkeypatch.setitem(JWT_MANAGER.__dict__, 'pwd', pwd)


def valid_cookie_header():
    token = JWT_MANAGER.create()
    return [(b'cookie', b'alasio_token=' + token.encode())]


class TestRuleA:
    """No usable password (none, or configured but too weak): only
    requests carrying a valid electron token pass."""

    @pytest.mark.trio
    async def test_http_without_token_403(self, gate):
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope())
        assert status_of(sent) == 403
        assert not app.called

    @pytest.mark.trio
    async def test_http_with_forged_token_403(self, gate):
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(headers=[(b'x-alasio-token', b'forged')]))
        assert status_of(sent) == 403
        assert not app.called

    @pytest.mark.trio
    async def test_http_with_valid_token_passes(self, gate):
        token_table.seed_from_supervisor(('tok1',))
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(headers=[(b'x-alasio-token', b'tok1')]))
        assert status_of(sent) == 200
        assert app.called

    @pytest.mark.trio
    async def test_static_resources_pass_without_token(self, gate):
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(path='/favicon.png'))
        assert status_of(sent) == 200
        assert app.called

    @pytest.mark.trio
    async def test_ws_without_token_rejected_4001(self, gate):
        mw, app = gate()
        sent = await call_gate(mw, make_ws_scope())
        assert ws_closed(sent) == 4001
        assert not app.called

    @pytest.mark.trio
    async def test_ws_with_valid_token_passes(self, gate):
        token_table.seed_from_supervisor(('tok1',))
        mw, app = gate()
        sent = await call_gate(mw, make_ws_scope(headers=[(b'x-alasio-token', b'tok1')]))
        assert ws_closed(sent) is None
        assert app.called

    @pytest.mark.trio
    async def test_logout_still_refused_without_password(self, gate):
        # rule A runs before the login layer, so the login-layer exemption of
        # the logout endpoint does not turn it into an opening: without a
        # password only the electron client may reach it
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(path='/api/auth/logout'))
        assert status_of(sent) == 403
        assert json.loads(body_of(sent)) == {'err': 'DEPLOY_PASSWORD_NOT_SET'}
        assert not app.called


class TestRuleAWeakPassword:
    """A configured password failing the strength rule is treated as
    unset: remote access is refused, only the electron client passes.
    The error key names the rule so the login page can guide the user."""

    WEAK = '1234567'

    @pytest.mark.trio
    async def test_weak_password_http_403_too_weak(self, gate, monkeypatch):
        set_password(monkeypatch, self.WEAK)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope())
        assert status_of(sent) == 403
        # the error key alone says why, no extra data is sent
        assert json.loads(body_of(sent)) == {'err': 'DEPLOY_PASSWORD_TOO_WEAK'}
        assert not app.called

    @pytest.mark.trio
    async def test_weak_password_ws_rejected_4001(self, gate, monkeypatch):
        set_password(monkeypatch, self.WEAK)
        mw, app = gate()
        sent = await call_gate(mw, make_ws_scope())
        assert ws_closed(sent) == 4001
        assert not app.called

    @pytest.mark.trio
    async def test_weak_password_with_electron_token_passes(self, gate, monkeypatch):
        # treated as unset: the local electron client still passes rule A.
        # /api/test with the electron token but no JWT passes the login
        # layer too: the token is the desktop client's own credential (it
        # embeds the page in an iframe of app://bundle, a third-party
        # context that never stores the SameSite=strict login cookie)
        set_password(monkeypatch, self.WEAK)
        token_table.seed_from_supervisor(('tok1',))
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(headers=[(b'x-alasio-token', b'tok1')]))
        assert status_of(sent) == 200
        assert app.called
        # the renewal endpoint stays exempt as well (it is what issues the
        # JWT a remote browser holds)
        sent = await call_gate(mw, make_http_scope(
            path='/api/auth/renew', headers=[(b'x-alasio-token', b'tok1')]))
        assert status_of(sent) == 200
        assert app.called

    @pytest.mark.trio
    async def test_min_length_password_is_accepted(self, gate, monkeypatch):
        # boundary: a password of exactly 8 characters passes the rule,
        # so the login layer runs (401 without a JWT) instead of rule A
        # refusing (403)
        set_password(monkeypatch, '1' * 8)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope())
        assert status_of(sent) == 401
        assert not app.called


class TestRuleB:
    """Lan mode (no SSL): only lan sources pass."""

    # the exempt path skips the login layer so only the source check runs
    PATH = '/api/auth/renew'

    @pytest.mark.parametrize('host', [
        '127.0.0.1', '::1', '10.1.2.3', '172.16.0.1', '172.31.255.255',
        '192.168.1.5', '169.254.1.1', 'fe80::1', 'fd00::1',
    ])
    @pytest.mark.trio
    async def test_lan_sources_allowed(self, gate, monkeypatch, host):
        set_password(monkeypatch)
        mw, app = gate()
        await call_gate(mw, make_http_scope(path=self.PATH, host=host))
        assert app.called

    @pytest.mark.parametrize('host', [
        '8.8.8.8', '100.64.0.1', '2001:db8::1', '203.0.113.5',
    ])
    @pytest.mark.trio
    async def test_public_sources_rejected(self, gate, monkeypatch, host):
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(path=self.PATH, host=host))
        assert status_of(sent) == 403
        assert not app.called

    @pytest.mark.trio
    async def test_public_mode_skips_source_check(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate(ssl=True)
        # public mode only serves https; plaintext is redirected by
        # rule C before the source check would run
        await call_gate(mw, make_http_scope(path=self.PATH, host='8.8.8.8', scheme='https'))
        assert app.called

    @pytest.mark.trio
    async def test_unknown_host_refused(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(path=self.PATH, host='not-an-ip'))
        assert status_of(sent) == 403
        assert not app.called


class TestLoginLayer:
    """Login layer (JWT cookie) on /api http routes."""

    @pytest.mark.trio
    async def test_no_jwt_401(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope())
        assert status_of(sent) == 401
        assert not app.called

    @pytest.mark.trio
    async def test_invalid_jwt_401(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(headers=[(b'cookie', b'alasio_token=not-a-jwt')]))
        assert status_of(sent) == 401
        assert not app.called

    @pytest.mark.trio
    async def test_valid_jwt_passes(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate()
        await call_gate(mw, make_http_scope(headers=valid_cookie_header()))
        assert app.called

    @pytest.mark.trio
    async def test_exempt_endpoints_skip_login(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate()
        # no JWT cookie, but /api/auth/login performs the auth itself
        await call_gate(mw, make_http_scope(path='/api/auth/login'))
        assert app.called

    @pytest.mark.trio
    async def test_logout_skips_login(self, gate, monkeypatch):
        # a stale or expired cookie must still be clearable: the endpoint ends
        # a session instead of using one, and deleting a cookie grants nothing
        set_password(monkeypatch)
        mw, app = gate()
        await call_gate(mw, make_http_scope(path='/api/auth/logout'))
        assert app.called

    @pytest.mark.trio
    async def test_electron_token_skips_login(self, gate, monkeypatch):
        # The desktop client embeds the page in an iframe of app://bundle, a
        # third-party context where the browser never stores the
        # SameSite=strict login cookie: its requests carry the electron
        # token instead, the same proof the ws handshake accepts
        set_password(monkeypatch)
        token_table.seed_from_supervisor(('tok1',))
        mw, app = gate()
        await call_gate(mw, make_http_scope(headers=[(b'x-alasio-token', b'tok1')]))
        assert app.called

    @pytest.mark.trio
    async def test_forged_electron_token_still_401(self, gate, monkeypatch):
        # the exemption follows the token table, not the header: a cross-site
        # page cannot forge the header into a capability, and it carries no
        # JWT cookie either (SameSite=strict), so a cross-site request is
        # refused exactly as it was before
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(headers=[(b'x-alasio-token', b'forged')]))
        assert status_of(sent) == 401
        assert not app.called

    @pytest.mark.trio
    async def test_ws_scope_not_login_gated(self, gate, monkeypatch):
        # the ws handshake validates the JWT inside serve() so it can
        # close(4001) after accept; the middleware must pass it through
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_ws_scope())
        assert ws_closed(sent) is None
        assert app.called


class TestRequestNetloc:
    """The authority of the redirect target: the host header or the server."""

    @pytest.mark.parametrize('host_header, netloc', [
        # a reg name, with or without the port
        (b'example.com', 'example.com'),
        (b'example.com:22267', 'example.com:22267'),
        (b'127.0.0.1:22267', '127.0.0.1:22267'),
        # a bracketed ipv6 address keeps its brackets
        (b'[::1]', '[::1]'),
        (b'[::1]:22267', '[::1]:22267'),
        # the value is taken as sent, the case of the host included
        (b'Example.COM:80', 'Example.COM:80'),
    ])
    def test_host_header(self, host_header, netloc):
        """A host header that is an authority is the one of the target."""
        scope = make_http_scope(headers=[(b'host', host_header)])
        assert _request_netloc(scope) == netloc

    @pytest.mark.parametrize('host_header', [
        # an unclosed ipv6 bracket
        b'[bad',
        # a space, not a host character
        b'a b',
        # a path, a userinfo, a query and a fragment hidden in the header
        b'evil.com/x', b'user@evil.com', b'example.com?x=1', b'example.com#f',
        # a port out of range, an empty and a unicode host
        b'example.com:99999', b'', '例子.测试'.encode('utf-8'),
    ])
    def test_invalid_host_header_falls_back_to_the_server(self, host_header):
        """A header that is not an authority is dropped, the server is used."""
        scope = make_http_scope(headers=[(b'host', host_header)])
        assert _request_netloc(scope) == '127.0.0.1:22267'

    def test_no_host_header(self):
        """Without a host header the server address is the authority."""
        assert _request_netloc(make_http_scope()) == '127.0.0.1:22267'

    def test_nothing_to_redirect_to(self):
        """Neither a usable header nor a server address: no authority."""
        assert _request_netloc(make_http_scope(headers=[(b'host', b'[bad')], server=None)) is None
        assert _request_netloc(make_http_scope(server=None)) is None

    @pytest.mark.parametrize('scheme, server, netloc', [
        # a bare ipv6 address gets the brackets an authority needs
        ('http', ('::1', 22267), '[::1]:22267'),
        ('ws', ('::1', 22267), '[::1]:22267'),
        # the port of the scheme is left out, like the url of the scope
        ('http', ('127.0.0.1', 80), '127.0.0.1'),
        ('http', ('127.0.0.1', 81), '127.0.0.1:81'),
        # an already bracketed address is kept as it is
        ('http', ('[::1]', 22267), '[::1]:22267'),
    ])
    def test_server_netloc(self, scheme, server, netloc):
        """The server address of the scope builds the authority."""
        scope = make_http_scope(scheme=scheme, server=server)
        assert _request_netloc(scope) == netloc


class TestRuleC:
    """Rule C (SSL enforcement): public mode never serves plaintext."""

    @pytest.mark.trio
    async def test_http_plaintext_redirected_308(self, gate):
        # no host header: falls back to the server address (with port)
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(scheme='http'))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert headers[b'location'] == b'https://127.0.0.1:22267/api/test'
        assert not app.called

    @pytest.mark.trio
    async def test_ws_plaintext_redirected_307(self, gate):
        # websocket denial response: the browser re-handshakes over wss
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_ws_scope(scheme='ws'))
        status_code, headers = redirect_of(sent)
        assert status_code == 307
        assert headers[b'location'] == b'wss://127.0.0.1:22267/api/test'
        assert not app.called

    @pytest.mark.trio
    async def test_redirect_keeps_host_port_and_query(self, gate):
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(
            scheme='http',
            query_string=b'x=1&y=2',
            headers=[(b'host', b'example.com:22267')],
        ))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert headers[b'location'] == b'https://example.com:22267/api/test?x=1&y=2'
        assert not app.called

    @pytest.mark.parametrize('host_header', [
        # a malformed host header, an unclosed ipv6 bracket
        b'[bad',
        # a host header http cannot carry: the host is the punycode of the idn
        '例子.测试'.encode('utf-8'),
        # a header that would move the redirect target out of the host
        b'evil.com/x',
        b'user@evil.com',
    ])
    @pytest.mark.trio
    async def test_redirect_ignores_invalid_host(self, gate, host_header):
        # a host header that is not a host is dropped and the url is built
        # from the server address: the connection is still upgraded, the
        # header value never reaches the redirect target
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(
            scheme='http',
            headers=[(b'host', host_header)],
        ))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert headers[b'location'] == b'https://127.0.0.1:22267/api/test'
        assert not app.called

    @pytest.mark.parametrize('host_header, location', [
        (b'example.com:22267', b'https://example.com:22267/api/test'),
        (b'[::1]:22267', b'https://[::1]:22267/api/test'),
    ])
    @pytest.mark.trio
    async def test_redirect_keeps_a_valid_host(self, gate, host_header, location):
        # a host header that is a host (a bracketed ipv6 address included)
        # is the authority of the redirect target
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(
            scheme='http',
            headers=[(b'host', host_header)],
        ))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert headers[b'location'] == location
        assert not app.called

    @pytest.mark.trio
    async def test_redirect_refused_without_server_address(self, gate):
        # neither a host header nor a server address: there is nothing
        # to redirect to, the plaintext connection is refused with 400
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(scheme='http', server=None))
        assert status_of(sent) == 400
        assert not app.called

    @pytest.mark.trio
    async def test_redirect_of_a_bare_ipv6_server_address(self, gate):
        # a bare ipv6 address of the server is bracketed by the middleware:
        # the redirect target is a usable url the browser can resolve
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(
            scheme='http',
            headers=[(b'host', b'[bad')],
            server=('::1', 22267),
        ))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert headers[b'location'] == b'https://[::1]:22267/api/test'
        assert not app.called

    @pytest.mark.trio
    async def test_https_passes_with_hsts(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate(ssl=True)
        # /api/auth/renew is exempt from the login layer: only the
        # scheme enforcement + admission rules run
        sent = await call_gate(mw, make_http_scope(scheme='https', path='/api/auth/renew'))
        assert status_of(sent) == 200
        assert app.called
        status_code, headers = redirect_of(sent)
        assert headers[b'strict-transport-security'] == b'max-age=31536000'

    @pytest.mark.trio
    async def test_wss_passes(self, gate, monkeypatch):
        set_password(monkeypatch)
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_ws_scope(scheme='wss'))
        assert ws_closed(sent) is None
        assert app.called

    @pytest.mark.trio
    async def test_hsts_not_added_to_plaintext_redirect(self, gate):
        # HSTS only appears on https responses (browsers ignore it on
        # plaintext responses anyway)
        mw, app = gate(ssl=True)
        sent = await call_gate(mw, make_http_scope(scheme='http'))
        status_code, headers = redirect_of(sent)
        assert status_code == 308
        assert b'strict-transport-security' not in headers

    @pytest.mark.trio
    async def test_plaintext_allowed_in_lan_mode(self, gate, monkeypatch):
        # no SSL configured: http/ws keep working, no redirect, no HSTS
        set_password(monkeypatch)
        mw, app = gate(ssl=False)
        sent = await call_gate(mw, make_http_scope(scheme='http', path='/api/auth/renew'))
        assert status_of(sent) == 200
        assert app.called
        status_code, headers = redirect_of(sent)
        assert b'strict-transport-security' not in headers


class TestRuleOrder:
    """Admission rules run before the login layer (403 beats 401)."""

    @pytest.mark.trio
    async def test_no_password_no_token_is_403_not_401(self, gate):
        # default fixture: no password -> rule A rejects before the
        # login layer would answer 401
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope())
        assert status_of(sent) == 403
        assert not app.called

    @pytest.mark.trio
    async def test_rule_b_runs_before_login(self, gate, monkeypatch):
        # public source + valid jwt: rule B rejects with 403, the login
        # layer never runs (a valid jwt would have passed it)
        set_password(monkeypatch)
        mw, app = gate()
        sent = await call_gate(mw, make_http_scope(host='8.8.8.8', headers=valid_cookie_header()))
        assert status_of(sent) == 403
        assert not app.called


class TestNonHttpScope:
    """Non http/websocket scopes (lifespan) pass through."""

    @pytest.mark.trio
    async def test_lifespan_scope_passes(self, gate):
        mw, app = gate()
        sent = []

        async def send(message):
            sent.append(message)

        async def receive():
            return {'type': 'lifespan.startup'}

        await mw({'type': 'lifespan'}, receive, send)
        assert app.called
