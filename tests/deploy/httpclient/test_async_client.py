"""
Tests for AsyncHttpClient: the request core (the timeout and the
transport error retry) and the verb wrappers.

The requests are served by an httpx2.MockTransport handler, the tests
never touch the network. Every test is async (pytest-trio) and runs the
retry on the virtual clock (autojump_clock), so the backoff is asserted
exactly instead of slept.
"""
import gc
import weakref

import httpx2
import pytest
import trio

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.logger import logger


def make_aclient(handler):
    """A httpx2.AsyncClient with a MockTransport handler."""
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


class TestAsyncRequest:
    """The request core: the verb, the headers and the timeout."""

    @pytest.mark.trio
    async def test_get_sends_get(self):
        """get() sends the GET method with the headers of the call."""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        response = await client.get('http://test/a', headers={'Range': 'bytes=0-1'})
        assert response.content == b'ok'
        assert requests[0].method == 'GET'
        assert str(requests[0].url) == 'http://test/a'
        assert requests[0].headers['Range'] == 'bytes=0-1'

    @pytest.mark.trio
    async def test_request_sends_the_method(self):
        """request() sends the method of the call: the core of the
        future verbs (post, ...)."""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        response = await client.request('HEAD', 'http://test/a')
        assert response.status_code == 200
        assert [request.method for request in requests] == ['HEAD']

    @pytest.mark.trio
    async def test_timeout_of_the_call(self, autojump_clock):
        """The timeout of the call replaces the default timeout of the
        client and is applied to every attempt, the retried ones
        included."""
        timeouts = []

        def handler(request):
            timeouts.append(request.extensions['timeout'])
            if len(timeouts) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        with logger.mock_capture_writer() as capture:
            response = await client.get('http://test/a', timeout=2.5)
        assert response.content == b'ok'
        assert timeouts == [{'connect': 2.5, 'read': 2.5, 'write': 2.5, 'pool': 2.5}] * 2
        # the retried attempt is logged like any other
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_default_timeout_of_the_client(self):
        """Without a timeout of the call, the default timeout of
        AsyncHttpClient applies: the connect/pool budget stays short,
        the read/write budget is longer. The default timeout of the
        injected raw client does not apply."""
        timeouts = []

        def handler(request):
            timeouts.append(request.extensions['timeout'])
            return httpx2.Response(200, content=b'ok')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler), timeout=0.25)
        client = AsyncHttpClient(raw)
        assert (await client.get('http://test/a')).content == b'ok'
        default = AsyncHttpClient.DEFAULT_TIMEOUT
        assert timeouts == [{
            'connect': AsyncHttpClient.PROBE_TIMEOUT,
            'read': default.read,
            'write': default.write,
            'pool': AsyncHttpClient.PROBE_TIMEOUT,
        }]
        assert default.read == default.write
        assert default.read > AsyncHttpClient.PROBE_TIMEOUT

    @pytest.mark.trio
    async def test_kwargs_are_passed_to_httpx(self):
        """The keywords the wrapper does not own go to httpx unchanged:
        follow_redirects and params, no argument per option here."""
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.path == '/httpx/':
                return httpx2.Response(302, headers={'Location': '/httpx/index/'})
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        # follow_redirects
        assert (await client.get('http://mirror/httpx/', follow_redirects=True)).content == b'ok'
        assert [str(request.url) for request in requests] == [
            'http://mirror/httpx/', 'http://mirror/httpx/index/']
        # params, a keyword the wrapper never names
        requests.clear()
        assert (await client.get(
            'http://mirror/httpx/', follow_redirects=True, params={'a': '1'})).content == b'ok'
        assert [str(request.url) for request in requests] == [
            'http://mirror/httpx/?a=1', 'http://mirror/httpx/index/']
        # an argument httpx does not know is its own TypeError: no allow-list
        # here would swallow a typo. Python names the method it checked in the
        # message ("request()" before 3.10, "AsyncClient.request()" from 3.10
        # on), so the line is built from the error the call raised
        with logger.mock_capture_writer() as capture:
            with pytest.raises(TypeError, match='unknown_option') as typo:
                await client.get('http://mirror/b', unknown_option=1)
            # without follow_redirects the redirect is not followed and the
            # 3xx is raised by the wrapper like any other status error
            requests.clear()
            with pytest.raises(httpx2.HTTPStatusError, match='302'):
                await client.get('http://mirror/httpx/')
        assert capture.concat() == f"""\
WARNING | Request to "http://mirror/b" failed (attempt 1/3): TypeError: {typo.value}
WARNING | Request to "http://mirror/httpx/" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url 'http://mirror/httpx/'
Redirect location: '/httpx/index/'
"""
        assert [str(request.url) for request in requests] == ['http://mirror/httpx/']

    @pytest.mark.trio
    async def test_stream_follows_redirects(self):
        """The streamed transfer follows the redirects of the call too: a
        files host may send the wheel to another host."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if request.url.path == '/wheel.whl':
                return httpx2.Response(302, headers={'Location': '/cdn/wheel.whl'})
            return httpx2.Response(200, content=b'wheel')

        client = AsyncHttpClient(make_aclient(handler))
        chunks = []

        async def consume(response):
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)

        await client.stream('http://mirror/wheel.whl', consume, follow_redirects=True)
        assert b''.join(chunks) == b'wheel'
        assert requests == ['http://mirror/wheel.whl', 'http://mirror/cdn/wheel.whl']

    @pytest.mark.trio
    async def test_stream_sends_the_method_and_the_body(self):
        """A streamed transfer is not always a GET: the method of the call
        reaches the server, with the body of the call."""
        requests = []

        def handler(request):
            requests.append((request.method, request.content))
            return httpx2.Response(200, content=b'answer')

        client = AsyncHttpClient(make_aclient(handler))
        chunks = []

        async def consume(response):
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)

        await client.stream('http://git/upload-pack', consume, method='POST', content=b'want 1')
        assert b''.join(chunks) == b'answer'
        assert requests == [('POST', b'want 1')]

    @pytest.mark.trio
    async def test_stream_is_a_get_by_default(self):
        """A call that names no method streams a GET."""
        requests = []

        def handler(request):
            requests.append(request.method)
            return httpx2.Response(200, content=b'answer')

        client = AsyncHttpClient(make_aclient(handler))

        async def consume(response):
            await response.aread()

        await client.stream('http://git/upload-pack', consume)
        assert requests == ['GET']


class TestAsyncRetry:
    """A transport error is retried up to the attempts of the request,
    every failed attempt is logged; an http status error is never
    retried."""

    @pytest.mark.trio
    async def test_transport_error_is_retried(self, autojump_clock):
        """The first attempt raises a transport error, the retry waits
        RETRY_BACKOFF and works; the absorbed failure is still logged."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if len(requests) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            response = await client.get('http://test/a')
        assert response.content == b'ok'
        assert requests == ['http://test/a', 'http://test/a']
        assert trio.current_time() - start == AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_attempts_are_three(self, autojump_clock):
        """Two transport errors are retried: the third attempt is the
        last chance and succeeds after two waits."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if len(requests) <= 2:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(200, content=b'ok')

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            response = await client.get('http://test/a')
        assert response.content == b'ok'
        assert requests == ['http://test/a'] * 3
        assert trio.current_time() - start == 2 * AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 2/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_retry_is_limited(self, autojump_clock):
        """A persistent transport error is raised after the attempts,
        every wait happened before."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            raise httpx2.ReadTimeout('read timed out')

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.get('http://test/a')
        assert requests == ['http://test/a'] * 3
        assert trio.current_time() - start == 2 * AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 2/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 3/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_attempts_one_is_single_shot(self, autojump_clock):
        """attempts=1 makes the request single-shot without a wait: the
        probe candidates of a race pass it."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            raise httpx2.ReadTimeout('read timed out')

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.get('http://test/a', attempts=1)
        assert requests == ['http://test/a']
        assert trio.current_time() - start == 0
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/1): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_status_error_is_not_retried(self, autojump_clock):
        """An http status error is the answer of the server: it is
        raised as-is, without a retry."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            return httpx2.Response(500)

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.HTTPStatusError):
                await client.get('http://test/a')
        assert requests == ['http://test/a']
        # the status error is not retried: the request was sent once
        assert trio.current_time() - start == 0
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): HTTPStatusError: Server error '500 Internal Server Error' for url 'http://test/a'
"""

    @pytest.mark.trio
    async def test_every_exhausted_failure_is_logged(self, autojump_clock):
        """Exhausted retries read as the sequence of attempts, one
        warning per failed attempt."""

        def handler(request):
            raise httpx2.ReadTimeout('read timed out')

        client = AsyncHttpClient(make_aclient(handler))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.get('http://test/a')
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 2/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 3/3): ReadTimeout: read timed out
"""


