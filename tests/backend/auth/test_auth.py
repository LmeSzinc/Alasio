import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import jwt
import pytest
import trio

from alasio.backend.auth.auth import JwtManager, router
from alasio.backend.auth.fail2ban import Fail2BanManager
from alasio.backend.mpipe.token_backend import token_table
from alasio.ext.starapi.router import StarAPI

# An HS256 key is at least 32 bytes, RFC 7518 Section 3.2: pyjwt warns about a
# shorter key with InsecureKeyLengthWarning
SECRET = b'test-secret' * 4
PASSWORD = 'test-password'
# the JWT subject is never the plaintext password (red line)
SUB = 'v1:' + hashlib.sha256(PASSWORD.encode()).hexdigest()


class TestValidateToken:
    """
    Tests for JwtManager.validate_token
    """

    def setup_method(self):
        self.jwt = JwtManager()
        # cached_property is a non-data descriptor, instance attribute assignment shadows it
        self.jwt.secret = SECRET
        self.jwt.pwd = PASSWORD

    def _make_token(self, sub=SUB, iat=None, omit_iat=False, exp=3600, extra=None):
        """
        Create a signed token for tests, mimicking JwtManager.create() which always
        includes exp. Pass sub=None to omit sub, omit_iat=True to omit iat, and
        exp=None to omit exp.

        Args:
            sub (str): Subject claim, None to omit
            iat (float): Issued-at timestamp, None means now
            omit_iat (bool): Omit the iat claim entirely
            exp (float): Expiry seconds from now, None to omit
            extra (dict): Extra claims to include

        Returns:
            str: Signed JWT
        """
        now = int(time.time())
        data = {'sub': sub}
        if not omit_iat:
            data['iat'] = now if iat is None else iat
        if exp is not None:
            data['exp'] = now + exp
        if extra:
            data.update(extra)
        if sub is None:
            del data['sub']
        return jwt.encode(data, SECRET, algorithm='HS256')

    def test_valid_token_keep_current(self):
        """Valid token issued within the renew window keeps the current token."""
        result = self.jwt.validate_token(self._make_token(iat=time.time()))
        assert result == ''

    def test_valid_token_renew(self):
        """Token older than renew_hours gets a renewed token."""
        iat = int(time.time()) - 2 * 3600
        result = self.jwt.validate_token(self._make_token(iat=iat))
        assert result != ''
        data = jwt.decode(result, SECRET, algorithms=[self.jwt.algorithm])
        assert data['sub'] == SUB
        assert data['iat'] > iat

    def test_missing_exp(self):
        with pytest.raises(jwt.PyJWTError, match='Missing exp'):
            self.jwt.validate_token(self._make_token(exp=None))

    def test_missing_iat(self):
        with pytest.raises(jwt.PyJWTError, match='Missing iat'):
            self.jwt.validate_token(self._make_token(omit_iat=True))

    def test_missing_sub(self):
        """Missing sub raises 'Missing sub', not the copied 'Missing iat' message."""
        with pytest.raises(jwt.PyJWTError, match='Missing sub'):
            self.jwt.validate_token(self._make_token(sub=None))

    def test_password_mismatch(self):
        with pytest.raises(jwt.PyJWTError, match='Password incorrect'):
            self.jwt.validate_token(self._make_token(sub='wrong-sub'))

    def test_invalid_token(self):
        with pytest.raises(jwt.PyJWTError):
            self.jwt.validate_token('not-a-jwt-token')

    def test_no_password_no_token_creates(self):
        """Without a configured password and without a token, a new token is created."""
        self.jwt.pwd = ''
        result = self.jwt.validate_token('')
        assert result != ''
        data = jwt.decode(result, SECRET, algorithms=[self.jwt.algorithm])
        assert data['sub'] == ''

    def test_legacy_plaintext_sub_rejected(self):
        """A token carrying the plaintext password as sub must be rejected."""
        with pytest.raises(jwt.PyJWTError, match='Password incorrect'):
            self.jwt.validate_token(self._make_token(sub=PASSWORD))


