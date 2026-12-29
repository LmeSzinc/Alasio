"""
Tests for alasio.collection.comment.issue.

The pages are the sanitized html fixtures of tests/collection/comment/fixtures,
served by an httpx2.MockTransport over the AsyncHttpClient of the deploy
domain: the tests never touch the network. Fixture contents are read when this
module is imported, before the in-memory filesystem fixture patches `open`.
"""
import os
import re
from hashlib import sha1

import httpx2
import pytest
import trio

from alasio.collection.comment.attachment import AttachmentFile
from alasio.collection.comment.downloader import CommentDownloader
from alasio.collection.comment.issue import (
    IssueClient, IssueDownloader, IssueError, IssueNotFound, IssueRedirectError, IssueRef, IssueTooLarge, IssueUrlError
)
from alasio.collection.comment.issue_html import IssuePage, IssueParseError, IssueThread, extract_embedded_data
from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_read_text
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

ATT = 'https://github.com/user-attachments/assets/'
URL_ASSETS = ATT + '00000000-0000-0000-0000-000000000001'
URL_BOT = ATT + '00000000-0000-0000-0000-000000000002'
URL_ASSETS2 = ATT + '00000000-0000-0000-0000-000000000003'
URL_MORE = ATT + '00000000-0000-0000-0000-000000000005'
URL_CODE_BLOCK = ATT + '00000000-0000-0000-0000-000000000009'
IMG_SHOT = 'https://user-images.githubusercontent.com/00000000/00000000-shot.png'
IMG_SHOT13 = 'https://user-images.githubusercontent.com/00000000/00000013-shot.png'

URL_ISSUE = 'https://github.com/owner1/repo1/issues/1'
URL_PULL = 'https://github.com/owner1/repo1/pull/1'
URL_MORE_1 = (
    'https://github.com/owner1/repo1/pull/1/timeline_more_items'
    '?after_cursor=cursor1&before_cursor=cursor2'
)
URL_MORE_2 = (
    'https://github.com/owner1/repo1/pull/1/timeline_more_items'
    '?after_cursor=cursor2&before_cursor=cursor3'
)
URL_MORE_3 = (
    'https://github.com/owner1/repo1/pull/1/timeline_more_items'
    '?after_cursor=cursor3&before_cursor=cursor4'
)

ZIP_ONE = b'PK\x03\x04first-archive'
ZIP_TWO = b'PK\x03\x04second-archive'
PNG_ONE = b'\x89PNG\r\n\x1a\nfirst-shoot'


def _read_fixture(name):
    """
    Read one fixed html fixture of the tests, on the real filesystem.

    Args:
        name (str): Name of the fixture file

    Returns:
        str: Content of the fixture
    """
    path = os.path.join(os.path.dirname(__file__), 'fixtures', name)
    with open(path, encoding='utf-8') as f:
        return f.read()


ISSUE_TIMELINE = _read_fixture('issue_timeline.html')
ISSUE_TIMELINE_GAP = _read_fixture('issue_timeline_gap.html')
ISSUE_CONVERSATION = _read_fixture('issue_conversation.html')
ISSUE_CONVERSATION_INCOMPLETE = _read_fixture('issue_conversation_incomplete.html')
PULL_PAGE = _read_fixture('pull.html')
PULL_MORE = _read_fixture('pull_more.html')
PULL_MORE_END = _read_fixture('pull_more_end.html')

ISSUE_PAGES = {
    'issue_timeline': ISSUE_TIMELINE,
    'issue_timeline_gap': ISSUE_TIMELINE_GAP,
    'issue_conversation': ISSUE_CONVERSATION,
    'issue_conversation_incomplete': ISSUE_CONVERSATION_INCOMPLETE,
}

PLAIN_ISSUE = (
    '<!DOCTYPE html><html><body>'
    '<script type="application/json" data-target="react-app.embeddedData">'
    '{"payload":{"issueViewerRoute":{"data":{"repository":{"issue":{'
    '"title":"Title 1","body":"",'
    '"timelineItems":{"totalCount":0,"edges":[]}}}}}}}'
    '</script></body></html>'
)


def make_client(handler):
    """
    An AsyncHttpClient over a httpx2.AsyncClient with a MockTransport handler.

    Args:
        handler (Callable[[httpx2.Request], httpx2.Response]): Handler of the
            requests

    Returns:
        AsyncHttpClient: Client to inject into IssueClient
    """
    return AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