class TestAsyncRetryLoop:
    """retry() is the public retry loop of AsyncHttpClient: it runs one
    attempt, retries an error of retry_errors() up to the attempts, waits
    RETRY_BACKOFF with trio.sleep and logs every failed attempt. The
    request() and stream() calls run their attempt under it."""

    @pytest.mark.trio
    async def test_the_value_of_the_winning_attempt_is_returned(self, autojump_clock):
        """A successful attempt returns its value, with no wait and no log."""
        calls = []

        async def attempt():
            calls.append('attempt')
            return 'ok'

        client = AsyncHttpClient()
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            result = await client.retry('http://test/a', attempt)
        assert result == 'ok'
        assert calls == ['attempt']
        assert trio.current_time() - start == 0
        assert capture.concat() == ''

    @pytest.mark.trio
    async def test_a_retryable_failure_runs_the_next_attempt(self, autojump_clock):
        """A transport error is retried after RETRY_BACKOFF and the value
        of the next attempt is returned; the failure is logged."""
        calls = []

        async def attempt():
            calls.append('attempt')
            if len(calls) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return 'ok'

        client = AsyncHttpClient()
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            result = await client.retry('http://test/a', attempt)
        assert result == 'ok'
        assert calls == ['attempt', 'attempt']
        assert trio.current_time() - start == AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_the_default_attempts_is_request_attempts(self, autojump_clock):
        """Without attempts, retry() runs REQUEST_ATTEMPTS attempts and
        logs the sequence of attempts."""
        calls = []

        async def attempt():
            calls.append('attempt')
            raise httpx2.ReadTimeout('read timed out')

        client = AsyncHttpClient()
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.retry('http://test/a', attempt)
        assert calls == ['attempt'] * AsyncHttpClient.REQUEST_ATTEMPTS
        assert trio.current_time() - start == (
            AsyncHttpClient.RETRY_BACKOFF * (AsyncHttpClient.REQUEST_ATTEMPTS - 1))
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 2/3): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 3/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_custom_attempts_is_used(self, autojump_clock):
        """The attempts argument bounds the loop and the log total."""
        calls = []

        async def attempt():
            calls.append('attempt')
            raise httpx2.ReadTimeout('read timed out')

        client = AsyncHttpClient()
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.retry('http://test/a', attempt, attempts=2)
        assert calls == ['attempt', 'attempt']
        assert trio.current_time() - start == AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/2): ReadTimeout: read timed out
