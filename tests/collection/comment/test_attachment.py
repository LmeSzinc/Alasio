"""
Tests for alasio.collection.comment.attachment.

The requests are served by an httpx2.MockTransport handler over the
AsyncHttpClient of the deploy domain, the tests never touch the network.
The downloaded files live on the in-memory filesystem. Every test is async
(pytest-trio) and the transport retry waits on the virtual clock
(autojump_clock), so the backoff is never slept for real.
"""
import os
from hashlib import sha1
from http import HTTPStatus

import httpx2
import pytest
import trio

from alasio.collection.comment.attachment import (
    MAX_REDIRECTS, AttachmentDownloader, AttachmentError, AttachmentFile, AttachmentNotFound, AttachmentTooLarge
)
from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

URL = 'https://github.com/user-attachments/assets/0bf77bdd-7d88-4984-dde1-4adc8b148888'
URL_IMAGE = 'https://user-images.githubusercontent.com/12345/0bf77bdd.png'
ZIP = b'PK\x03\x04zip-content'
ZIP_OTHER = b'PK\x03\x04other-content'
S3_URL = 'https://prod-files-secure.s3.us-west-2.amazonaws.com/bucket/key?X-Amz-Signature=abc'


class BrokenStream(httpx2.AsyncByteStream):
    """A response stream that breaks after the first chunk."""

    async def __aiter__(self):
        yield b'PK\x03\x04partial'
        raise httpx2.ReadTimeout('timed out')


class ChunkStream(httpx2.AsyncByteStream):
    """A response stream serving one chunk without a Content-Length header."""

    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data


@pytest.fixture
def work_dir(fs):
    """
    The working directory of the downloads on the fake filesystem.

    Returns:
        PathStr: Absolute path of the folder, not created yet
    """
    return PathStr.new(fs.root_dir.path).joinpath('work')


def make_client(handler):
    """
    An AsyncHttpClient over a httpx2.AsyncClient with a MockTransport handler.

    Args:
        handler (Callable[[httpx2.Request], httpx2.Response]): Handler of the
            requests

    Returns:
        AsyncHttpClient: Client to inject into AttachmentDownloader
    """
    return AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


def make_downloader(work_dir, handler, **kwargs):
    """
    An AttachmentDownloader over the handler with the work dir.

    Args:
        work_dir (PathStr): Working directory of the downloads
        handler (Callable[[httpx2.Request], httpx2.Response]): Handler of the
            requests
        **kwargs: Other arguments of AttachmentDownloader

    Returns:
        AttachmentDownloader: Downloader under test
    """
    return AttachmentDownloader(work_dir, client=make_client(handler), **kwargs)


async def raises_on_unbuildable_location(location):
    """
    Whether the installed httpx2 raises out of a request answered by a redirect.

    httpx2 builds the redirect request of a redirect response to fill in
    `Response.next_request`, also when the caller does not follow it. Its
    versions differ in what they do with a Location they cannot build: the
    older ones raise the InvalidURL / RemoteProtocolError of the build out of
    the request, the newer ones drop the request to build and hand the response
    over, so the downloader refuses the Location on its own. A test asserts the
    behaviour of the installed version.

    Args:
        location (str): Location header of the response of the request

    Returns:
        bool: True when the request itself raised
    """
    def handler(request):
        return httpx2.Response(302, headers={'Location': location})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    try:
        await client.request('GET', URL, follow_redirects=False)
    except (httpx2.HTTPError, httpx2.InvalidURL):
        return True
    finally:
        await client.aclose()
    return False


def file_for_url(work_dir, url):
    """
    The local file expected for one attachment URL.

    Args:
        work_dir (PathStr): Working directory of the downloads
        url (str): Attachment URL

    Returns:
        PathStr: Absolute path of the expected file
    """
    return work_dir.joinpath(sha1(url.encode('utf-8')).hexdigest())