class TestCreate:
    """
    Tests for JwtManager.create
    """

    def setup_method(self):
        self.jwt = JwtManager()
        self.jwt.secret = SECRET
        self.jwt.pwd = PASSWORD

    def test_create_payload(self):
        token = self.jwt.create()
        data = jwt.decode(token, SECRET, algorithms=['HS256'])
        # sub is the password digest, never the plaintext
        assert data['sub'] == SUB
        assert data['sub'] != PASSWORD
        assert 'iat' in data
        assert 'exp' in data
        assert data['exp'] > data['iat']

    def test_create_no_password(self):
        """Without a password the subject is empty."""
        self.jwt.pwd = ''
        token = self.jwt.create()
        data = jwt.decode(token, SECRET, algorithms=['HS256'])
        assert data['sub'] == ''


class TestSub:
    """
    Tests for the JWT subject digest (_sub)
    """

    def setup_method(self):
        self.jwt = JwtManager()
        self.jwt.pwd = PASSWORD

    def test_sub_is_versioned_sha256(self):
        assert self.jwt._sub == SUB

    def test_sub_empty_when_no_password(self):
        self.jwt.pwd = ''
        assert self.jwt._sub == ''

    def test_sub_stable_across_calls(self):
        assert self.jwt._sub == self.jwt._sub


class TestValidatePwd:
    """
    Tests for JwtManager.validate_pwd (compare_digest semantics)
    """

    def setup_method(self):
        self.jwt = JwtManager()
        self.jwt.secret = SECRET
        self.jwt.pwd = PASSWORD

    def test_correct_password_returns_token(self):
        token = self.jwt.validate_pwd(PASSWORD)
        data = jwt.decode(token, SECRET, algorithms=[self.jwt.algorithm])
        assert data['sub'] == SUB

    def test_wrong_password_raises(self):
        with pytest.raises(jwt.PyJWTError, match='Password incorrect'):
            self.jwt.validate_pwd('wrong')

    def test_empty_password_with_configured_pwd_raises(self):
        """Empty input must not pass when a password is configured."""
        with pytest.raises(jwt.PyJWTError, match='Password incorrect'):
            self.jwt.validate_pwd('')

    def test_empty_password_no_pwd_configured_creates(self):
        """Empty password matches an unconfigured password (open mode)."""
        self.jwt.pwd = ''
        token = self.jwt.validate_pwd('')
        assert token != ''