def make_handler(responses, requests=None):
    """
    A handler serving the given response per URL.

    Args:
        responses (dict[str, Any]): Value of a URL: the html text or body of
            a 200 response, an httpx2.Response, an exception to raise, or a
            callable building the response of each request
        requests (list | None): List collecting the requests

    Returns:
        Callable[[httpx2.Request], httpx2.Response]: Handler of the requests
    """

    def handler(request):
        if requests is not None:
            requests.append(request)
        item = responses[str(request.url)]
        if callable(item):
            item = item()
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx2.Response):
            return item
        content = item.encode('utf-8') if isinstance(item, str) else item
        return httpx2.Response(200, content=content)

    return handler


@pytest.fixture
def work_dir(fs):
    """
    The working directory of the downloads on the fake filesystem.

    Returns:
        PathStr: Absolute path of the folder, not created yet
    """
    return PathStr.new(fs.root_dir.path).joinpath('work')


class TestIssueUrlParse:
    """Tests for IssueRef.parse"""

    @pytest.mark.parametrize('url, expected', [
        ('https://github.com/owner1/repo1/issues/1', ('owner1', 'repo1', 1, 'issue')),
        ('https://github.com/owner1/repo1/pull/2', ('owner1', 'repo1', 2, 'pull')),
        ('https://github.com/owner1/repo1/issues/3/', ('owner1', 'repo1', 3, 'issue')),
        ('https://github.com/owner1/repo1/pull/4/files', ('owner1', 'repo1', 4, 'pull')),
        ('https://github.com/owner1/repo1/pull/5?w=1', ('owner1', 'repo1', 5, 'pull')),
        (
            'https://github.com/owner1/repo1/issues/6#issuecomment-1',
            ('owner1', 'repo1', 6, 'issue'),
        ),
        ('http://github.com/owner1/repo1/issues/7', ('owner1', 'repo1', 7, 'issue')),
        ('https://github.com/owner-1/repo.1_x-y/issues/12', ('owner-1', 'repo.1_x-y', 12, 'issue')),
    ])
    def test_parse_valid(self, url, expected):
        """A valid issue or pull request url is parsed into its parts"""
        owner, repo, number, kind = expected
        ref = IssueRef.parse(url)
        assert ref.owner == owner
        assert ref.repo == repo
        assert ref.number == number
        assert ref.kind == kind
        assert ref.path == ('issues' if kind == 'issue' else 'pull')
        expected_url = f'https://github.com/{owner}/{repo}/{ref.path}/{number}'
        assert ref.url == expected_url
        assert str(ref) == expected_url

    @pytest.mark.parametrize('url', [
        '',
        'not a url',
        'ftp://github.com/owner1/repo1/issues/1',
        'https://gitlab.com/owner1/repo1/issues/1',
        'https://api.github.com/repos/owner1/repo1/issues/1',
        'https://www.github.com/owner1/repo1/issues/1',
        'https://user:pass@github.com/owner1/repo1/issues/1',
        'https://github.com:8443/owner1/repo1/issues/1',
        'https://github.com/owner1/repo1',
        'https://github.com/owner1/repo1/issues',
        'https://github.com/owner1/repo1/wiki/1',
        'https://github.com/owner1/repo1/issues/0',
        'https://github.com/owner1/repo1/issues/01',
        'https://github.com/owner1/repo1/issues/abc',
        'https://github.com/-owner/repo1/issues/1',
        'https://github.com/owner-/repo1/issues/1',
        'https://github.com/owner1/../issues/1',
        'https://github.com/owner1/./issues/1',
        'https://github.com/owner1/repo 1/issues/1',
    ])
    def test_parse_invalid(self, url):
        """A url that is not an issue or pull request url of GitHub is refused"""
        with pytest.raises(IssueUrlError):
            IssueRef.parse(url)

    def test_parse_non_string(self):
        """A non string url is refused"""
        with pytest.raises(IssueUrlError):
            IssueRef.parse(123)


