"""
Tests for alasio.collection.comment.downloader.

The requests are served by an httpx2.MockTransport handler over the
AsyncHttpClient of the deploy domain, the tests never touch the network. The
downloaded files live on the in-memory filesystem. Every test is async
(pytest-trio); the transport retry waits on the virtual clock
(autojump_clock), so the backoff is never slept for real.
"""
import os
from hashlib import sha1

import httpx2
import pytest
import trio

from alasio.collection.comment.attachment import MAX_CONCURRENT, AttachmentFile
from alasio.collection.comment.declaration import DeclarationError
from alasio.collection.comment.downloader import CommentDownloader
from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

URL_ZIP = 'https://github.com/user-attachments/assets/11111111-1111-1111-1111-111111111111'
URL_IMAGE = 'https://github.com/user-attachments/assets/22222222-2222-2222-2222-222222222222'
URL_DEAD = 'https://github.com/user-attachments/assets/33333333-3333-3333-3333-333333333333'
URL_THIRD = 'https://github.com/user-attachments/assets/44444444-4444-4444-4444-444444444444'
URL_SECOND = 'https://user-images.githubusercontent.com/12345/battle.zip'

ZIP_FIRST = b'PK\x03\x04first-archive'
ZIP_SECOND = b'PK\x03\x04second-archive'
ZIP_THIRD = b'PK\x03\x04third-archive'
PNG = b'\x89PNG\r\n\x1a\nimage'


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
        AsyncHttpClient: Client to inject into CommentDownloader
    """
    return AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


def make_handler(responses, requests=None):
    """
    A handler serving the given response per URL.

    Args:
        responses (dict[str, httpx2.Response]): Response keyed by URL
        requests (list | None): List collecting the requested URLs

    Returns:
        Callable[[httpx2.Request], httpx2.Response]: Handler of the requests
    """

    def handler(request):
        url = str(request.url)
        if requests is not None:
            requests.append(url)
        return responses[url]

    return handler


def expected_file(base, url):
    """
    Build the expected local file of one attachment URL.

    Args:
        base (PathStr): Absolute path of the working directory
        url (str): Attachment URL

    Returns:
        str: Absolute path of the URL named file
    """
    return str(PathStr.new(base).joinpath(sha1(url.encode('utf-8')).hexdigest()))


class TestCommentDownloader:
    """Tests for CommentDownloader"""

    @pytest.mark.trio
    async def test_downloads_every_attachment_in_link_order(self, fs, work_dir):
        """Every attachment is written to a file, images included, in link order"""
        responses = {
            URL_ZIP: httpx2.Response(200, content=ZIP_FIRST),
            URL_IMAGE: httpx2.Response(200, content=PNG),
            URL_SECOND: httpx2.Response(200, content=ZIP_SECOND),
        }
        texts = [
            f'## Test Assets\n\n- [first.zip]({URL_ZIP})',
            f'look at this ![shot]({URL_IMAGE})',
            f'## Test Assets\n\n[second.zip]({URL_SECOND})',
        ]
        downloader = CommentDownloader(work_dir, client=make_client(make_handler(responses)), concurrency=1)
        base = downloader.attachments.work_dir

        with logger.mock_capture_writer() as capture:
            result = await downloader.download(texts)

        assert result == [
            AttachmentFile(
                url=URL_ZIP, file=expected_file(base, URL_ZIP),
                sha1=sha1(ZIP_FIRST).hexdigest(), size=len(ZIP_FIRST),
            ),
            AttachmentFile(
                url=URL_IMAGE, file=expected_file(base, URL_IMAGE),
                sha1=sha1(PNG).hexdigest(), size=len(PNG),
            ),
            AttachmentFile(
                url=URL_SECOND, file=expected_file(base, URL_SECOND),
                sha1=sha1(ZIP_SECOND).hexdigest(), size=len(ZIP_SECOND),
            ),
        ]
        assert atomic_read_bytes(result[0].file) == ZIP_FIRST
        assert atomic_read_bytes(result[1].file) == PNG
        assert atomic_read_bytes(result[2].file) == ZIP_SECOND
        assert sorted(os.listdir(base)) == sorted(
            PathStr.new(item.file).name for item in result
        )
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_ZIP}" ({len(ZIP_FIRST)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{URL_IMAGE}" ({len(PNG)} bytes) to "{result[1].file}"
INFO | Downloaded attachment "{URL_SECOND}" ({len(ZIP_SECOND)} bytes) to "{result[2].file}"
"""

    @pytest.mark.trio
    async def test_links_of_any_section_are_downloaded(self, fs, work_dir):
        """A link outside the Test Assets section is downloaded like any other"""
        responses = {
            URL_ZIP: httpx2.Response(200, content=ZIP_FIRST),
            URL_SECOND: httpx2.Response(200, content=ZIP_SECOND),
            URL_THIRD: httpx2.Response(200, content=ZIP_THIRD),
        }
        requests = []
        texts = [
            f'intro [a.zip]({URL_ZIP})\n\n## Test Assets\n[b.zip]({URL_SECOND})\n\n## Next\n[c.zip]({URL_THIRD})',
        ]

        downloader = CommentDownloader(
            work_dir, client=make_client(make_handler(responses, requests)), concurrency=1
        )
        with logger.mock_capture_writer() as capture:
            result = await downloader.download(texts)

        assert [item.url for item in result] == [URL_ZIP, URL_SECOND, URL_THIRD]
        assert requests == [URL_ZIP, URL_SECOND, URL_THIRD]
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_ZIP}" ({len(ZIP_FIRST)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{URL_SECOND}" ({len(ZIP_SECOND)} bytes) to "{result[1].file}"
INFO | Downloaded attachment "{URL_THIRD}" ({len(ZIP_THIRD)} bytes) to "{result[2].file}"
"""

    @pytest.mark.trio
    async def test_failed_link_is_logged_and_skipped(self, fs, work_dir):
        """A 404 attachment does not hide the other attachments"""
        responses = {
            URL_ZIP: httpx2.Response(200, content=ZIP_FIRST),
            URL_DEAD: httpx2.Response(404),
        }
        texts = [f'a.zip {URL_ZIP}\nb.zip {URL_DEAD}']
        downloader = CommentDownloader(work_dir, client=make_client(make_handler(responses)), concurrency=1)
        base = downloader.attachments.work_dir

        with logger.mock_capture_writer() as capture:
            result = await downloader.download(texts)

        assert result == [
            AttachmentFile(
                url=URL_ZIP, file=expected_file(base, URL_ZIP),
                sha1=sha1(ZIP_FIRST).hexdigest(), size=len(ZIP_FIRST),
            ),
        ]
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_ZIP}" ({len(ZIP_FIRST)} bytes) to "{result[0].file}"
WARNING | Request to "{URL_DEAD}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{URL_DEAD}'
WARNING | Ignored attachment "{URL_DEAD}": Attachment not found (http 404): "{URL_DEAD}"
"""

    @pytest.mark.trio
    async def test_no_link_logs_and_returns_empty(self, fs, work_dir):
        """Texts without attachment links return an empty list"""
        with logger.mock_capture_writer() as capture:
            result = await CommentDownloader(work_dir).download(['plain text', None])

        assert result == []
        assert capture.concat() == """\
INFO | No attachment link found in the texts
"""

    @pytest.mark.trio
    async def test_token_is_passed_to_the_download(self, fs, work_dir):
        """The token only goes to the github.com request"""
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.host == 'github.com':
                return httpx2.Response(200, content=ZIP_FIRST)
            return httpx2.Response(200, content=ZIP_SECOND)

        texts = [f'[a.zip]({URL_ZIP})\n[b.zip]({URL_SECOND})']
        with logger.mock_capture_writer() as capture:
            result = await CommentDownloader(
                work_dir, client=make_client(handler), token='ghs_secret', concurrency=1
            ).download(texts)

        assert [item.url for item in result] == [URL_ZIP, URL_SECOND]
        by_host = {request.url.host: request for request in requests}
        assert by_host['github.com'].headers['authorization'] == 'Bearer ghs_secret'
        assert 'authorization' not in by_host['user-images.githubusercontent.com'].headers
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_ZIP}" ({len(ZIP_FIRST)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{URL_SECOND}" ({len(ZIP_SECOND)} bytes) to "{result[1].file}"
"""

    @pytest.mark.trio
    async def test_injected_client_is_shared_and_left_open(self, fs, work_dir):
        """Every download runs on the injected client, which is not closed"""
        requests = []
        responses = {
            URL_ZIP: httpx2.Response(200, content=ZIP_FIRST),
            URL_SECOND: httpx2.Response(200, content=ZIP_SECOND),
        }
        client = make_client(make_handler(responses, requests))
        async with CommentDownloader(work_dir, client=client, concurrency=1) as downloader:
            assert downloader.attachments.client is client
            with logger.mock_capture_writer() as capture:
                result = await downloader.download([f'[a.zip]({URL_ZIP})\n[b.zip]({URL_SECOND})'])

        assert [item.url for item in result] == [URL_ZIP, URL_SECOND]
        assert sorted(requests) == sorted([URL_ZIP, URL_SECOND])
        assert not client.client.is_closed
        assert repr(downloader).startswith('CommentDownloader(work_dir="')
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{URL_ZIP}" ({len(ZIP_FIRST)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{URL_SECOND}" ({len(ZIP_SECOND)} bytes) to "{result[1].file}"
"""

    @pytest.mark.trio
    async def test_max_bytes_is_passed_to_the_download(self, fs, work_dir):
        """An attachment larger than max_bytes is logged and skipped"""
        oversized = b'PK\x03\x04' + b'x' * 20
        responses = {
            URL_ZIP: httpx2.Response(200, content=oversized),
            URL_SECOND: httpx2.Response(200, content=ZIP_SECOND),
        }
        texts = [f'[a.zip]({URL_ZIP})\n[b.zip]({URL_SECOND})']
        downloader = CommentDownloader(
            work_dir, client=make_client(make_handler(responses)), max_bytes=20, concurrency=1
        )
        base = downloader.attachments.work_dir

        with logger.mock_capture_writer() as capture:
            result = await downloader.download(texts)

        assert result == [
            AttachmentFile(
                url=URL_SECOND, file=expected_file(base, URL_SECOND),
                sha1=sha1(ZIP_SECOND).hexdigest(), size=len(ZIP_SECOND),
            ),
        ]
        message = f'Attachment is larger than the limit of 20 bytes (content-length {len(oversized)}): "{URL_ZIP}"'
        assert capture.concat() == f"""\
WARNING | Request to "{URL_ZIP}" failed (attempt 1/3): AttachmentTooLarge: {message}
WARNING | Ignored attachment "{URL_ZIP}": {message}
INFO | Downloaded attachment "{URL_SECOND}" ({len(ZIP_SECOND)} bytes) to "{result[0].file}"
"""

    @pytest.mark.trio
    async def test_concurrency_one_downloads_serially(self, fs, work_dir, autojump_clock):
        """concurrency=1 downloads the links one after another in link order"""
        urls = [
            f'https://github.com/user-attachments/assets/{index:08d}-0000-0000-0000-000000000000'
            for index in range(3)
        ]
        contents = {url: b'PK\x03\x04' + str(index).encode('utf-8') for index, url in enumerate(urls)}
        active = 0
        peak = 0
        order = []

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            order.append(str(request.url))
            await trio.sleep(0.01)
            active -= 1
            return httpx2.Response(200, content=contents[str(request.url)])

        texts = ['\n'.join(f'[a.zip]({url})' for url in urls)]
        with logger.mock_capture_writer() as capture:
            result = await CommentDownloader(
                work_dir, client=make_client(handler), concurrency=1
            ).download(texts)

        assert peak == 1
        assert order == urls
        assert [item.url for item in result] == urls
        assert capture.concat() == f"""\
INFO | Downloaded attachment "{urls[0]}" ({len(contents[urls[0]])} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{urls[1]}" ({len(contents[urls[1]])} bytes) to "{result[1].file}"
INFO | Downloaded attachment "{urls[2]}" ({len(contents[urls[2]])} bytes) to "{result[2].file}"
"""

    @pytest.mark.trio
    async def test_downloads_concurrently_at_most_max_concurrent(self, fs, work_dir, autojump_clock):
        """At most MAX_CONCURRENT transfers are in flight, the files keep link order"""
        urls = [
            f'https://github.com/user-attachments/assets/{index:08d}-0000-0000-0000-000000000000'
            for index in range(MAX_CONCURRENT * 2)
        ]
        contents = {url: b'PK\x03\x04' + str(index).encode('utf-8') for index, url in enumerate(urls)}
        active = 0
        peak = 0

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await trio.sleep(0.01)
            active -= 1
            return httpx2.Response(200, content=contents[str(request.url)])

        texts = ['\n'.join(f'[a.zip]({url})' for url in urls)]
        with logger.mock_capture_writer() as capture:
            result = await CommentDownloader(work_dir, client=make_client(handler)).download(texts)

        assert peak == MAX_CONCURRENT
        assert [item.url for item in result] == urls
        for item in result:
            assert atomic_read_bytes(item.file) == contents[item.url]
            assert item.sha1 == sha1(contents[item.url]).hexdigest()
        expected = ''
        for item in result:
            expected += f"""\
INFO | Downloaded attachment "{item.url}" ({len(contents[item.url])} bytes) to "{item.file}"
"""
        assert sorted(capture.concat().splitlines(keepends=True)) == sorted(expected.splitlines(keepends=True))

    @pytest.mark.trio
    async def test_retry_wait_does_not_hold_a_request_place(self, fs, work_dir, autojump_clock):
        """A request waiting out a retry leaves its limiter place to the other requests"""
        urls = [
            f'https://github.com/user-attachments/assets/{index:08d}-0000-0000-0000-000000000000'
            for index in range(MAX_CONCURRENT + 1)
        ]
        contents = {url: b'PK\x03\x04' + str(index).encode('utf-8') for index, url in enumerate(urls)}
        retried = False
        other_times = []
        retry_times = []

        async def handler(request):
            nonlocal retried
            url = str(request.url)
            if url == urls[0] and not retried:
                retried = True
                raise httpx2.ReadTimeout('timed out')
            if url == urls[0]:
                retry_times.append(trio.current_time())
            else:
                other_times.append(trio.current_time())
            return httpx2.Response(200, content=contents[url])

        texts = ['\n'.join(f'[a.zip]({url})' for url in urls)]
        with logger.mock_capture_writer() as capture:
            result = await CommentDownloader(work_dir, client=make_client(handler)).download(texts)

        assert [item.url for item in result] == urls
        assert len(retry_times) == 1
        assert len(other_times) == MAX_CONCURRENT
        assert max(other_times) < retry_times[0]
        expected = f"""\
WARNING | Request to "{urls[0]}" failed (attempt 1/3): ReadTimeout: timed out
"""
        for item in result:
            expected += f"""\
INFO | Downloaded attachment "{item.url}" ({len(contents[item.url])} bytes) to "{item.file}"
"""
        assert sorted(capture.concat().splitlines(keepends=True)) == sorted(expected.splitlines(keepends=True))

    @pytest.mark.trio
    async def test_non_string_text_raises(self, fs, work_dir):
        """A text that is neither a string nor None is refused"""
        with pytest.raises(DeclarationError):
            await CommentDownloader(work_dir).download([b'bytes'])