class TestLogout:
    """
    Tests for the logout endpoint (POST /api/auth/logout).

    The endpoint runs through its starapi ASGI layer, so the response
    injector that writes the Set-Cookie header is exercised exactly as a
    request of the backend exercises it.
    """

    @staticmethod
    def _route():
        """
        Returns:
            APIRoute: The logout route of the auth router
        """
        route, = [route for route in router.routes if route.path == '/auth/logout']
        return route

    @staticmethod
    def _make_scope(method='POST', path='/auth/logout'):
        return {
            'type': 'http',
            'method': method,
            'path': path,
            'query_string': b'',
            'headers': [],
            'scheme': 'http',
            'server': ('127.0.0.1', 22267),
            'client': ('127.0.0.1', 12345),
            'root_path': '',
        }

    async def _call(self, method='POST'):
        """
        Run the route through its ASGI layer and collect the response

        Args:
            method (str): Request method

        Returns:
            tuple[int, list[tuple[str, str]], bytes]: Status code, headers
                and body
        """
        return await _drive(self._route().endpoint, self._make_scope(method))

    @staticmethod
    def _cookie_attributes(header):
        """
        Parse a Set-Cookie header into its name, value and attributes

        Args:
            header (str): The Set-Cookie header value

        Returns:
            tuple[str, str, dict[str, str]]: Cookie name, cookie value,
                attributes keyed by their lowercase name
        """
        segments = [segment.strip() for segment in header.split(';')]
        name, _, value = segments[0].partition('=')
        attributes = {}
        for segment in segments[1:]:
            key, _, attribute_value = segment.partition('=')
            attributes[key.lower()] = attribute_value
        return name, value, attributes

    def test_route_is_a_post(self):
        """Logout mutates the session, so it must not be reachable by GET."""
        route = self._route()
        assert route.methods == {'POST'}

    @pytest.mark.trio
    async def test_clears_the_login_cookie(self):
        status, headers, body = await self._call()

        assert status == 204
        assert body == b''
        # exactly one cookie is written: the login cookie, nothing else
        cookies = [value for key, value in headers if key == 'set-cookie']
        assert len(cookies) == 1

        name, value, attributes = self._cookie_attributes(cookies[0])
        # the value of a deletion is the empty string
        assert name == 'alasio_token'
        assert value == '""'
        # Max-Age=0 expires the cookie at once; the path must be the one the
        # login cookie was stored with, the browser matches on name and path
        assert attributes['max-age'] == '0'
        assert attributes['path'] == '/'
        # the expiry is the epoch, which starlette writes as the current time
        expires = parsedate_to_datetime(attributes['expires'])
        assert datetime.now(timezone.utc) - expires < timedelta(minutes=1)

    @pytest.mark.trio
    async def test_mounted_under_api(self):
        """
        The backend mounts the auth router at /api: the logout endpoint must
        answer at /api/auth/logout, and only to POST.
        """
        app = StarAPI()
        app.add_router('/api', router)

        status, headers, _ = await _drive(app, self._make_scope(path='/api/auth/logout'))
        assert status == 204
        assert [key for key, _ in headers].count('set-cookie') == 1

        # a GET must not end the session: a link or an image could trigger it
        status, _, _ = await _drive(app, self._make_scope(method='GET', path='/api/auth/logout'))
        assert status == 405


