"""
Tests for alasio.collection.issue.cli.

The requests are served by an httpx2.MockTransport handler over the client
the cli creates, the tests never touch the network. The downloaded files live
on the in-memory filesystem.
"""
from hashlib import sha1

import httpx2
import pytest

from alasio.collection.issue import cli
from alasio.collection.issue.issue_html import extract_embedded_data
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_read_text
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

URL_ISSUE = 'https://github.com/owner1/repo1/issues/1'
URL_ASSETS = 'https://github.com/user-attachments/assets/00000000-0000-0000-0000-000000000001'
ZIP_ONE = b'PK\x03\x04first-archive'
ISSUE_HTML = (
    '<!DOCTYPE html><html><body>'
    '<script type="application/json" data-target="react-app.embeddedData">'
    '{"payload":{"issueViewerRoute":{"data":{"repository":{"issue":{'
    '"title":"Title 1",'
    f'"body":"see <{URL_ASSETS}>",'
    '"timelineItems":{"totalCount":0,"edges":[]}'
    '}}}}}}</script></body></html>'
)


@pytest.fixture
def work_dir(fs):
    """
    The output directory of the cli on the fake filesystem.

    Returns:
        PathStr: Absolute path of the folder, not created yet
    """
    return PathStr.new(fs.root_dir.path).joinpath('out')


def make_client(handler):
    """
    A httpx2 client over a MockTransport handler.

    Args:
        handler (Callable[[httpx2.Request], httpx2.Response]): Handler of the
            requests

    Returns:
        httpx2.AsyncClient: Client the cli creates
    """
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def issue_handler(responses):
    """
    A handler serving the given response per URL.

    Args:
        responses (dict[str, bytes | str]): Body of the 200 response per URL

    Returns:
        Callable[[httpx2.Request], httpx2.Response]: Handler of the requests
    """

    def handler(request):
        body = responses[str(request.url)]
        if isinstance(body, str):
            body = body.encode('utf-8')
        return httpx2.Response(200, content=body)

    return handler


class TestParseArgs:
    """Tests for parse_args"""

    def test_url_and_out(self):
        """The url and the output directory are parsed"""
        args = cli.parse_args([URL_ISSUE, '--out', 'somewhere'])
        assert args.url == URL_ISSUE
        assert args.out == 'somewhere'
        assert args.proxy is None

    def test_proxy(self):
        """The proxy is parsed"""
        args = cli.parse_args([URL_ISSUE, '--out', 'somewhere', '--proxy', 'http://127.0.0.1:7890'])
        assert args.proxy == 'http://127.0.0.1:7890'

    def test_missing_out(self):
        """The output directory is required"""
        with pytest.raises(SystemExit) as exc:
            cli.parse_args([URL_ISSUE])
        assert exc.value.code == 2


class TestMain:
    """Tests for main over the mock client"""

    @pytest.mark.parametrize('proxy', [None, 'http://127.0.0.1:7890'])
    def test_download_issue(self, fs, work_dir, monkeypatch, proxy):
        """The page data and the attachments are downloaded into the output directory"""
        proxies = []

        def create_client(proxy=None):
            proxies.append(proxy)
            return make_client(issue_handler({URL_ISSUE: ISSUE_HTML, URL_ASSETS: ZIP_ONE}))

        monkeypatch.setattr(cli, 'create_client', create_client)
        argv = [URL_ISSUE, '--out', str(work_dir)]
        if proxy is not None:
            argv += ['--proxy', proxy]
        page_file = work_dir.joinpath('owner1_repo1_issue1_1.json')
        attachment_file = work_dir.joinpath(sha1(URL_ASSETS.encode('utf-8')).hexdigest())
        with logger.mock_capture_writer() as capture:
            code = cli.main(argv)
        assert code == 0
        assert proxies == [proxy]
        assert atomic_read_text(page_file) == extract_embedded_data(ISSUE_HTML).raw_json
        assert atomic_read_bytes(attachment_file) == ZIP_ONE
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
INFO | Saved issue page data "{URL_ISSUE}" to "{page_file}"
INFO | Downloaded attachment "{URL_ASSETS}" ({len(ZIP_ONE)} bytes) to "{attachment_file}"
"""

    def test_refused_url(self, fs, work_dir, monkeypatch, capsys):
        """A url outside github.com exits with 1 and an error on stderr"""
        monkeypatch.setattr(cli, 'create_client', lambda proxy=None: make_client(issue_handler({})))
        code = cli.main(['https://gitlab.com/owner1/repo1/issues/1', '--out', str(work_dir)])
        assert code == 1
        assert 'error: Issue URL host is not github.com' in capsys.readouterr().err

    def test_not_found_page(self, fs, work_dir, monkeypatch, capsys):
        """A missing page exits with 1 and an error on stderr"""

        def handler(request):
            return httpx2.Response(404)

        monkeypatch.setattr(cli, 'create_client', lambda proxy=None: make_client(handler))
        with logger.mock_capture_writer() as capture:
            code = cli.main([URL_ISSUE, '--out', str(work_dir)])
        assert code == 1
        assert 'error: Issue page not found (http 404)' in capsys.readouterr().err
        assert capture.concat() == f"""\
INFO | Fetch issue page: "{URL_ISSUE}"
WARNING | Request to "{URL_ISSUE}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{URL_ISSUE}'
"""
