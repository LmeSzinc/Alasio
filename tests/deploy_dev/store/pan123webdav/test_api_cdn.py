"""
The 123pan direct-link API layer against the fake 123pan service.

These tests pin Pan123CdnApi: the unauthenticated direct-link URL and its
percent-encoding, following the 302 to the stable CDN host, the streamed MD5
with the bounded body and Content-Length checks, the 403 JSON code 1023 as
Pan123CdnUnavailable, the shared retry policy and the caller-side concurrency
limiter.
"""

import hashlib

import httpcore2  # noqa: F401 - the transport is imported before any fake fs
import httpx2
import pytest
import trio

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store.pan123webdav import Pan123CdnApi, Pan123CdnError, Pan123CdnUnavailable
from alasio.deploy_dev.store.pan123webdav.api_cdn import DEFAULT_CONCURRENCY
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

DIRECT_BASE_PATH = '/test-uid/pack'
CDN_BASE_URL = 'http://vip.fake-pan123.local/test-uid/pack'


class _ExplodingStream(httpx2.AsyncByteStream):
    """
    A response body that fails the test if any code tries to read it.
    """

    async def __aiter__(self):
        raise AssertionError('the response body was read')
        yield b''

    async def aclose(self):
        return None


class _ChunkStream(httpx2.AsyncByteStream):
    """
    A response body of fixed chunks, without a Content-Length header.
    """

    def __init__(self, chunks):
        """
        Args:
            chunks (list[bytes]): Chunks yielded by the stream
        """
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        return None


@pytest.fixture
async def cdn_api(fake_webdav):
    """
    A direct-link API client of the fake service.

    Yields:
        Pan123CdnApi: The API, closed when the test ends
    """
    api = fake_webdav.cdn_api()
    try:
        yield api
    finally:
        await api.aclose()


