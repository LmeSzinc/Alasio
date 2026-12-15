import hashlib
import hmac
import time

import jwt
import msgspec
import trio
from starlette import status
from starlette.requests import Request
from starlette.responses import Response
from typing_extensions import Annotated

from alasio.backend.auth.fail2ban import Fail2Ban
from alasio.backend.mpipe.token_backend import token_table
from alasio.config.table.key import AlasioKeyTable
from alasio.deploy.config.model import DeployConfig
from alasio.ext.cache import cached_property
from alasio.ext.starapi.param import Cookie, Depends, HTTPExceptionJson, SetCookie
from alasio.ext.starapi.router import APIRouter


class JwtManager:
    def __init__(self):
        self.algorithm = 'HS256'
        # expire after 168 hours (7 days)
        self.expire_hours = 168
        # renew tokens that has issued at 1 hour ago
        self.renew_hours = 1

    @cached_property
    def pwd(self) -> str:
        """
        The web ui password from deploy.yaml (Backend.Password), as
        configured, so it may be weak (see auth.password for the rule).

        Cached: changing the password requires a backend restart to take
        effect. Empty string means no password is configured; an empty
        or weak password is treated as unset by the
        DeploymentGateMiddleware: every web access is refused except
        requests carrying a valid electron token.
        """
        return DeployConfig().config.data.Backend.Password or ''

    @cached_property
    def secret(self):
        """
        Returns:
            bytes:
        """
        return AlasioKeyTable('gui').jwt_secret

    @cached_property
    def _sub(self):
        """
        JWT subject: never the plaintext password (the payload is base64
        readable, e.g. in DevTools). '' when no password is configured,
        otherwise a versioned sha256 digest of the password.

        Cached: derived from the cached `pwd`, so it follows the same
        restart-to-apply semantics.

        Returns:
            str:
        """
        pwd = self.pwd
        if not pwd:
            return ''
        return 'v1:' + hashlib.sha256(pwd.encode()).hexdigest()

    def create(self):
        """
        Returns:
            str:
        """
        # cache secret first
        secret = self.secret
        # create
        now = int(time.time())
        exp = now + 3600 * self.expire_hours
        data = {'sub': self._sub, 'iat': now, 'exp': exp}
        token = jwt.encode(data, secret, algorithm=self.algorithm)
        return token

    def validate_pwd(self, pwd):
        """
        Args:
            pwd (str):

        Returns:
            str: New token

        Raises:
            jwt.PyJWTError: If password incorrect
        """
        # constant-time comparison to avoid a timing side channel
        if not hmac.compare_digest(pwd, self.pwd):
            raise jwt.PyJWTError('Password incorrect')
        return self.create()

    def validate_token(self, token):
        """
        Args:
            token (str):

        Returns:
            str: The renewed token, or '' to keep using current token
                if no password and no token, create new token

        Raises:
            jwt.PyJWTError: If token invalid
        """
        if not token and not self.pwd:
            return self.create()

        # cache secret first
        secret = self.secret
        # may raise jwt.PyJWTError
        data = jwt.decode(token, secret, algorithms=self.algorithm)
        try:
            data['exp']
        except KeyError:
            raise jwt.PyJWTError('Missing exp') from None
        try:
            iat = data['iat']
        except KeyError:
            raise jwt.PyJWTError('Missing iat') from None
        try:
            sub = data['sub']
        except KeyError:
            raise jwt.PyJWTError('Missing sub') from None

        # check password
        if sub != self._sub:
            raise jwt.PyJWTError('Password incorrect')

        # renew token
        now = time.time()
        if now - iat > 3600 * self.renew_hours:
            return self.create()
        else:
            return ''


JWT_MANAGER = JwtManager()

router = APIRouter('/auth')


class LoginRequest(msgspec.Struct):
    pwd: str = ''


def _secure_cookie(request: Request) -> bool:
    """
    Cookie secure flag formula: secure = (https or loopback).

    secure is a browser behavior constraint only (the browser refuses to
    store a Secure cookie sent over a plaintext non-loopback origin); it
    is not a security mechanism, the electron layer is the real defense.
    Remote plaintext http logins need secure=False to be usable.

    Args:
        request (Request):

    Returns:
        bool: True when the request came over https or from a loopback host
    """
    if request.url.scheme == 'https':
        return True
    host = request.url.hostname or ''
    return host in ('127.0.0.1', '::1', 'localhost')