class TestRenew:
    """
    Tests for GET /api/auth/renew: the desktop client is answered without a
    JWT, a remote browser gets its cookie refreshed.

    The endpoint runs through a starapi app mounted like the backend mounts
    it, so the cookie injector, the response injector and the exception
    middleware are exercised exactly as a request of the backend exercises
    them.
    """

    ELECTRON_TOKEN = 'electron-token'

    @pytest.fixture(autouse=True)
    def context(self, monkeypatch):
        """
        A fresh manager and a seeded token table per test: the endpoint must
        never read the user's deploy.yaml / gui.db.

        Yields:
            JwtManager: The manager the endpoint sees
        """
        manager = JwtManager()
        # instance attributes shadow the cached_property descriptors
        manager.pwd = PASSWORD
        manager.secret = SECRET
        monkeypatch.setattr('alasio.backend.auth.auth.JWT_MANAGER', manager)
        token_table.seed_from_supervisor((self.ELECTRON_TOKEN,))
        yield manager
        token_table._tokens.clear()

    @staticmethod
    def _app():
        """
        Returns:
            StarAPI: The auth router mounted at /api, as the backend mounts it
        """
        app = StarAPI()
        app.add_router('/api', router)
        return app

    @staticmethod
    def _scope(headers):
        """
        Args:
            headers (list[tuple[bytes, bytes]]): Raw request headers

        Returns:
            dict: The http scope of GET /api/auth/renew
        """
        return {
            'type': 'http',
            'method': 'GET',
            'path': '/api/auth/renew',
            'query_string': b'',
            'headers': headers,
            'scheme': 'http',
            'server': ('127.0.0.1', 22267),
            'client': ('127.0.0.1', 12345),
            'root_path': '',
        }

    async def _call(self, headers=None):
        """
        Args:
            headers (list[tuple[bytes, bytes]] | None): Raw request headers

        Returns:
            tuple[int, list[tuple[str, str]], bytes]: Status code, headers
                and body
        """
        return await _drive(self._app(), self._scope(headers or []))

    @staticmethod
    def _cookie(iat):
        """
        Build the request headers of a remote browser holding a token

        Args:
            iat (int): Issued-at timestamp of the token

        Returns:
            list[tuple[bytes, bytes]]: The request headers
        """
        token = jwt.encode(
            {'sub': SUB, 'iat': iat, 'exp': int(time.time()) + 3600}, SECRET, algorithm='HS256')
        return [(b'cookie', f'alasio_token={token}'.encode())]

    @staticmethod
    def _set_cookies(headers):
        """
        Args:
            headers (list[tuple[str, str]]): Response headers

        Returns:
            list[str]: The Set-Cookie values
        """
        return [value for key, value in headers if key == 'set-cookie']

    @pytest.mark.trio
    async def test_electron_is_answered_without_a_cookie(self):
        """
        The desktop client's credential is the header token: the endpoint
        answers 200 and issues no JWT at all.
        """
        status, headers, body = await self._call(
            [(b'x-alasio-token', self.ELECTRON_TOKEN.encode())])

        assert status == 200
        assert body == b'null'
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_electron_ignores_a_stale_cookie(self):
        """
        A leftover JWT cookie of an older version is neither validated nor
        refreshed for the electron client: the header token decides, and its
        presence must not turn into a 401 either.
        """
        status, headers, _ = await self._call([
            (b'x-alasio-token', self.ELECTRON_TOKEN.encode()),
            (b'cookie', b'alasio_token=not-a-jwt'),
        ])

        assert status == 200
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_remote_without_cookie_is_refused(self):
        """A remote browser holds no header token and no cookie."""
        status, _, body = await self._call()

        assert status == 401
        assert json.loads(body) == {'err': 'AUTH_TOKEN_INVALID'}

    @pytest.mark.trio
    async def test_remote_fresh_cookie_keeps_the_current_token(self):
        """A token issued within the renew window is not re-issued."""
        status, headers, _ = await self._call(self._cookie(int(time.time())))

        assert status == 200
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_remote_old_cookie_is_refreshed(self):
        """A token older than the renew window gets a fresh cookie."""
        old_iat = int(time.time()) - 2 * 3600
        status, headers, _ = await self._call(self._cookie(old_iat))

        assert status == 200
        cookies = self._set_cookies(headers)
        assert len(cookies) == 1
        name, _, value = cookies[0].partition('=')
        assert name == 'alasio_token'
        data = jwt.decode(value.partition(';')[0], SECRET, algorithms=['HS256'])
        assert data['sub'] == SUB
        assert data['iat'] > old_iat

    @pytest.mark.trio
    async def test_no_password_without_electron_is_refused(self, context, monkeypatch):
        """
        Without a configured password the endpoint must not mint a token for
        a caller that is not the local Electron client.
        """
        monkeypatch.setitem(context.__dict__, 'pwd', '')

        status, _, body = await self._call()

        assert status == 401
        assert json.loads(body) == {'err': 'AUTH_TOKEN_INVALID'}