class TestCdnConstruction:
    """The constructor, its validation and the URL builder."""

    @pytest.mark.trio
    async def test_attributes_and_url_escaping(self):
        """The direct-link root is normalized and every key segment is escaped."""
        api = Pan123CdnApi(f'{CDN_BASE_URL}/', timeout=12.5)
        try:
            assert api.base_url == CDN_BASE_URL
            assert api.origin == 'http://vip.fake-pan123.local'
            assert api.timeout == 12.5
            assert api.concurrency == DEFAULT_CONCURRENCY
            assert api.default_concurrency == DEFAULT_CONCURRENCY['default']
            assert api._limiter.get_default().total_tokens == DEFAULT_CONCURRENCY['default']
            assert api.url_for_key('Author_Repo/v1/中文 目录/a+b.txt') == (
                f'{CDN_BASE_URL}/'
                'Author_Repo/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
            )
            assert api.url_for_key('') == CDN_BASE_URL
        finally:
            await api.aclose()

    @pytest.mark.trio
    async def test_init_validation(self):
        """An unusable argument is a ValueError before any request."""
        with pytest.raises(ValueError, match='CDN base url is empty'):
            Pan123CdnApi('')
        with pytest.raises(ValueError, match='must be http or https'):
            Pan123CdnApi('ftp://vip.fake-pan123.local/pack')
        with pytest.raises(ValueError, match='query or a fragment'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack?x=1')
        with pytest.raises(ValueError, match='query or a fragment'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack#frag')
        with pytest.raises(ValueError, match='credentials'):
            Pan123CdnApi('https://user:pass@vip.fake-pan123.local/pack')
        with pytest.raises(ValueError, match='timeout'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack', timeout=0)
        with pytest.raises(ValueError, match='timeout'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack', timeout='soon')
        with pytest.raises(ValueError, match='concurrency'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack', concurrency=0)
        with pytest.raises(ValueError, match='concurrency'):
            Pan123CdnApi('https://vip.fake-pan123.local/pack', concurrency='many')
        with pytest.raises(ValueError, match='concurrency'):
            Pan123CdnApi(
                'https://vip.fake-pan123.local/pack', concurrency={'download': 2})

    @pytest.mark.trio
    async def test_url_for_key_refuses_percent_and_hash(self):
        """A key the direct link cannot serve is refused by the URL builder too."""
        api = Pan123CdnApi(CDN_BASE_URL)
        try:
            with pytest.raises(ValueError, match='%" or "#"'):
                api.url_for_key('v1/pct%20name.bin')
            with pytest.raises(ValueError, match='%" or "#"'):
                api.url_for_key('v1/hash#tag.bin')
        finally:
            await api.aclose()

    @pytest.mark.trio
    async def test_invalid_md5_arguments_send_nothing(self, cdn_api, fake_webdav):
        """A key or max_bytes the API refuses does not reach the service."""
        with pytest.raises(ValueError):
            await cdn_api.md5('', 10)
        with pytest.raises(ValueError, match='relative'):
            await cdn_api.md5('/abs.bin', 10)
        with pytest.raises(ValueError, match='%" or "#"'):
            await cdn_api.md5('v1/pct%20name.bin', 10)
        with pytest.raises(ValueError, match='%" or "#"'):
            await cdn_api.md5('v1/hash#tag.bin', 10)
        with pytest.raises(ValueError, match='max_bytes'):
            await cdn_api.md5('v1/a.bin', -1)
        with pytest.raises(ValueError, match='max_bytes'):
            await cdn_api.md5('v1/a.bin', 'many')
        with pytest.raises(ValueError, match='max_bytes'):
            await cdn_api.md5('v1/a.bin', True)
        with pytest.raises(ValueError, match='expected_size'):
            await cdn_api.md5('v1/a.bin', 10, expected_size=-1)
        with pytest.raises(ValueError, match='expected_size'):
            await cdn_api.md5('v1/a.bin', 10, expected_size='many')
        with pytest.raises(ValueError, match='expected_size'):
            await cdn_api.md5('v1/a.bin', 10, expected_size=True)
        assert fake_webdav.requests == []


class TestCdnMd5:
    """Hashing one stored object through the public direct link."""

    @pytest.mark.trio
    async def test_md5_follows_the_redirect_without_credentials(
            self, cdn_api, fake_webdav):
        """The bytes come from the stable CDN host; no request carries a credential."""
        data = b'direct link content'
        fake_webdav.store_file('v1/data.bin', data)
        assert await cdn_api.md5('v1/data.bin', 1024) == hashlib.md5(data).hexdigest()
        requests = fake_webdav.requests
        assert [request[0] for request in requests] == ['GET', 'GET']
        assert requests[0][1] == f'{DIRECT_BASE_PATH}/v1/data.bin'
        assert requests[1][1] == f'{DIRECT_BASE_PATH}/v1/data.bin'
        assert 'authorization' not in requests[0][2]
        assert 'authorization' not in requests[1][2]

    @pytest.mark.trio
    async def test_md5_hashes_a_directly_answered_empty_body(self):
        """An empty 200 body hashes to the MD5 of zero bytes."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, content=b'')))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            assert await api.md5('v1/empty.bin', 1024) == hashlib.md5(b'').hexdigest()
        finally:
            await api.aclose()
            await raw.aclose()

    @pytest.mark.trio
    async def test_md5_hashes_a_chunked_body_without_content_length(self):
        """A body streamed in chunks is hashed whole, without a Content-Length."""
        def handler(request):
            return httpx2.Response(
                200, stream=_ChunkStream([b'abc', b'def', b'ghi']))

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            digest = await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert digest == hashlib.md5(b'abcdefghi').hexdigest()

    @pytest.mark.trio
    async def test_md5_empty_object_answers_416(self, cdn_api, fake_webdav):
        """A zero-byte object answers 416 on the stable CDN host."""
        fake_webdav.store_file('v1/empty.bin', b'')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123CdnError) as caught:
                await cdn_api.md5('v1/empty.bin', 1024)
        # the message of the status error is httpx's own: the reason phrase of
        # the status comes from the table of its version
        phrase = httpx2.Response(416).reason_phrase
        assert capture.concat() == f"""\
WARNING | Request to "http://vip.fake-pan123.local/test-uid/pack/v1/empty.bin" failed (attempt 1/3): HTTPStatusError: Client error '416 {phrase}' for url 'https://test-uid.cdn.123clouddisk.com/test-uid/pack/v1/empty.bin'
"""
        assert type(caught.value) is Pan123CdnError
        assert caught.value.status == 416
        assert '416' in str(caught.value)

    @pytest.mark.trio
    async def test_md5_checks_expected_size(self, cdn_api, fake_webdav):
        """An expected_size equal to the body passes; another size fails."""
        data = b'data'
        fake_webdav.store_file('v1/data.bin', data)
        assert await cdn_api.md5('v1/data.bin', 1024, expected_size=4) == (
            hashlib.md5(data).hexdigest())
        with pytest.raises(Pan123CdnError, match='body is 4 bytes, expected 5') as caught:
            await cdn_api.md5('v1/data.bin', 1024, expected_size=5)
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_a_streamed_body_size_mismatch_is_an_error(self):
        """A chunked body whose count differs from expected_size is refused."""
        def handler(request):
            return httpx2.Response(200, stream=_ChunkStream([b'abc']))

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError, match='body is 3 bytes, expected 5') as caught:
                await api.md5('v1/data.bin', 1024, expected_size=5)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_md5_escapes_unicode_space_and_plus_key(
            self, cdn_api, fake_webdav):
        """Unicode, space and '+' reach the direct link percent-encoded."""
        data = b'encoded key content'
        fake_webdav.store_file('v1/中文 目录/a+b.txt', data)
        assert await cdn_api.md5('v1/中文 目录/a+b.txt', 1024) == hashlib.md5(data).hexdigest()
        expected = (
            f'{DIRECT_BASE_PATH}/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt')
        assert fake_webdav.requests[0][1] == expected

    @pytest.mark.trio
    async def test_missing_object_is_unavailable_with_code_1023(
            self, cdn_api, fake_webdav):
        """A missing key answers 403 code 1023, not ObjectNotFound and no retry."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123CdnUnavailable) as caught:
                await cdn_api.md5('v1/missing.bin', 1024)
        assert caught.value.status == 403
        assert caught.value.code == 1023
        assert 'v1/missing.bin' in str(caught.value)
        assert '1023' in str(caught.value)
        assert len(fake_webdav.requests) == 1
        assert capture.concat() == ''

    @pytest.mark.trio
    async def test_direct_link_unavailable_is_code_1023(self, cdn_api, fake_webdav):
        """A disabled direct link answers 403 code 1023 as well."""
        fake_webdav.store_file('v1/data.bin', b'data')
        fake_webdav.direct_unavailable = True
        with pytest.raises(Pan123CdnUnavailable) as caught:
            await cdn_api.md5('v1/data.bin', 1024)
        assert caught.value.status == 403
        assert caught.value.code == 1023

    @pytest.mark.trio
    async def test_another_403_code_is_not_unavailable(self):
        """A 403 whose JSON code is not 1023 is a plain Pan123CdnError."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(
                403, json={'message': 'forbidden', 'code': 1000})))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError) as caught:
                await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert type(caught.value) is Pan123CdnError
        assert caught.value.status == 403
        assert caught.value.code == 1000
        assert 'forbidden' in str(caught.value)

    @pytest.mark.trio
    async def test_a_403_without_json_body_is_a_plain_error(self):
        """A 403 with an unusable body keeps its status and has no code."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(403, content=b'<html>no</html>')))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError) as caught:
                await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert type(caught.value) is Pan123CdnError
        assert caught.value.status == 403
        assert caught.value.code is None

    @pytest.mark.trio
    async def test_a_403_with_a_wrongly_typed_code_has_no_code(self):
        """A JSON body whose code is not an integer is repaired to no code."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(
                403, json={'message': 'odd', 'code': 'not-an-int'})))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError) as caught:
                await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert type(caught.value) is Pan123CdnError
        assert caught.value.status == 403
        assert caught.value.code is None
        assert 'odd' in str(caught.value)

    @pytest.mark.trio
    async def test_a_404_is_a_plain_error_and_not_retried(self):
        """A 404 is the answer of the server: one attempt, status on the error."""
        seen = []

        def handler(request):
            seen.append(request)
            return httpx2.Response(404)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123CdnError) as caught:
                    await api.md5('v1/missing.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 404
        assert len(seen) == 1
        assert capture.concat() == f"""\
WARNING | Request to "{CDN_BASE_URL}/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{CDN_BASE_URL}/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_a_body_over_max_bytes_is_refused_before_reading(self):
        """Content-Length over max_bytes fails without touching the body stream."""
        def handler(request):
            return httpx2.Response(
                200, headers={'Content-Length': '100'}, stream=_ExplodingStream())

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError, match='exceeds the readback limit') as caught:
                await api.md5('v1/data.bin', 50)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_a_streamed_body_over_max_bytes_is_stopped(self):
        """A body without Content-Length stops once it exceeds max_bytes."""
        def handler(request):
            return httpx2.Response(
                200, stream=_ChunkStream([b'12345', b'67890']))

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError, match='exceeds the readback limit') as caught:
                await api.md5('v1/data.bin', 7)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_a_content_length_mismatch_is_an_error(self):
        """A body whose length differs from Content-Length fails instead of hashing."""
        def handler(request):
            return httpx2.Response(
                200, headers={'Content-Length': '5'}, stream=_ChunkStream([b'abc']))

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError, match='Content-Length declared 5') as caught:
                await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_redirect_without_location_is_an_error(self):
        """A 302 without a Location is answered as an unexpected status."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(302)))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            with pytest.raises(Pan123CdnError, match='unexpected status 302') as caught:
                await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 302

    @pytest.mark.trio
    async def test_md5_follows_multiple_redirects(self):
        """A redirect chain longer than the old manual cap is followed."""
        hops = []

        def handler(request):
            hops.append(request.url.path)
            if len(hops) <= 8:
                return httpx2.Response(
                    302, headers={'Location': f'{DIRECT_BASE_PATH}/hop{len(hops)}'})
            return httpx2.Response(200, content=b'tail')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        try:
            assert await api.md5('v1/data.bin', 1024) == hashlib.md5(b'tail').hexdigest()
        finally:
            await api.aclose()
            await raw.aclose()
        assert len(hops) == 9
        assert hops[0] == f'{DIRECT_BASE_PATH}/v1/data.bin'
        assert hops[-1] == f'{DIRECT_BASE_PATH}/hop8'

    @pytest.mark.trio
    async def test_redirect_loop_is_an_error(self):
        """A redirect loop is stopped by the http client and reported as a CDN error."""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302, headers={'Location': f'{DIRECT_BASE_PATH}/a.bin'})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(Pan123CdnError, match='too many redirects') as caught:
                    await api.md5('a.bin', 1024)
            finally:
                await api.aclose()
                await raw.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://vip.fake-pan123.local/test-uid/pack/a.bin" failed (attempt 1/3): TooManyRedirects: Exceeded maximum allowed redirects.
"""
        assert caught.value.status is None
        assert len(requests) == 21

    @pytest.mark.trio
    async def test_retries_a_retryable_status_with_the_shared_backoff(
            self, cdn_api, fake_webdav, autojump_clock):
        """A 500 of the direct-link request is retried before the CDN is read."""
        data = b'data'
        fake_webdav.store_file('v1/data.bin', data)
        fake_webdav.direct_fail_next = 1
        fake_webdav.direct_fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            assert await cdn_api.md5('v1/data.bin', 1024) == hashlib.md5(data).hexdigest()
            elapsed = trio.current_time() - start
        assert elapsed == pytest.approx(0.5, abs=0.01)
        assert len(fake_webdav.requests) == 3
        assert capture.concat() == f"""\
WARNING | Request to "{CDN_BASE_URL}/v1/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url '{CDN_BASE_URL}/v1/data.bin'
"""

    @pytest.mark.trio
    async def test_retries_exhausted_is_a_status_error(
            self, cdn_api, fake_webdav, autojump_clock):
        """A direct link that keeps answering 500 fails after REQUEST_ATTEMPTS."""
        cdn_api._client.REQUEST_ATTEMPTS = 2
        fake_webdav.store_file('v1/data.bin', b'data')
        fake_webdav.direct_fail_next = 10
        fake_webdav.direct_fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123CdnError) as caught:
                await cdn_api.md5('v1/data.bin', 1024)
        assert caught.value.status == 500
        assert len(fake_webdav.requests) == 2
        assert capture.concat() == f"""\
WARNING | Request to "{CDN_BASE_URL}/v1/data.bin" failed (attempt 1/2): RetryableStatusError: Server error '500 Internal Server Error' for url '{CDN_BASE_URL}/v1/data.bin'
WARNING | Request to "{CDN_BASE_URL}/v1/data.bin" failed (attempt 2/2): RetryableStatusError: Server error '500 Internal Server Error' for url '{CDN_BASE_URL}/v1/data.bin'
"""

    @pytest.mark.trio
    async def test_transport_error_after_retries_keeps_the_attempts(
            self, autojump_clock):
        """A transport failure is retried and reported when attempts run out."""
        seen = []

        def handler(request):
            seen.append(request)
            raise httpx2.ConnectError('refused')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(CDN_BASE_URL, client=raw)
        api._client.REQUEST_ATTEMPTS = 2
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123CdnError) as caught:
                    await api.md5('v1/data.bin', 1024)
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status is None
        assert 'failed after 2 attempts' in str(caught.value)
        assert len(seen) == 2
        assert capture.concat() == f"""\
WARNING | Request to "{CDN_BASE_URL}/v1/data.bin" failed (attempt 1/2): ConnectError: refused
WARNING | Request to "{CDN_BASE_URL}/v1/data.bin" failed (attempt 2/2): ConnectError: refused
"""

    @pytest.mark.trio
    async def test_a_client_created_by_the_api_is_closed(self):
        """A client the API created is released by aclose(); an injected one is not."""
        api = Pan123CdnApi(CDN_BASE_URL)
        raw = api._client._get_aclient()
        assert raw.is_closed is False
        await api.aclose()
        assert raw.is_closed is True
        # closing is idempotent
        await api.aclose()

    @pytest.mark.trio
    async def test_an_injected_client_is_wrapped_and_not_closed(self):
        """The API wraps an injected client and leaves it owned by the caller."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, content=b'')))
        api = Pan123CdnApi(
            base_url=CDN_BASE_URL, client=raw)
        try:
            assert isinstance(api._client, AsyncHttpClient)
            assert api._client.client is raw
        finally:
            await api.aclose()
        assert raw.is_closed is False
        await raw.aclose()


class TestCdnConcurrency:
    """The direct-link API has its own caller-side concurrency limiter."""

    @pytest.mark.trio
    async def test_md5_requests_in_flight_are_bounded(self, autojump_clock):
        """No more than the configured limit of reads run at once."""
        active = 0
        peak = 0

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await trio.sleep(0.1)
            finally:
                active -= 1
            return httpx2.Response(200, content=b'body')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(
            base_url=CDN_BASE_URL,
            client=raw, concurrency=2)
        try:
            start = trio.current_time()
            async with trio.open_nursery() as nursery:
                for index in range(5):
                    nursery.start_soon(api.md5, 'v1/%d.bin' % index, 1024)
            elapsed = trio.current_time() - start
            statistics = api._limiter.get_default().statistics()
        finally:
            await api.aclose()
            await raw.aclose()
        assert peak == 2
        assert elapsed == pytest.approx(0.3, abs=0.01)
        assert statistics.total_tokens == 2
        assert statistics.borrowed_tokens == 0

    @pytest.mark.trio
    async def test_the_limiter_is_released_between_retries(self, autojump_clock):
        """A retry waits outside the limiter, so another read can use the slot."""
        failed_once = trio.Event()
        acquired_after_failure = trio.Event()
        release = trio.Event()
        calls = []

        async def handler(request):
            calls.append(request)
            if len(calls) == 1:
                failed_once.set()
                return httpx2.Response(500)
            # the second read (or the retried one) waits for the first slot
            # to be free before the retry attempt starts
            if not failed_once.is_set():
                raise AssertionError('unexpected order')
            acquired_after_failure.set()
            await release.wait()
            return httpx2.Response(200, content=b'body')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123CdnApi(
            base_url=CDN_BASE_URL,
            client=raw, concurrency=1)

        async def first():
            await api.md5('v1/a.bin', 1024)

        async def second():
            assert await api.md5('v1/b.bin', 1024) == hashlib.md5(b'body').hexdigest()
            acquired_after_failure.set()

        with logger.mock_capture_writer() as capture:
            try:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(first)
                    await failed_once.wait()
                    nursery.start_soon(second)
                    with trio.fail_after(1):
                        await acquired_after_failure.wait()
                    release.set()
            finally:
                await api.aclose()
                await raw.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://vip.fake-pan123.local/test-uid/pack/v1/a.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://vip.fake-pan123.local/test-uid/pack/v1/a.bin'
"""
        assert api._limiter.get_default().borrowed_tokens == 0

    @pytest.mark.trio
    async def test_the_limiter_is_independent_of_the_webdav_api(self, fake_webdav):
        """Holding every WebDAV GET place does not delay a direct-link read."""
        data = b'data'
        fake_webdav.store_file('v1/data.bin', data)
        fake_webdav.store_file('v1/other.bin', b'other')
        webdav = fake_webdav.api()
        cdn = fake_webdav.cdn_api()
        fake_webdav.get_gate = trio.Event()
        held = webdav.concurrency['get']

        async def blocked_digest():
            await webdav.digest('v1/other.bin')

        try:
            async with trio.open_nursery() as nursery:
                for _ in range(held):
                    nursery.start_soon(blocked_digest)
                with trio.fail_after(5):
                    while len([
                        request for request in fake_webdav.requests
                        if request[1] == '/webdav/v1/other.bin'
                    ]) < held:
                        await trio.sleep(0)
                # all WebDAV GET places are occupied and blocked; the direct
                # link has its own limiter and completes at once
                with trio.fail_after(1):
                    assert await cdn.md5(
                        'v1/data.bin', 1024) == hashlib.md5(data).hexdigest()
                fake_webdav.get_gate.set()
        finally:
            await cdn.aclose()
            await webdav.aclose()