@router.post('/login')
async def auth_login(
        req: Request,
        request: LoginRequest,
        cookie: SetCookie,
        fail2ban: Annotated[Fail2Ban, Depends(Fail2Ban('/login'))],
):
    # Electron exemption: the desktop client has its own authentication channel
    # through the injected header token, so returning to the login page and
    # submitting any password (including an empty one) logs it back in. No JWT
    # is issued: the iframe cannot store the SameSite=strict cookie and the
    # header token is already its credential.
    if token_table.verify_header(req):
        return None
    fail2ban.check_ban()
    try:
        new = JWT_MANAGER.validate_pwd(request.pwd)
    except jwt.PyJWTError:
        # failure delay injection: slow single-point brute force down to
        # ~2 attempts/s, the async sleep does not block other requests
        await trio.sleep(0.5)
        raise fail2ban.record_failure()

    # success
    fail2ban.record_success()
    cookie.set_cookie(
        key='alasio_token', value=new, max_age=JWT_MANAGER.expire_hours * 3600,
        httponly=True, samesite="strict", secure=_secure_cookie(req),
    )


@router.post('/logout')
async def auth_logout(cookie: SetCookie):
    """
    End the session of the calling client: the login cookie is cleared, so
    every later request of that browser is refused by the login layer and
    the page falls back to the login page.

    The JWT itself is stateless and is NOT revoked: a copy of the cookie
    taken before the logout stays valid until it expires. Deleting the
    cookie is the whole of this endpoint, which keeps the session model of
    the backend free of server-side state.

    Args:
        cookie (SetCookie):

    Returns:
        Response: 204, the cookie is cleared by the response injector
    """
    # the exact path of the cookie set by auth_login (starlette defaults to
    # '/'), a deletion must carry the same path to match the stored cookie
    cookie.delete_cookie('alasio_token')
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get('/renew')
async def auth_renew(
        request: Request,
        token: Annotated[str, Cookie('alasio_token', '')],
        cookie: SetCookie,
):
    """
    Confirm the login session of the calling client, refreshing the cookie
    of a remote browser.

    Electron exemption: only the local Electron network layer can supply a
    token present in the backend token table (X-Alasio-Token is injected by
    webRequest and never enters the page JS). A matching token means the
    request necessarily comes from this machine, so the password check is
    skipped entirely (login exists to defend remote access, not to gate the
    local client).

    That client is answered without a cookie, and no JWT is issued for it:
    the desktop page is embedded in an iframe of app://bundle, a third-party
    context where the browser never stores the SameSite=strict login
    cookie, so it neither sends nor needs one. Its credential is the header
    token, which the gate and the ws handshake accept in place of the login
    layer. Issuing a JWT there would mint a credential that bypasses the
    password, lives for expire_hours and cannot be revoked, for a client
    that does not even carry it. A stale JWT cookie sent along is ignored.

    Args:
        request (Request):
        token (str): The alasio_token cookie, '' when absent
        cookie (SetCookie):

    Returns:
        Response | None: 200 without a cookie for the electron exemption, or
            the refreshed cookie for a remote browser

    Raises:
        HTTPExceptionJson: 401 without a configured password, or when the
            cookie of a remote browser is missing / invalid
    """
    # Electron exemption: the header token is the credential of that client,
    # no JWT is issued (see the docstring)
    if token_table.verify_header(request):
        return None

    # Without a configured password a JWT is only ever issued through the
    # electron exemption above (v4.16: no password -> only the local
    # Electron network layer may authenticate). The no-password auto-issue
    # inside validate_token serves the login layer (ws handshake / gate
    # middleware) and must not mint tokens on this endpoint.
    if not JWT_MANAGER.pwd:
        raise HTTPExceptionJson(
            status.HTTP_401_UNAUTHORIZED,
            err='AUTH_TOKEN_INVALID',
            headers={'WWW-Authenticate': 'Bearer'},
        ) from None
    try:
        new = JWT_MANAGER.validate_token(token)
    except jwt.PyJWTError:
        raise HTTPExceptionJson(
            status.HTTP_401_UNAUTHORIZED,
            err='AUTH_TOKEN_INVALID',
            headers={'WWW-Authenticate': 'Bearer'},
        ) from None

    # success
    if new:
        cookie.set_cookie(
            key='alasio_token', value=new, max_age=JWT_MANAGER.expire_hours * 3600,
            httponly=True, samesite="strict", secure=_secure_cookie(request),
        )