class TestLogin:
    """
    Tests for POST /api/auth/login: the desktop client passes with any
    password through its header token, while a remote browser still needs
    the configured password.
    """

    ELECTRON_TOKEN = 'electron-token'

    @pytest.fixture(autouse=True)
    def context(self, monkeypatch):
        """
        A fresh manager, token table and fail2ban state per test: the
        endpoint must never read the user's deploy.yaml / gui.db.

        Yields:
            JwtManager: The manager the endpoint sees
        """
        manager = JwtManager()
        # instance attributes shadow the cached_property descriptors
        manager.pwd = PASSWORD
        manager.secret = SECRET
        monkeypatch.setattr('alasio.backend.auth.auth.JWT_MANAGER', manager)
        token_table.seed_from_supervisor((self.ELECTRON_TOKEN,))
        Fail2BanManager.singleton_clear()
        yield manager
        token_table._tokens.clear()
        Fail2BanManager.singleton_clear()

    @staticmethod
    def _app():
        """
        Returns:
            StarAPI: The auth router mounted at /api, as the backend mounts it
        """
        app = StarAPI()
        app.add_router('/api', router)
        return app

    async def _call(self, password, headers=()):
        """
        Args:
            password (str): Password submitted on the login form
            headers (tuple[tuple[bytes, bytes], ...]): Extra request headers

        Returns:
            tuple[int, list[tuple[str, str]], bytes]: Status code, headers
                and body
        """
        body = json.dumps({'pwd': password}).encode()
        scope = {
            'type': 'http',
            'method': 'POST',
            'path': '/api/auth/login',
            'query_string': b'',
            'headers': list(headers) + [
                (b'content-type', b'application/json'),
                (b'content-length', str(len(body)).encode()),
            ],
            'scheme': 'http',
            'server': ('127.0.0.1', 22267),
            'client': ('127.0.0.1', 12345),
            'root_path': '',
        }
        return await _drive(self._app(), scope, body)

    @staticmethod
    def _set_cookies(headers):
        """
        Args:
            headers (list[tuple[str, str]]): Response headers

        Returns:
            list[str]: The Set-Cookie values
        """
        return [value for key, value in headers if key == 'set-cookie']

    @pytest.mark.trio
    @pytest.mark.parametrize('password', ['', 'anything', PASSWORD])
    async def test_electron_succeeds_with_any_password(self, password):
        """
        The desktop client's credential is the header token: returning to
        the login page and submitting any input (empty included) succeeds
        without issuing a JWT cookie.
        """
        status, headers, body = await self._call(
            password, [(b'x-alasio-token', self.ELECTRON_TOKEN.encode())])

        assert status == 200
        assert body == b'null'
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_electron_bypasses_the_fail2ban_ban(self):
        """A banned remote ip must not lock out the electron client."""
        manager = Fail2BanManager('/login')
        manager.banned_ips['127.0.0.1'] = time.time() + 600

        status, headers, _ = await self._call(
            '', [(b'x-alasio-token', self.ELECTRON_TOKEN.encode())])

        assert status == 200
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_remote_empty_password_is_refused(self):
        """Without the electron token an empty password is still a failure."""
        status, headers, body = await self._call('')

        assert status == 401
        assert json.loads(body) == {
            'err': 'FAIL2BAN_LOGIN_FAILED',
            'data': {'remain': 4},
        }
        assert self._set_cookies(headers) == []

    @pytest.mark.trio
    async def test_remote_correct_password_still_logs_in(self):
        """The password flow of a remote browser is unchanged."""
        status, headers, _ = await self._call(PASSWORD)

        assert status == 200
        assert len(self._set_cookies(headers)) == 1


async def _drive(asgi, scope, body=None):
    """
    Run an ASGI app against a scope and collect its response

    Args:
        asgi (ASGIApp): The app to call
        scope (Scope): Request scope
        body (bytes | None): Request body, None when the request has none

    Returns:
        tuple[int, list[tuple[str, str]], bytes]: Status code, headers and
            body
    """
    messages = []

    async def receive():
        if scope['type'] == 'http':
            if body is not None:
                return {'type': 'http.request', 'body': body, 'more_body': False}
            # a real server blocks here until the client disconnects
            await trio.sleep_forever()
        return {'type': 'http.disconnect'}

    async def send(message):
        messages.append(message)

    await asgi(scope, receive, send)
    start = next(message for message in messages if message['type'] == 'http.response.start')
    headers = [(key.decode('latin-1'), value.decode('latin-1')) for key, value in start['headers']]
    body = b''.join(message['body'] for message in messages if message['type'] == 'http.response.body')
    return start['status'], headers, body