class TestAttachmentDownloader:
    """Tests for AttachmentDownloader"""

    @pytest.mark.trio
    async def test_constructor_does_not_create_the_work_dir(self, fs, work_dir):
        """The constructor only records the folder, the atomic write creates it"""
        downloader = AttachmentDownloader(work_dir, client=make_client(lambda request: httpx2.Response(200)))
        assert not work_dir.exists()
        assert downloader.work_dir == work_dir.abspath()
        assert repr(downloader) == f'AttachmentDownloader(work_dir="{downloader.work_dir}")'

    @pytest.mark.trio
    async def test_downloads_content_to_the_url_named_file(self, fs, work_dir):
        """A 200 response is streamed into the sha1(url) named file of the work dir"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)

        digest = sha1(ZIP).hexdigest()
        expected = file_for_url(downloader.work_dir, URL)
        assert result == AttachmentFile(url=URL, file=str(expected), sha1=digest, size=len(ZIP))
        assert atomic_read_bytes(result.file) == ZIP
        assert os.listdir(downloader.work_dir) == [expected.name]
        assert len(requests) == 1
        assert requests[0].method == 'GET'
        assert str(requests[0].url) == URL
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{expected}"
"""

    @pytest.mark.trio
    async def test_same_url_replaces_the_file(self, fs, work_dir):
        """Downloading the same URL again replaces the file atomically"""
        contents = iter([ZIP, ZIP_OTHER])

        def handler(request):
            return httpx2.Response(200, content=next(contents))

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            first = await downloader.download(URL)
            second = await downloader.download(URL)

        expected = file_for_url(downloader.work_dir, URL)
        assert first.file == second.file == str(expected)
        assert first.sha1 == sha1(ZIP).hexdigest()
        assert second.sha1 == sha1(ZIP_OTHER).hexdigest()
        assert os.listdir(downloader.work_dir) == [expected.name]
        assert atomic_read_bytes(second.file) == ZIP_OTHER
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{expected}"
INFO | Downloaded attachment "{URL}" ({len(ZIP_OTHER)} bytes) to "{expected}"
"""

    @pytest.mark.trio
    async def test_token_sent_to_github_only(self, fs, work_dir):
        """The token goes to github.com and is stripped on the redirect to storage"""
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.host == 'github.com':
                return httpx2.Response(302, headers={'Location': S3_URL})
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler, token='ghs_secret')
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)

        assert atomic_read_bytes(result.file) == ZIP
        assert len(requests) == 2
        assert requests[0].headers['authorization'] == 'Bearer ghs_secret'
        assert 'authorization' not in requests[1].headers
        assert 'cookie' not in requests[1].headers
        assert 'proxy-authorization' not in requests[1].headers
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL}'
Redirect location: '{S3_URL}'
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.trio
    async def test_user_images_downloads_without_token(self, fs, work_dir):
        """The token is not sent to the user-images host either"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler, token='ghs_secret')
        with logger.mock_capture_writer() as capture:
            await downloader.download(URL_IMAGE)
        assert 'authorization' not in requests[0].headers
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_IMAGE}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL_IMAGE)}"
"""

    @pytest.mark.trio
    async def test_anonymous_download_sends_no_authorization(self, fs, work_dir):
        """A public repository downloads without a token"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            await downloader.download(URL)
        assert 'authorization' not in requests[0].headers
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.trio
    async def test_follows_five_redirects(self, fs, work_dir):
        """A chain of MAX_REDIRECTS redirects ends on the content"""
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) <= MAX_REDIRECTS:
                return httpx2.Response(302, headers={'Location': f'https://cdn{len(requests)}.example.com/file'})
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)
        assert atomic_read_bytes(result.file) == ZIP
        assert len(requests) == MAX_REDIRECTS + 1
        expected = ''
        previous = URL
        for hop in range(1, MAX_REDIRECTS + 1):
            location = f'https://cdn{hop}.example.com/file'
            expected += f"""\
WARNING | Request to "{previous}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{previous}'
Redirect location: '{location}'
"""
            previous = location
        expected += f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""
        assert capture.concat() == expected

    @pytest.mark.trio
    async def test_refuses_more_than_five_redirects(self, fs, work_dir):
        """A chain longer than MAX_REDIRECTS is refused"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302, headers={'Location': f'https://cdn{len(requests)}.example.com/file'})

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError, match='redirects'):
                await downloader.download(URL)
        assert len(requests) == MAX_REDIRECTS + 1
        expected = ''
        previous = URL
        for hop in range(1, MAX_REDIRECTS + 2):
            location = f'https://cdn{hop}.example.com/file'
            expected += f"""\
WARNING | Request to "{previous}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{previous}'
Redirect location: '{location}'
"""
            previous = location
        assert capture.concat() == expected
        assert not downloader.work_dir.exists()

    @pytest.mark.trio
    async def test_redirect_without_location_raises(self, fs, work_dir):
        """A redirect response without a Location header is refused"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError, match='location'):
                await downloader.download(URL)
        assert len(requests) == 1
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL}'
"""

    @pytest.mark.parametrize('location', [
        'file:///etc/passwd',
        'ftp://cdn.example.com/file',
        'javascript:alert(1)',
        'http://127.0.0.1/file',
        'http://[::1]/file',
        'http://10.0.0.1/file',
        'http://192.168.1.1/file',
        'http://169.254.169.254/latest/meta-data',
        'http://localhost/file',
        'http://foo.localhost/file',
        'http://0.0.0.0/file',
        'https://user:pass@cdn.example.com/file',
    ])
    @pytest.mark.trio
    async def test_refuses_unsafe_redirect(self, fs, work_dir, location):
        """Redirects off http(s) or to local hosts are refused before the next request"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302, headers={'Location': location})

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError):
                await downloader.download(URL)
        assert len(requests) == 1
        assert not downloader.work_dir.exists()
        if await raises_on_unbuildable_location(location):
            # the redirect request can not be built: the refusal of httpx2 is
            # the failure the client logs for the attempt
            assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): InvalidURL: For absolute URLs, path must be empty or begin with '/'