WARNING | Request to "http://test/a" failed (attempt 2/2): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_a_non_retryable_failure_is_raised_at_once(self, autojump_clock):
        """An error outside retry_errors() is raised after one attempt,
        without a wait; the failure is logged."""
        calls = []

        async def attempt():
            calls.append('attempt')
            raise ValueError('boom')

        client = AsyncHttpClient()
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError, match='boom'):
                await client.retry('http://test/a', attempt)
        assert calls == ['attempt']
        assert trio.current_time() - start == 0
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ValueError: boom
"""


class TestAsyncStream:
    """The streamed transfer: the async consumer is awaited once per
    attempt, a transport error of the transfer (opening the response or
    reading it) is retried as a whole with a fresh request."""

    @pytest.mark.trio
    async def test_consume(self, autojump_clock):
        """The consumer reads the streamed response; a transport error
        while opening it is retried."""
        attempts = []

        def handler(request):
            attempts.append(str(request.url))
            if len(attempts) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(200, content=b'payload')

        chunks = []

        async def consume(response):
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            await client.stream('http://test/a', consume)
        assert chunks == [b'payload']
        assert attempts == ['http://test/a', 'http://test/a']
        assert trio.current_time() - start == AsyncHttpClient.RETRY_BACKOFF
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadTimeout: read timed out
"""

    @pytest.mark.trio
    async def test_mid_stream_error_restarts_the_transfer(self, autojump_clock):
        """A transport error while the consumer reads the response
        discards the attempt: the transfer starts over with a fresh
        request."""
        class BrokenStream(httpx2.AsyncByteStream):
            """A stream that yields one chunk, then fails like a
            connection that dropped mid-transfer."""

            async def __aiter__(self):
                yield b'partial '
                raise httpx2.ReadError('connection lost')

        attempts = []

        def handler(request):
            attempts.append(str(request.url))
            if len(attempts) == 1:
                return httpx2.Response(200, stream=BrokenStream())
            return httpx2.Response(200, content=b'payload')

        chunks = []

        async def consume(response):
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)

        client = AsyncHttpClient(make_aclient(handler))
        with logger.mock_capture_writer() as capture:
            await client.stream('http://test/a', consume)
        # the chunk of the failed attempt was handed over, then the
        # whole transfer was started over
        assert chunks == [b'partial ', b'payload']
        assert attempts == ['http://test/a', 'http://test/a']
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ReadError: connection lost
"""

    @pytest.mark.trio
    async def test_consumer_failure_is_not_retried(self):
        """A failure of the consumer (a hash check, ...) is raised as-is
        and is never retried: it is not a transport error."""
        attempts = []

        def handler(request):
            attempts.append(str(request.url))
            return httpx2.Response(200, content=b'payload')

        async def consume(response):
            raise ValueError('digest mismatch')

        client = AsyncHttpClient(make_aclient(handler))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError, match='digest mismatch'):
                await client.stream('http://test/a', consume)
        assert attempts == ['http://test/a']
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/3): ValueError: digest mismatch
"""

    @pytest.mark.trio
    async def test_attempts_one_is_single_shot(self, autojump_clock):
        """attempts=1 makes the transfer single-shot without a wait, the
        consumer is not called when the response does not open."""
        attempts = []

        def handler(request):
            attempts.append(str(request.url))
            raise httpx2.ReadTimeout('read timed out')

        async def consume(response):
            raise AssertionError('the consumer must not be called')

        client = AsyncHttpClient(make_aclient(handler))
        start = trio.current_time()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.ReadTimeout):
                await client.stream('http://test/a', consume, attempts=1)
        assert attempts == ['http://test/a']
        assert trio.current_time() - start == 0
        assert capture.concat() == """\
WARNING | Request to "http://test/a" failed (attempt 1/1): ReadTimeout: read timed out
"""