class TestIssueClientFetch:
    """Tests for IssueClient reading the pages"""

    def _client(self, handler):
        """
        Args:
            handler (Callable): Handler of the MockTransport

        Returns:
            tuple[IssueClient, AsyncHttpClient]: The client and its http client
        """
        http = make_client(handler)
        return IssueClient(client=http), http

    @pytest.mark.trio
    async def test_fetch_issue(self):
        """An Issue page is requested as html and parsed into a thread"""
        requests = []
        client, _ = self._client(make_handler({URL_ISSUE: ISSUE_TIMELINE}, requests))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert isinstance(thread, IssueThread)
        assert thread.ref == IssueRef.parse(URL_ISSUE)
        assert len(thread.comments) == 13
        assert thread.incomplete is False
        assert len(requests) == 1
        assert requests[0].headers['accept'] == 'text/html,application/xhtml+xml'
        assert 'authorization' not in requests[0].headers
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""

    @pytest.mark.trio
    async def test_fetch_pull_with_pagination(self):
        """The hidden timeline items of a pull request are read page by page"""
        requests = []
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_PULL)
        assert thread.ref == IssueRef.parse(URL_PULL)
        assert thread.title == 'Title 1'
        assert thread.body.startswith('Comment 1')
        assert len(thread.comments) == 13
        assert [comment.body.split('\n')[0] for comment in thread.comments] == [
            'Comment %d' % index for index in range(2, 15)
        ]
        assert thread.incomplete is False
        assert [str(request.url) for request in requests] == [URL_PULL, URL_MORE_1, URL_MORE_2]
        assert all(
            request.headers['accept'] == 'text/html,application/xhtml+xml'
            for request in requests
        )
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
"""

    @pytest.mark.trio
    async def test_fetch_with_pages_issue(self):
        """An Issue page keeps its raw embedded JSON as its page data"""
        client, _ = self._client(make_handler({URL_ISSUE: ISSUE_TIMELINE}))
        with logger.mock_capture_writer() as capture:
            thread, pages = await client.fetch_with_pages(URL_ISSUE)
        assert pages == [
            IssuePage(
                url=URL_ISSUE,
                kind='json',
                content=extract_embedded_data(ISSUE_TIMELINE).raw_json,
            )
        ]
        assert len(thread.comments) == 13
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""

    @pytest.mark.trio
    async def test_fetch_with_pages_pull(self):
        """A pull request page keeps its embedded JSON and every fragment html"""
        requests = []
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            thread, pages = await client.fetch_with_pages(URL_PULL)
        assert [page.url for page in pages] == [URL_PULL, URL_MORE_1, URL_MORE_2]
        assert [page.kind for page in pages] == ['json', 'html', 'html']
        assert pages[0].content == extract_embedded_data(PULL_PAGE).raw_json
        assert pages[1].content == PULL_MORE
        assert pages[2].content == PULL_MORE_END
        assert len(thread.comments) == 13
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
"""

    @pytest.mark.trio
    async def test_pull_page_without_embedded_json(self):
        """A pull request page without embedded JSON keeps its raw html"""
        page = re.sub(
            r'<script[^>]*data-target="react-app\.embeddedData"[^>]*>.*?</script>',
            '',
            PULL_PAGE,
            flags=re.S,
        )
        assert extract_embedded_data(PULL_PAGE).raw_json not in page
        responses = {
            URL_PULL: page,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            thread, pages = await client.fetch_with_pages(URL_PULL)
        assert [page.kind for page in pages] == ['html', 'html', 'html']
        assert pages[0].content == page
        assert pages[1].content == PULL_MORE
        assert pages[2].content == PULL_MORE_END
        assert thread.title == ''
        assert len(thread.comments) == 13
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
"""

    @pytest.mark.trio
    async def test_issue_without_embedded_json(self):
        """An Issue page without embedded JSON raises IssueParseError"""
        client, _ = self._client(make_handler({URL_ISSUE: '<html><body>plain</body></html>'}))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueParseError):
                await client.fetch_with_pages(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""

    @pytest.mark.trio
    async def test_token_only_goes_to_github(self):
        """The token is sent to github.com and to no other host"""
        requests = []
        client, _ = self._client(make_handler({URL_ISSUE: ISSUE_TIMELINE}, requests))
        client.token = 'ghs_secret'
        assert client._headers(URL_ISSUE) == {
            'Accept': 'text/html,application/xhtml+xml',
            'Authorization': 'Bearer ghs_secret',
        }
        image_url = 'https://user-images.githubusercontent.com/00000000/00000000-shot.png'
        assert client._headers(image_url) == {'Accept': 'text/html,application/xhtml+xml'}
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""
        assert len(thread.comments) == 13
        assert requests[0].headers['authorization'] == 'Bearer ghs_secret'
        assert 'ghs_secret' not in repr(client)
        assert 'ghs_secret' not in repr(thread)

    @pytest.mark.trio
    async def test_redirect_from_issue_to_pull(self):
        """An issue url redirecting to a pull request is parsed as a pull request"""
        requests = []
        responses = {
            URL_ISSUE: lambda: httpx2.Response(302, headers={'Location': '/owner1/repo1/pull/1'}),
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: '/owner1/repo1/pull/1'
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
"""
        assert thread.ref.kind == 'pull'
        assert thread.ref.url == URL_PULL
        assert len(thread.comments) == 13
        assert requests[0].headers['accept'] == 'text/html,application/xhtml+xml'
        assert requests[1].headers['accept'] == 'text/html,application/xhtml+xml'

    @pytest.mark.trio
    async def test_redirect_from_pull_to_issue(self):
        """A pull request url redirecting to an issue is parsed as an issue"""
        responses = {
            URL_PULL: lambda: httpx2.Response(302, headers={'Location': '/owner1/repo1/issues/1'}),
            URL_ISSUE: ISSUE_TIMELINE,
        }
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_PULL)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
WARNING | Request to "{URL_PULL}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_PULL}'
Redirect location: '/owner1/repo1/issues/1'
"""
        assert thread.ref.kind == 'issue'
        assert thread.ref.url == URL_ISSUE
        assert thread.title == 'Title 1'
        assert len(thread.comments) == 13

    @pytest.mark.trio
    async def test_redirect_of_renamed_repository(self):
        """A redirect to a renamed repository updates the reference of the thread"""
        responses = {
            URL_ISSUE: lambda: httpx2.Response(
                302, headers={'Location': 'https://github.com/owner2/repo2/issues/1'}),
            'https://github.com/owner2/repo2/issues/1': ISSUE_TIMELINE,
        }
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: 'https://github.com/owner2/repo2/issues/1'
"""
        assert thread.ref.owner == 'owner2'
        assert thread.ref.repo == 'repo2'
        assert thread.ref.url == 'https://github.com/owner2/repo2/issues/1'

    @pytest.mark.trio
    async def test_not_found(self):
        """A 404 page raises IssueNotFound and is not retried"""
        requests = []
        responses = {URL_ISSUE: lambda: httpx2.Response(404)}
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueNotFound):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 1
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{URL_ISSUE}'
"""

    @pytest.mark.trio
    @pytest.mark.parametrize('status, phrase', [
        (403, "Client error '403 Forbidden'"),
        (500, "Server error '500 Internal Server Error'"),
    ])
    async def test_status_error(self, status, phrase):
        """Any other status is an IssueError and is not retried"""
        requests = []
        responses = {URL_ISSUE: lambda: httpx2.Response(status)}
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueError):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 1
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: {phrase} for url '{URL_ISSUE}'
"""

    @pytest.mark.trio
    async def test_transport_error_is_retried(self, autojump_clock):
        """A transport error retries the request until it succeeds"""
        requests = []

        def handler(request):
            requests.append(request)
            if len(requests) < 3:
                raise httpx2.ReadTimeout('timed out')
            return httpx2.Response(200, content=ISSUE_TIMELINE.encode('utf-8'))

        client, _ = self._client(handler)
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert len(thread.comments) == 13
        assert len(requests) == 3
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): ReadTimeout: timed out
WARNING | Request to "{URL_ISSUE}" failed (attempt 2/3): ReadTimeout: timed out
"""

    @pytest.mark.trio
    async def test_transport_error_exhausts_attempts(self, autojump_clock):
        """A transport error that never recovers raises an IssueError"""
        requests = []

        def handler(request):
            requests.append(request)
            raise httpx2.ReadTimeout('timed out')

        client, _ = self._client(handler)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueError):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 3
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): ReadTimeout: timed out
WARNING | Request to "{URL_ISSUE}" failed (attempt 2/3): ReadTimeout: timed out
WARNING | Request to "{URL_ISSUE}" failed (attempt 3/3): ReadTimeout: timed out
"""

    @pytest.mark.trio
    async def test_redirect_outside_github_is_refused(self):
        """A redirect to another host is refused without being followed"""
        requests = []
        responses = {
            URL_ISSUE: lambda: httpx2.Response(
                302, headers={'Location': 'https://example.com/owner1/repo1/issues/1'}),
        }
        client, _ = self._client(make_handler(responses, requests))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueRedirectError):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 1
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: 'https://example.com/owner1/repo1/issues/1'
"""

    @pytest.mark.trio
    async def test_redirect_with_credentials_is_refused(self):
        """A redirect carrying credentials is refused"""
        responses = {
            URL_ISSUE: lambda: httpx2.Response(
                302, headers={'Location': 'https://user:pass@github.com/owner1/repo1/issues/1'}),
        }
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueRedirectError):
                await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: 'https://user:pass@github.com/owner1/repo1/issues/1'
"""

    @pytest.mark.trio
    async def test_too_many_redirects(self):
        """More redirects than max_redirects are refused"""
        requests = []
        responses = {
            URL_ISSUE: lambda: httpx2.Response(302, headers={'Location': '/owner1/repo1/issues/1'}),
        }
        client = IssueClient(client=make_client(make_handler(responses, requests)), max_redirects=2)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueRedirectError):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 3
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: '/owner1/repo1/issues/1'
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: '/owner1/repo1/issues/1'
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: '/owner1/repo1/issues/1'
"""

    @pytest.mark.trio
    async def test_redirect_without_location(self):
        """A redirect without a Location header is refused"""
        responses = {URL_ISSUE: lambda: httpx2.Response(302)}
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueRedirectError):
                await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
"""

    @pytest.mark.trio
    async def test_final_url_not_an_issue_page(self):
        """A page redirecting to something that is not an issue or pull request is refused"""
        responses = {
            URL_ISSUE: lambda: httpx2.Response(
                302, headers={'Location': 'https://github.com/owner1/repo1'}),
            'https://github.com/owner1/repo1': '<html></html>',
        }
        client, _ = self._client(make_handler(responses))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueRedirectError):
                await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Redirect response '302 Found' for url '{URL_ISSUE}'