"""
        else:
            assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL}'
Redirect location: '{location}'
"""

    @pytest.mark.trio
    async def test_malformed_redirect_port_is_refused(self, fs, work_dir, autojump_clock):
        """A Location with a malformed port is refused, by httpx2 or by the downloader"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302, headers={'Location': 'http://cdn.example.com:bad/file'})

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError, match='invalid location'):
                await downloader.download(URL)
        if await raises_on_unbuildable_location('http://cdn.example.com:bad/file'):
            # httpx2 raises a transport error while building the redirect
            # request: the client retries the request, every attempt is logged
            assert len(requests) == 3
            assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): RemoteProtocolError: Invalid URL in location header: Invalid port: 'bad'.
WARNING | Request to "{URL}" failed (attempt 2/3): RemoteProtocolError: Invalid URL in location header: Invalid port: 'bad'.
WARNING | Request to "{URL}" failed (attempt 3/3): RemoteProtocolError: Invalid URL in location header: Invalid port: 'bad'.
"""
        else:
            # httpx2 hands the 302 over: the downloader refuses the location
            # itself, and a Location a retry cannot fix is not retried
            assert len(requests) == 1
            assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL}'
Redirect location: 'http://cdn.example.com:bad/file'
"""

    @pytest.mark.trio
    async def test_relative_redirect_is_resolved(self, fs, work_dir):
        """A relative Location resolves against the URL of the hop"""
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx2.Response(302, headers={'Location': '/user-attachments/assets/next'})
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)
        assert atomic_read_bytes(result.file) == ZIP
        assert str(requests[1].url) == 'https://github.com/user-attachments/assets/next'
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL}'
Redirect location: '/user-attachments/assets/next'
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.parametrize('url', [
        'http://github.com/user-attachments/assets/x',
        'https://example.com/archive.zip',
        'https://github.com/other/repo/archive.zip',
        'https://github.com/user-attachments/assets/',
        'https://github.com/user-attachments/assets/a/b',
        'https://user:pass@github.com/user-attachments/assets/x',
        'https://github.com:8443/user-attachments/assets/x',
        'https://github.com:bad/user-attachments/assets/x',
        'https://user-images.githubusercontent.com/',
        'https://user-images.githubusercontent.com',
        '',
        123,
    ])
    @pytest.mark.trio
    async def test_refuses_other_urls(self, fs, work_dir, url):
        """Non-upload URLs, credentials and ports are refused before any request"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with pytest.raises(AttachmentError):
            await downloader.download(url)
        assert requests == []

    @pytest.mark.trio
    async def test_not_found_raises_without_retry(self, fs, work_dir):
        """A 404 raises AttachmentNotFound at once"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(404)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentNotFound):
                await downloader.download(URL)
        assert len(requests) == 1
        assert not downloader.work_dir.exists()
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{URL}'
"""

    @pytest.mark.parametrize('status', [400, 401, 403, 410, 429, 451, 500, 503])
    @pytest.mark.trio
    async def test_status_error_raises_without_retry(self, fs, work_dir, status):
        """A status error is the answer of the server: it raises at once"""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(status)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError, match=f'http {status}'):
                await downloader.download(URL)
        assert len(requests) == 1
        assert not downloader.work_dir.exists()
        kind = 'Client error' if status < 500 else 'Server error'
        phrase = HTTPStatus(status).phrase
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): HTTPStatusError: {kind} '{status} {phrase}' for url '{URL}'
"""

    @pytest.mark.trio
    async def test_transport_error_retried_by_the_client(self, fs, work_dir, autojump_clock):
        """A read timeout is retried by the AsyncHttpClient of the domain"""
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) == 1:
                raise httpx2.ReadTimeout('timed out')
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)
        assert atomic_read_bytes(result.file) == ZIP
        assert len(requests) == 2
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): ReadTimeout: timed out
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{result.file}"
"""

    @pytest.mark.trio
    async def test_transport_error_exhausts_client_attempts(self, fs, work_dir, autojump_clock):
        """A transport error that never recovers raises after the client attempts"""
        requests = []

        def handler(request):
            requests.append(request)
            raise httpx2.ConnectError('connection refused')

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentError, match='Attachment download failed'):
                await downloader.download(URL)
        assert len(requests) == 3
        assert not downloader.work_dir.exists()
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): ConnectError: connection refused
WARNING | Request to "{URL}" failed (attempt 2/3): ConnectError: connection refused
WARNING | Request to "{URL}" failed (attempt 3/3): ConnectError: connection refused
"""

    @pytest.mark.trio
    async def test_mid_stream_error_discards_the_tmp_file_and_retries(self, fs, work_dir, autojump_clock):
        """A transport error while streaming leaves no partial file and restarts the transfer"""
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx2.Response(200, stream=BrokenStream())
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)

        assert atomic_read_bytes(result.file) == ZIP
        assert result.size == len(ZIP)
        assert len(requests) == 2
        assert os.listdir(downloader.work_dir) == [file_for_url(downloader.work_dir, URL).name]
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): ReadTimeout: timed out
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{result.file}"
"""

    @pytest.mark.trio
    async def test_content_length_over_limit_raises(self, fs, work_dir):
        """A declared Content-Length larger than max_bytes raises before any write"""
        def handler(request):
            return httpx2.Response(200, content=b'x' * 20)

        downloader = make_downloader(work_dir, handler, max_bytes=10)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentTooLarge, match='content-length 20'):
                await downloader.download(URL)
        assert not downloader.work_dir.exists()
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): AttachmentTooLarge: Attachment is larger than the limit of 10 bytes (content-length 20): "{URL}"
"""

    @pytest.mark.trio
    async def test_body_without_length_over_limit_raises(self, fs, work_dir):
        """A streamed body without Content-Length is counted while it writes"""
        def handler(request):
            return httpx2.Response(200, stream=ChunkStream(b'x' * 20))

        downloader = make_downloader(work_dir, handler, max_bytes=10)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(AttachmentTooLarge, match='limit of 10 bytes'):
                await downloader.download(URL)
        assert not downloader.work_dir.exists()
        assert capture.concat() == f"""\
