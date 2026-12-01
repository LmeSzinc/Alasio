"""
Tests for the starapi parameter injectors (alasio/ext/starapi/param.py).

A response injector is created once when the route is built, so it is shared
by every request that route serves. What it accumulates while serving a
request must stay in that request: a cookie queued by one response can never
be replayed into the next one (that would hand one client the cookie of
another, and an endpoint raising after queuing a cookie would leak it).
"""
import pytest
import trio

from alasio.ext.starapi.param import SetCookie
from alasio.ext.starapi.router import APIRouter, StarAPI


def make_scope(path, query_string=b''):
    """
    Build a minimal ASGI scope

    Args:
        path (str): Request path
        query_string (bytes):

    Returns:
        dict: The scope
    """
    return {
        'type': 'http',
        'method': 'POST',
        'path': path,
        'query_string': query_string,
        'headers': [],
        'scheme': 'http',
        'server': ('127.0.0.1', 22267),
        'client': ('127.0.0.1', 12345),
        'root_path': '',
    }


async def drive(asgi, scope):
    """
    Run an ASGI app against a scope and collect its response

    Args:
        asgi (ASGIApp): The app to call
        scope (dict): Request scope

    Returns:
        tuple[int, list[tuple[str, str]], bytes]: Status code, headers and
            body
    """
    messages = []

    async def receive():
        # a real server blocks here until the client disconnects
        await trio.sleep_forever()

    async def send(message):
        messages.append(message)

    await asgi(scope, receive, send)
    start = next(message for message in messages if message['type'] == 'http.response.start')
    headers = [(key.decode('latin-1'), value.decode('latin-1')) for key, value in start['headers']]
    body = b''.join(message['body'] for message in messages if message['type'] == 'http.response.body')
    return start['status'], headers, body


def cookies_of(headers):
    """
    Args:
        headers (list[tuple[str, str]]):

    Returns:
        list[str]: The values of the set-cookie headers
    """
    return [value for key, value in headers if key == 'set-cookie']


def build_app():
    """
    Build an app with one route that writes the requested cookie value

    Returns:
        StarAPI: The app, mounted at /api
    """
    router = APIRouter('/test')

    @router.post('/cookie')
    async def set_value(value: str, cookie: SetCookie):
        cookie.set_cookie('token', value=value)

    app = StarAPI()
    app.add_router('/api', router)
    return app


class TestSetCookiePerRequest:
    """The cookie injector is per request, never shared between requests."""

    @pytest.mark.trio
    async def test_one_cookie_per_response(self):
        app = build_app()

        status, headers, _ = await drive(app, make_scope('/api/test/cookie', b'value=one'))
        assert status == 200
        cookies = cookies_of(headers)
        assert len(cookies) == 1
        assert cookies[0].startswith('token=one;')

        # the second response must carry its own cookie only: a replay of the
        # first would leave two set-cookie headers, the first one stale
        status, headers, _ = await drive(app, make_scope('/api/test/cookie', b'value=two'))
        assert status == 200
        cookies = cookies_of(headers)
        assert len(cookies) == 1
        assert cookies[0].startswith('token=two;')

    @pytest.mark.trio
    async def test_cookie_of_a_failed_request_is_not_kept(self):
        router = APIRouter('/test')

        @router.post('/fail')
        async def fail(cookie: SetCookie):
            cookie.set_cookie('token', value='leaked')
            raise RuntimeError('endpoint failed')

        @router.post('/cookie')
        async def ok(cookie: SetCookie):
            cookie.set_cookie('token', value='own')

        app = StarAPI()
        app.add_router('/api', router)
        # the endpoint error is handed to the server error middleware, which
        # re-raises it out of the test client
        with pytest.raises(RuntimeError, match='endpoint failed'):
            await drive(app, make_scope('/api/test/fail'))

        status, headers, _ = await drive(app, make_scope('/api/test/cookie'))
        assert status == 200
        cookies = cookies_of(headers)
        assert len(cookies) == 1
        assert cookies[0].startswith('token=own;')