Redirect location: 'https://github.com/owner1/repo1'
"""

    @pytest.mark.trio
    async def test_page_too_large(self):
        """A page larger than max_page_bytes raises IssueTooLarge and is not retried"""
        requests = []
        responses = {URL_ISSUE: b'x' * 100}
        client = IssueClient(client=make_client(make_handler(responses, requests)), max_page_bytes=10)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueTooLarge):
                await client.fetch(URL_ISSUE)
        assert len(requests) == 1
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): IssueTooLarge: Issue page is larger than the limit of 10 bytes (content-length 100): "{URL_ISSUE}"
"""

    @pytest.mark.trio
    async def test_page_too_large_by_chunks(self):
        """The size of the body is counted while streaming when no length is declared"""
        class _Chunks(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b'x' * 8
                yield b'x' * 8

        def handler(request):
            return httpx2.Response(200, stream=_Chunks())

        client = IssueClient(client=make_client(handler), max_page_bytes=10)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueTooLarge):
                await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): IssueTooLarge: Issue page is larger than the limit of 10 bytes: "{URL_ISSUE}"
"""

    @pytest.mark.parametrize('kwargs', [
        {'max_page_bytes': 0},
        {'max_page_bytes': True},
        {'max_redirects': -1},
        {'max_timeline_pages': -1},
        {'max_timeline_pages': '3'},
    ])
    def test_invalid_limits(self, kwargs):
        """An invalid limit is refused"""
        with pytest.raises(ValueError):
            IssueClient(**kwargs)

    @pytest.mark.trio
    async def test_context_manager_and_ownership(self):
        """An injected client is left open by aclose, a created client is closed"""
        http = make_client(make_handler({URL_ISSUE: ISSUE_TIMELINE}))
        async with IssueClient(client=http) as client:
            assert client.client is http
            with logger.mock_capture_writer() as capture:
                await client.fetch(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""
        assert not http.client.is_closed
        own = IssueClient()
        await own.aclose()
        await own.aclose()
        assert repr(own).startswith('IssueClient(max_page_bytes=')


class TestIssueClientPullPagination:
    """Tests for the pagination and the completeness of a pull request"""

    @pytest.mark.trio
    async def test_fragments_are_deduplicated(self):
        """A comment read again from another fragment is kept once"""
        requests = []
        duplicate = PULL_MORE.replace(
            'after_cursor=cursor2&amp;before_cursor=cursor3',
            'after_cursor=cursor3&amp;before_cursor=cursor4',
        )
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: duplicate,
            URL_MORE_3: PULL_MORE_END,
        }
        client = IssueClient(client=make_client(make_handler(responses, requests)))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_PULL)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
INFO | Fetch issue page: "{URL_MORE_3}"
"""
        assert len(thread.comments) == 13
        assert len(requests) == 4
        assert thread.incomplete is False

    @pytest.mark.trio
    async def test_timeline_pages_limit(self):
        """The fragments are capped by max_timeline_pages and the thread is incomplete"""
        requests = []
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client = IssueClient(
            client=make_client(make_handler(responses, requests)), max_timeline_pages=0)
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_PULL)
        assert len(thread.comments) == 10
        assert len(requests) == 1
        assert thread.incomplete is True
        assert thread.reason == 'timeline pages limit'
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
WARNING | Issue thread "{URL_PULL}" is incomplete (timeline pages limit): some comments may be missing
"""

    @pytest.mark.trio
    async def test_timeline_pages_limit_after_first_fragment(self):
        """A single fragment is read before the limit stops the loop"""
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
        }
        client = IssueClient(client=make_client(make_handler(responses)), max_timeline_pages=1)
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_PULL)
        assert len(thread.comments) == 13
        assert thread.incomplete is True
        assert thread.reason == 'timeline pages limit'
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
WARNING | Issue thread "{URL_PULL}" is incomplete (timeline pages limit): some comments may be missing
"""