WARNING | Request to "{URL}" failed (attempt 1/3): AttachmentTooLarge: Attachment is larger than the limit of 10 bytes: "{URL}"
"""

    @pytest.mark.trio
    async def test_body_at_limit_is_accepted(self, fs, work_dir):
        """A body of exactly max_bytes bytes is accepted"""
        def handler(request):
            return httpx2.Response(200, content=b'x' * 10)

        downloader = make_downloader(work_dir, handler, max_bytes=10)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(URL)
        assert result.size == 10
        assert atomic_read_bytes(result.file) == b'x' * 10
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" (10 bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.trio
    async def test_injected_client_is_left_open(self, fs, work_dir):
        """An injected AsyncHttpClient belongs to the caller and is not closed"""
        client = make_client(lambda request: httpx2.Response(200, content=ZIP))
        async with AttachmentDownloader(work_dir, client=client) as downloader:
            assert downloader.client is client
            with logger.mock_capture_writer() as capture:
                await downloader.download(URL)
        assert not client.client.is_closed
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.trio
    async def test_created_client_is_closed_on_exit(self, fs, work_dir, monkeypatch):
        """An AsyncHttpClient created by the downloader is closed by the context"""
        created = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request: httpx2.Response(200)))
        monkeypatch.setattr(AsyncHttpClient, 'create_client', classmethod(lambda cls: created))
        async with AttachmentDownloader(work_dir) as downloader:
            assert isinstance(downloader.client, AsyncHttpClient)
            await downloader.client.get('https://example.com/')
            assert not created.is_closed
        assert created.is_closed

    @pytest.mark.parametrize('concurrency', [0, -1, True, 1.5, '4'])
    def test_invalid_concurrency_raises(self, fs, work_dir, concurrency):
        """concurrency must be a positive integer"""
        client = make_client(lambda request: httpx2.Response(200, content=ZIP))
        with pytest.raises(ValueError):
            AttachmentDownloader(work_dir, client=client, concurrency=concurrency)

    @pytest.mark.trio
    async def test_concurrency_one_limits_requests_to_one(self, fs, work_dir, autojump_clock):
        """concurrency=1 sends one request at a time"""
        active = 0
        peak = 0

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await trio.sleep(0.01)
            active -= 1
            return httpx2.Response(200, content=ZIP)

        downloader = make_downloader(work_dir, handler, concurrency=1)
        assert downloader.concurrency == 1
        with logger.mock_capture_writer() as capture:
            await downloader.download(URL)
        assert peak == 1
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL}" ({len(ZIP)} bytes) to "{file_for_url(downloader.work_dir, URL)}"
"""

    @pytest.mark.trio
    async def test_download_without_body_raises(self, fs, work_dir):
        """A client returning without streaming a body raises AttachmentError"""
        class EmptyClient:
            REQUEST_ATTEMPTS = 1

            async def stream_once(self, url, consume, headers=None, follow_redirects=False):
                return None

            async def retry(self, url, attempt, attempts):
                await attempt()

            async def aclose(self):
                return None

        downloader = AttachmentDownloader(work_dir, client=EmptyClient())
        with pytest.raises(AttachmentError, match='no body'):
            await downloader.download(URL)