class TestAsyncLifecycle:
    """The client of the instance: created on the first request and
    reused by every later one, an injected or taken client belongs to
    its owner."""

    @pytest.mark.trio
    async def test_created_client_is_reused_and_closed(self, monkeypatch):
        """Without an injected client, the first request creates the
        client of the instance and every later request reuses it;
        aclose() closes it, closing again is a no-op."""
        requests = []
        created = []

        def handler(request):
            requests.append(str(request.url))
            return httpx2.Response(200, content=b'ok')

        class TrackingClient(httpx2.AsyncClient):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx2.MockTransport(handler))
                created.append(self)

        monkeypatch.setattr(httpx2, 'AsyncClient', TrackingClient)
        client = AsyncHttpClient()
        # nothing was created yet, aclose is a no-op
        await client.aclose()
        assert created == []
        assert (await client.get('http://test/a')).content == b'ok'
        assert (await client.get('http://test/a')).content == b'ok'
        assert len(created) == 1 and requests == ['http://test/a', 'http://test/a']
        assert not created[0].is_closed
        await client.aclose()
        assert created[0].is_closed
        await client.aclose()
        assert created[0].is_closed

    @pytest.mark.trio
    async def test_create_client_ignores_the_environment(self, monkeypatch):
        """create_client() is the factory of the domain: a caller that
        needs a client of its own (e.g. one to inject into the wrappers
        or into a call that takes one) never handles the proxy of the
        user environment itself."""
        created = []

        class TrackingClient(httpx2.AsyncClient):
            def __init__(self, **kwargs):
                created.append(kwargs)
                super().__init__(**kwargs)

        monkeypatch.setattr(httpx2, 'AsyncClient', TrackingClient)
        client = AsyncHttpClient.create_client()
        assert created == [{'trust_env': False}]
        await client.aclose()

    @pytest.mark.trio
    async def test_created_client_ignores_the_environment(self, monkeypatch):
        """The created client is created with trust_env=False: neither
        the proxy variables nor the system proxy of the user
        environment route a request of the domain."""
        created = []

        def handler(request):
            return httpx2.Response(200, content=b'ok')

        class TrackingClient(httpx2.AsyncClient):
            def __init__(self, **kwargs):
                created.append(kwargs)
                super().__init__(transport=httpx2.MockTransport(handler), **kwargs)

        monkeypatch.setattr(httpx2, 'AsyncClient', TrackingClient)
        client = AsyncHttpClient()
        assert (await client.get('http://test/a')).content == b'ok'
        assert created == [{'trust_env': False}]

    @pytest.mark.trio
    async def test_injected_client_is_used_and_never_closed(self):
        """An injected client serves the requests and is left alone by
        aclose(): its lifetime belongs to the caller."""
        requests = []

        def handler(request):
            requests.append(str(request.url))
            return httpx2.Response(200, content=b'ok')

        raw = make_aclient(handler)
        client = AsyncHttpClient(raw)
        assert (await client.get('http://test/a')).content == b'ok'
        await client.aclose()
        assert not raw.is_closed
        # the injected client is still usable
        assert (await client.get('http://test/a')).content == b'ok'
        assert requests == ['http://test/a', 'http://test/a']

    @pytest.mark.trio
    async def test_client_of_another_wrapper_is_taken(self, monkeypatch):
        """An AsyncHttpClient input takes the client of the other
        wrapper: the two share it and no second client is created, the
        taker never closes it."""
        requests = []
        created = []

        def handler(request):
            requests.append(str(request.url))
            return httpx2.Response(200, content=b'ok')

        class TrackingClient(httpx2.AsyncClient):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx2.MockTransport(handler))
                created.append(self)

        monkeypatch.setattr(httpx2, 'AsyncClient', TrackingClient)
        source = AsyncHttpClient()
        assert (await source.get('http://test/a')).content == b'ok'
        # the source created its client on its first request, the taker
        # takes that client
        shared = AsyncHttpClient(source)
        assert shared.client is created[0]
        assert (await shared.get('http://test/b')).content == b'ok'
        assert len(created) == 1
        # the client belongs to the source, the taker never closes it
        await shared.aclose()
        assert not created[0].is_closed
        assert (await source.get('http://test/c')).content == b'ok'
        assert requests == ['http://test/a', 'http://test/b', 'http://test/c']
        # the source owns the client and closes it
        await source.aclose()
        assert created[0].is_closed

    @pytest.mark.trio
    async def test_input_wrapper_is_released(self):
        """Only the client of the input wrapper is kept, not the wrapper
        itself: the source can be released right after construction."""

        def handler(request):
            return httpx2.Response(200, content=b'ok')

        source = AsyncHttpClient(make_aclient(handler))
        shared = AsyncHttpClient(source)
        source_ref = weakref.ref(source)
        del source
        gc.collect()
        assert source_ref() is None
        # the taken client is still usable
        assert (await shared.get('http://test/a')).content == b'ok'

    @pytest.mark.trio
    async def test_unused_wrapper_contributes_no_client(self, monkeypatch):
        """A wrapper that has not created its client yet has none to
        take at construction: the taker creates its own client on the
        first request and owns it (wrap a real client to share one)."""
        created = []

        def handler(request):
            return httpx2.Response(200, content=b'ok')

        class TrackingClient(httpx2.AsyncClient):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx2.MockTransport(handler))
                created.append(self)

        monkeypatch.setattr(httpx2, 'AsyncClient', TrackingClient)
        source = AsyncHttpClient()
        shared = AsyncHttpClient(source)
        assert shared.client is None
        assert (await shared.get('http://test/a')).content == b'ok'
        assert len(created) == 1 and shared.client is created[0]
        # the source was never used, it has no client of its own
        assert source.client is None
        # the taker created the client itself: it owns and closes it
        await shared.aclose()
        assert created[0].is_closed