class TestIssueClientIncompleteIssue:
    """Tests for the completeness flags of an Issue"""

    @pytest.mark.trio
    @pytest.mark.parametrize('page, reason, comments', [
        ('issue_timeline_gap', 'timeline gap', 13),
        ('issue_conversation_incomplete', 'budget', 2),
    ])
    async def test_incomplete_logs_warning(self, page, reason, comments):
        """An incomplete Issue logs a warning and marks the thread"""
        html = ISSUE_PAGES[page]
        client = IssueClient(client=make_client(make_handler({URL_ISSUE: html})))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert thread.incomplete is True
        assert thread.reason == reason
        assert len(thread.comments) == comments
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Issue thread "{URL_ISSUE}" is incomplete ({reason}): some comments may be missing
"""

    @pytest.mark.trio
    @pytest.mark.parametrize('page', ['issue_timeline', 'issue_conversation'])
    async def test_complete_logs_only_the_page_fetch(self, page):
        """A complete Issue logs its page fetch and no warning"""
        client = IssueClient(client=make_client(make_handler({URL_ISSUE: ISSUE_PAGES[page]})))
        with logger.mock_capture_writer() as capture:
            thread = await client.fetch(URL_ISSUE)
        assert thread.incomplete is False
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
"""


class TestIssueDownloader:
    """Tests for IssueDownloader over the fixed fixtures"""

    @pytest.mark.trio
    async def test_download_issue_attachments(self, fs, work_dir):
        """The attachments of the body and of the non-bot comments are downloaded"""
        requests = []
        responses = {
            URL_ISSUE: ISSUE_TIMELINE,
            URL_ASSETS: ZIP_ONE,
            IMG_SHOT: PNG_ONE,
            URL_BOT: ZIP_TWO,
        }
        client = make_client(make_handler(responses, requests))
        downloader = IssueDownloader(work_dir, client=client, concurrency=1)
        assert isinstance(downloader, CommentDownloader)
        assert downloader.fetcher.client is downloader.attachments.client
        base = downloader.attachments.work_dir
        with logger.mock_capture_writer() as capture:
            result = await downloader.download_issue(URL_ISSUE)
        assert result == [
            AttachmentFile(
                url=URL_ASSETS,
                file=str(base.joinpath(sha1(URL_ASSETS.encode('utf-8')).hexdigest())),
                sha1=sha1(ZIP_ONE).hexdigest(),
                size=len(ZIP_ONE),
            ),
            AttachmentFile(
                url=IMG_SHOT,
                file=str(base.joinpath(sha1(IMG_SHOT.encode('utf-8')).hexdigest())),
                sha1=sha1(PNG_ONE).hexdigest(),
                size=len(PNG_ONE),
            ),
        ]
        assert atomic_read_bytes(result[0].file) == ZIP_ONE
        assert atomic_read_bytes(result[1].file) == PNG_ONE
        page_file = base.joinpath('owner1_repo1_issue1_1.json')
        assert atomic_read_text(page_file) == extract_embedded_data(ISSUE_TIMELINE).raw_json
        requested = [str(request.url) for request in requests]
        assert set(os.listdir(base)) == {
            'owner1_repo1_issue1_1.json',
            sha1(URL_ASSETS.encode('utf-8')).hexdigest(),
            sha1(IMG_SHOT.encode('utf-8')).hexdigest(),
        }
        assert requested == [URL_ISSUE, URL_ASSETS, IMG_SHOT]
        assert URL_BOT not in requested
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
INFO | Saved issue page data "{URL_ISSUE}" to "{page_file}"
INFO | Downloaded attachment "{URL_ASSETS}" ({len(ZIP_ONE)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{IMG_SHOT}" ({len(PNG_ONE)} bytes) to "{result[1].file}"
"""

    @pytest.mark.trio
    async def test_attachments_download_in_one_nursery(self, fs, work_dir):
        """The attachments of the body and of the comments share one nursery"""
        active = 0
        peak = 0
        attachment_urls = {URL_ASSETS, IMG_SHOT}
        arrived = trio.Event()
        image_done = trio.Event()

        async def handler(request):
            nonlocal active, peak
            url = str(request.url)
            if url == URL_ISSUE:
                return httpx2.Response(200, content=ISSUE_TIMELINE.encode('utf-8'))
            active += 1
            peak = max(peak, active)
            if active == 2:
                arrived.set()
            # Both attachments must be in flight at the same moment
            await arrived.wait()
            if url == URL_ASSETS:
                # The first link is answered after the second one is written,
                # so the log order of the concurrent downloads is deterministic
                await image_done.wait()
            active -= 1
            return httpx2.Response(200, content=ZIP_ONE if url == URL_ASSETS else PNG_ONE)

        downloader = IssueDownloader(work_dir, client=make_client(handler), concurrency=2)
        download = downloader.attachments.download

        async def download_then_signal(url):
            file = await download(url)
            if url == IMG_SHOT:
                image_done.set()
            return file

        downloader.attachments.download = download_then_signal
        with logger.mock_capture_writer() as capture:
            result = await downloader.download_issue(URL_ISSUE)
        assert [item.url for item in result] == [URL_ASSETS, IMG_SHOT]
        assert attachment_urls == {item.url for item in result}
        assert peak == 2
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
INFO | Saved issue page data "{URL_ISSUE}" to "{downloader.attachments.work_dir.joinpath('owner1_repo1_issue1_1.json')}"
INFO | Downloaded attachment "{IMG_SHOT}" ({len(PNG_ONE)} bytes) to "{result[1].file}"
INFO | Downloaded attachment "{URL_ASSETS}" ({len(ZIP_ONE)} bytes) to "{result[0].file}"
"""

    @pytest.mark.trio
    async def test_no_attachment_text(self, fs, work_dir):
        """A thread without any text logs it and downloads nothing"""
        requests = []
        responses = {URL_ISSUE: PLAIN_ISSUE}
        downloader = IssueDownloader(
            work_dir, client=make_client(make_handler(responses, requests)), concurrency=1)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download_issue(URL_ISSUE)
        assert result == []
        base = downloader.attachments.work_dir
        page_file = base.joinpath('owner1_repo1_issue1_1.json')
        assert atomic_read_text(page_file) == extract_embedded_data(PLAIN_ISSUE).raw_json
        assert os.listdir(base) == ['owner1_repo1_issue1_1.json']
        assert [str(request.url) for request in requests] == [URL_ISSUE]
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
INFO | Saved issue page data "{URL_ISSUE}" to "{page_file}"
INFO | No attachment text found in issue thread "{URL_ISSUE}"
"""

    @pytest.mark.trio
    async def test_pull_attachments(self, fs, work_dir):
        """The pull request body, comments and fragments supply the attachment texts"""
        requests = []
        responses = {
            URL_PULL: PULL_PAGE,
            URL_MORE_1: PULL_MORE,
            URL_MORE_2: PULL_MORE_END,
            URL_ASSETS: ZIP_ONE,
            URL_ASSETS2: ZIP_TWO,
            URL_MORE: ZIP_TWO,
            IMG_SHOT: PNG_ONE,
            IMG_SHOT13: PNG_ONE,
            URL_BOT: ZIP_ONE,
        }
        downloader = IssueDownloader(
            work_dir, client=make_client(make_handler(responses, requests)), concurrency=1)
        with logger.mock_capture_writer() as capture:
            result = await downloader.download_issue(URL_PULL)
        base = downloader.attachments.work_dir
        assert [item.url for item in result] == [
            URL_ASSETS, IMG_SHOT, URL_ASSETS2, URL_MORE, IMG_SHOT13,
        ]
        requested = [str(request.url) for request in requests]
        assert URL_CODE_BLOCK not in requested
        assert URL_BOT not in requested
        page_files = [
            base.joinpath('owner1_repo1_pull1_1.json'),
            base.joinpath('owner1_repo1_pull1_2.html'),
            base.joinpath('owner1_repo1_pull1_3.html'),
        ]
        assert atomic_read_text(page_files[0]) == extract_embedded_data(PULL_PAGE).raw_json
        assert atomic_read_text(page_files[1]) == PULL_MORE
        assert atomic_read_text(page_files[2]) == PULL_MORE_END
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_PULL}"
INFO | Fetch issue page: "{URL_MORE_1}"
INFO | Fetch issue page: "{URL_MORE_2}"
INFO | Saved issue page data "{URL_PULL}" to "{page_files[0]}"
INFO | Saved issue page data "{URL_MORE_1}" to "{page_files[1]}"
INFO | Saved issue page data "{URL_MORE_2}" to "{page_files[2]}"
INFO | Downloaded attachment "{URL_ASSETS}" ({len(ZIP_ONE)} bytes) to "{result[0].file}"
INFO | Downloaded attachment "{IMG_SHOT}" ({len(PNG_ONE)} bytes) to "{result[1].file}"
INFO | Downloaded attachment "{URL_ASSETS2}" ({len(ZIP_TWO)} bytes) to "{result[2].file}"
INFO | Downloaded attachment "{URL_MORE}" ({len(ZIP_TWO)} bytes) to "{result[3].file}"
INFO | Downloaded attachment "{IMG_SHOT13}" ({len(PNG_ONE)} bytes) to "{result[4].file}"
"""

    @pytest.mark.trio
    async def test_not_found_page(self, fs, work_dir):
        """A missing page raises IssueNotFound"""
        responses = {URL_ISSUE: lambda: httpx2.Response(404)}
        downloader = IssueDownloader(work_dir, client=make_client(make_handler(responses)))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(IssueNotFound):
                await downloader.download_issue(URL_ISSUE)
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{URL_ISSUE}'
"""

    @pytest.mark.trio
    async def test_injected_client_is_left_open(self, fs, work_dir):
        """An injected client is shared with the fetcher and is not closed"""
        client = make_client(make_handler({URL_ISSUE: ISSUE_TIMELINE}))
        async with IssueDownloader(work_dir, client=client, concurrency=1) as downloader:
            assert downloader.fetcher.client is client
            assert downloader.attachments.client is client
            assert downloader.fetcher._own_client is False
            assert downloader.attachments._own_client is False
            assert repr(downloader) == f'IssueDownloader(work_dir="{downloader.attachments.work_dir}")'
        assert not client.client.is_closed

    @pytest.mark.trio
    async def test_own_client_is_owned_by_the_attachments(self, fs, work_dir):
        """A client created here belongs to the attachments, not to the fetcher"""
        downloader = IssueDownloader(work_dir)
        assert downloader.fetcher.client is downloader.attachments.client
        assert downloader.fetcher._own_client is False
        assert downloader.attachments._own_client is True
        await downloader.aclose()
        await downloader.aclose()
