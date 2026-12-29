"""
Tests for PypiFile: download the wheels of a version from a simple index.

The mirrors are in-memory indexes served by an httpx2.MockTransport client, no
socket is bound and no real mirror is requested: the pages and the files are
registered per host, and every request of the fetcher is recorded for the
assertions. The destination folder is the in-memory filesystem of the tests
(alasio.testing.filesystem).
"""
import hashlib
import importlib.metadata
import json
import urllib.parse

import httpx2
import pytest
import trio

from alasio.deploy.httpclient import probe_async
from alasio.deploy.httpclient.probe_mirrors import Mirrors
from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy.pip_download._version import Version
from alasio.deploy.pip_download.pypi_file import PIP_USER_AGENT, PypiFile, WheelHashError, WheelNotFoundError
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import FakeMirrorTable

# the target of the tests, fixed so the selected wheels do not depend on the
# interpreter that runs the tests
PY38_WIN = TargetPython(py_version_info=(3, 8, 10), platforms=['win_amd64'])


class MockIndex:
    """
    An in-memory PyPI simple index, served through a MockTransport handler.

    Every distribution has an index page at `{base}/{dist}/`, served at
    `{base}/{dist}/index.html` too (the file of a static host), and every wheel
    of it is served at `{base}/{dist}/{filename}`; the links of the page are
    absolute unless `relative=True`, and carry the sha256 of the content unless
    the registration says otherwise.

    Attributes:
        base (str): Base url of the index, e.g. 'https://a.example/simple'
        dists (dict[str, list[dict]]): {dist key: [file info]}
        requests (list[tuple[str, str]]): (method, url) of every request, in
            order
        user_agents (list[tuple[str, str]]): (method, user-agent) of every
            request, in order
    """

    def __init__(self, base, files_base=None, relative=False):
        """
        Args:
            base (str): Base url of the index, without the trailing '/'
            files_base (str | None): Base url the page links its files with,
                None for the base of the index (a real mirror may point at a
                files host of its own)
            relative (bool): True to link a wheel by its file name, the shape
                of the pack server page (the file sits in the folder of the
                page); False for the absolute urls of a mirror. Defaults to
                False
        """
        self.base = base.rstrip('/')
        self.files_base = (files_base or base).rstrip('/')
        self.relative = relative
        # {dist key: [file info]}, the file info: filename, content, digest,
        # requires_python, yanked
        self.dists = {}
        # dist keys whose page is a JSON page that does not parse
        self.broken_pages = set()
        # dist keys whose wheel requests are answered with an error status:
        # {dist key: http status code}
        self.file_status = {}
        # (method, url) of every request, for the assertions
        self.requests = []
        # (method, user-agent) of every request, for the assertions
        self.user_agents = []

    def register(self, name, version, tags='py3-none-any', content=None, digest=None,
                 requires_python=None, yanked=None, build=''):
        """
        Register one wheel under the index of its distribution.

        Args:
            name (str): Distribution name as the publisher writes it
            version (str): Version of the wheel
            tags (str): Trailing tags of the filename. Defaults to 'py3-none-any'
            content (bytes | None): Content of the file. Defaults to a content
                generated from the filename
            digest (str | None): sha256 the link declares. Defaults to None,
                the sha256 of the content; pass '' to link the file without a
                fragment
            requires_python (str | None): Value of `data-requires-python`
            yanked (str | None): Reason of `data-yanked`
            build (str): Build tag of the filename, e.g. '2'. Defaults to '',
                a wheel without a build tag

        Returns:
            bytes: Content of the registered wheel
        """
        build = f'-{build}' if build else ''
        filename = f'{name.replace("-", "_")}-{version}{build}-{tags}.whl'
        if content is None:
            content = f'{filename} content'.encode('utf-8')
        if digest is None:
            digest = hashlib.sha256(content).hexdigest()
        self.dists.setdefault(name.lower().replace('_', '-'), []).append({
            'filename': filename,
            'content': content,
            'digest': digest,
            'requires_python': requires_python,
            'yanked': yanked,
        })
        return content

    def break_page(self, name):
        """
        Serve the page of a distribution as a JSON page that does not parse.

        Args:
            name (str): Distribution name, the key of the page
        """
        self.broken_pages.add(name)

    def refuse_files(self, name, status=403):
        """
        Answer every wheel request of a distribution with an HTTP status
        error: the page still lists the wheels, the mirror just rejects the
        files.

        Args:
            name (str): Distribution name, the key of the page
            status (int): HTTP status code of the refusal. Defaults to 403
        """
        self.file_status[name] = status

    def page_url(self, name):
        """
        Returns:
            str: Url of the index page of a distribution
        """
        return f'{self.base}/{name}/'

    def file_url(self, name, filename):
        """
        Returns:
            str: Url of one wheel of a distribution
        """
        return f'{self.files_base}/{name}/{filename}'

    def page(self, name):
        """
        Returns:
            bytes: The index page of a distribution
        """
        anchors = []
        for info in self.dists.get(name, []):
            fragment = f'#sha256={info["digest"]}' if info['digest'] else ''
            if self.relative:
                # the shape of the pack server page: the file sits in the
                # folder of the page
                href = info['filename']
            else:
                # the links of a mirror that serves the files from a host of
                # its own
                href = self.file_url(name, info['filename'])
            attrs = f' href="{href}{fragment}"'
            if info['requires_python'] is not None:
                attrs += f' data-requires-python="{info["requires_python"]}"'
            if info['yanked'] is not None:
                attrs += f' data-yanked="{info["yanked"]}"'
            anchors.append(f'<a{attrs}>{info["filename"]}</a>')
        return f'<html><body>{"".join(anchors)}</body></html>'.encode('utf-8')

    def handler(self, request):
        """
        Serve one request of the fetcher.

        Args:
            request (httpx2.Request): The request

        Returns:
            httpx2.Response: The page or the file, a 404 for an unknown path
        """
        url = str(request.url)
        self.requests.append((request.method, url))
        self.user_agents.append((request.method, request.headers.get('user-agent')))
        path = urllib.parse.urlsplit(url).path
        for prefix in (self.base, self.files_base):
            prefix = urllib.parse.urlsplit(prefix).path.rstrip('/') + '/'
            if path.startswith(prefix):
                break
        else:
            return httpx2.Response(404)
        rest = path[len(prefix):]
        name, sep, filename = rest.partition('/')
        if not sep:
            return httpx2.Response(404)
        if not filename or filename == 'index.html':
            # the index page of the distribution, as a folder or as the file a
            # static host serves, 404 when the mirror has no index of it
            if name not in self.dists:
                return httpx2.Response(404)
            if name in self.broken_pages:
                return httpx2.Response(
                    200, content=b'{"files": [',
                    headers={'content-type': 'application/vnd.pypi.simple.v1+json'})
            return httpx2.Response(200, content=self.page(name))
        for info in self.dists.get(name, []):
            if info['filename'] == filename:
                status = self.file_status.get(name)
                if status is not None:
                    return httpx2.Response(status)
                return httpx2.Response(200, content=info['content'])
        return httpx2.Response(404)

    def file_requests(self):
        """
        Returns:
            list[str]: Urls of the wheel requests, in order
        """
        return [url for method, url in self.requests if url.endswith('.whl')]

    def page_requests(self):
        """
        Returns:
            list[str]: Urls of the index page requests, in order
        """
        return [url for method, url in self.requests if url.endswith('/')]


def make_client(*indexes):
    """
    A client serving several mock indexes, selected by host.

    Args:
        *indexes (MockIndex): The indexes to serve

    Returns:
        httpx2.AsyncClient: The client to inject into PypiFile
    """
    hosts = {urllib.parse.urlsplit(index.base).netloc: index for index in indexes}

    def handler(request):
        host = urllib.parse.urlsplit(str(request.url)).netloc
        return hosts[host].handler(request)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


@pytest.fixture
def record_table():
    """
    The in-memory record table of the probe, restored after the test.
    """
    original = PypiFile.RECORD_TABLE
    PypiFile.RECORD_TABLE = FakeMirrorTable()
    yield PypiFile.RECORD_TABLE
    PypiFile.RECORD_TABLE = original


@pytest.fixture
def dest(fs):
    """
    Folder of the downloads of the tests, in the fake filesystem.

    Returns:
        PathStr: The folder, it does not exist yet
    """
    return PathStr.new(fs.root_dir.path).joinpath('wheels')


@pytest.fixture
def index():
    """
    The single mirror of the tests.

    Returns:
        MockIndex:
    """
    return MockIndex('https://a.example/simple')


def make_pypi(index, dest, mode_target=PY38_WIN):
    """
    A fetcher of one mock index.

    Returns:
        PypiFile: The fetcher, its client is the mock transport
    """
    return PypiFile(index.base, dest, client=make_client(index), target=mode_target)


@pytest.fixture(autouse=True)
def fake_clock(monkeypatch):
    """
    Freeze the clock the probes measure their candidates with.

    A probe logs the measured time of the winning candidate ('Mirror "a"
    responded in 0ms'): the time of the machine differs on every run and is
    not assertable, the frozen one is always 0ms. No test of this module
    depends on a real duration, the probes of the mock indexes answer in
    memory.

    Args:
        monkeypatch (MonkeyPatch): The monkeypatch fixture of pytest
    """
    monkeypatch.setattr(probe_async, 'perf_counter', lambda: 0.0)


class TestDownload:
    """The files of a mode are downloaded to the destination folder."""

    @pytest.mark.trio
    async def test_current(self, index, dest):
        """The most preferred wheel is downloaded: one interpreter installs one
        wheel of a version, so the pure fallback is not transferred."""
        index.register('numpy', '2.1.0', tags='cp312-cp312-win_amd64')
        index.register('numpy', '2.1.0', tags='cp38-cp38-win_amd64')
        index.register('numpy', '2.1.0', tags='py3-none-any')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('NumPy', '2.1.0', 'current')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/numpy/"
INFO | Download wheel: "https://a.example/simple/numpy/numpy-2.1.0-cp38-cp38-win_amd64.whl" -> "{dest}/numpy-2.1.0-cp38-cp38-win_amd64.whl"
"""
        assert [str(file) for file in files] == [
            str(dest.joinpath('numpy-2.1.0-cp38-cp38-win_amd64.whl')),
        ]
        assert all(isinstance(file, str) for file in files)
        assert dest.joinpath('numpy-2.1.0-cp38-cp38-win_amd64.whl').atomic_read_bytes() == \
            b'numpy-2.1.0-cp38-cp38-win_amd64.whl content'
        assert index.requests == [
            ('GET', index.page_url('numpy')),
            ('GET', index.file_url('numpy', 'numpy-2.1.0-cp38-cp38-win_amd64.whl')),
        ]

    @pytest.mark.trio
    async def test_current_the_running_interpreter(self, index, dest):
        """The download target is the running interpreter: it installs one wheel,
        so the second compatible wheel is not transferred."""
        index.register('numpy', '2.1.0', tags='py3-none-any')
        index.register('numpy', '2.1.0', tags='py2.py3-none-any')
        pypi = PypiFile(index.base, dest, client=make_client(index))
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('numpy', '2.1.0', 'current')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/numpy/"
INFO | Download wheel: "https://a.example/simple/numpy/numpy-2.1.0-py2.py3-none-any.whl" -> "{dest}/numpy-2.1.0-py2.py3-none-any.whl"
"""
        assert [file.name for file in files] == ['numpy-2.1.0-py2.py3-none-any.whl']
        assert index.file_requests() == [
            index.file_url('numpy', 'numpy-2.1.0-py2.py3-none-any.whl')]

    @pytest.mark.trio
    async def test_current_the_greatest_build_tag(self, index, dest):
        """Of two wheels of one tag, the greater build number is the one
        downloaded, the rule of PEP 427."""
        index.register('foo', '1.0', tags='cp38-cp38-win_amd64', build='1')
        index.register('foo', '1.0', tags='cp38-cp38-win_amd64', build='2')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('foo', '1.0', 'current')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/foo/"
INFO | Download wheel: "https://a.example/simple/foo/foo-1.0-2-cp38-cp38-win_amd64.whl" -> "{dest}/foo-1.0-2-cp38-cp38-win_amd64.whl"
"""
        assert [file.name for file in files] == ['foo-1.0-2-cp38-cp38-win_amd64.whl']
        assert index.file_requests() == [
            index.file_url('foo', 'foo-1.0-2-cp38-cp38-win_amd64.whl')]

    @pytest.mark.trio
    async def test_current_the_compiled_wheel_of_a_complex_page(self, index, dest):
        """A page of one version for many interpreters and platforms: the one
        wheel the target installs is transferred, the compiled wheel of its
        greatest build tag, and no fallback of the version is."""
        page = (
            ('cp312-cp312-win_amd64', ''),
            ('cp38-cp38-win_amd64', ''),
            ('cp38-cp38-win_amd64', '2'),
            ('cp38-abi3-win_amd64', ''),
            ('cp37-abi3-win_amd64', ''),
            ('cp36-abi3-win_amd64', ''),
            ('cp38-none-win_amd64', ''),
            ('cp38-cp38-manylinux_2_17_x86_64', ''),
            ('py3-none-any', ''),
            ('py2.py3-none-any', ''),
        )
        for tags, build in page:
            index.register('foo', '1.0', tags=tags, build=build)
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('foo', '1.0', 'current')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/foo/"
INFO | Download wheel: "https://a.example/simple/foo/foo-1.0-2-cp38-cp38-win_amd64.whl" -> "{dest}/foo-1.0-2-cp38-cp38-win_amd64.whl"
"""
        assert [file.name for file in files] == ['foo-1.0-2-cp38-cp38-win_amd64.whl']
        assert index.file_requests() == [
            index.file_url('foo', 'foo-1.0-2-cp38-cp38-win_amd64.whl')]
        # the wheels of the page the target does not install never land
        assert not dest.joinpath('foo-1.0-py3-none-any.whl').exists()
        assert not dest.joinpath('foo-1.0-cp38-abi3-win_amd64.whl').exists()

    @pytest.mark.trio
    async def test_py3_any(self, index, dest):
        """Only the pure python wheels of python 3 are downloaded."""
        index.register('httpx', '0.28.1', tags='py3-none-any')
        index.register('httpx', '0.28.1', tags='cp38-cp38-win_amd64')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert [file.name for file in files] == ['httpx-0.28.1-py3-none-any.whl']
        assert index.file_requests() == [
            index.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')]

    @pytest.mark.trio
    async def test_all(self, index, dest):
        """Every wheel of the version is downloaded."""
        index.register('numpy', '2.1.0', tags='cp312-cp312-win_amd64')
        index.register('numpy', '2.1.0', tags='cp38-cp38-win_amd64')
        index.register('numpy', '2.1.0', tags='py3-none-any')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('numpy', '2.1.0', 'all')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/numpy/"
INFO | Download wheel: "https://a.example/simple/numpy/numpy-2.1.0-cp312-cp312-win_amd64.whl" -> "{dest}/numpy-2.1.0-cp312-cp312-win_amd64.whl"
INFO | Download wheel: "https://a.example/simple/numpy/numpy-2.1.0-cp38-cp38-win_amd64.whl" -> "{dest}/numpy-2.1.0-cp38-cp38-win_amd64.whl"
INFO | Download wheel: "https://a.example/simple/numpy/numpy-2.1.0-py3-none-any.whl" -> "{dest}/numpy-2.1.0-py3-none-any.whl"
"""
        assert [file.name for file in files] == [
            'numpy-2.1.0-cp312-cp312-win_amd64.whl',
            'numpy-2.1.0-cp38-cp38-win_amd64.whl',
            'numpy-2.1.0-py3-none-any.whl',
        ]

    @pytest.mark.trio
    async def test_dest_created(self, index, dest):
        """The destination folder is created when it does not exist."""
        index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        assert not dest.exists()
        with logger.mock_capture_writer() as capture:
            await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert dest.isdir()

    @pytest.mark.trio
    async def test_invalid_mode(self, index, dest):
        """An unknown mode fails before any request."""
        pypi = make_pypi(index, dest)
        with pytest.raises(ValueError) as e:
            await pypi.download('httpx', '0.28.1', 'everything')
        assert str(e.value) == (
            "Invalid download mode: 'everything', expected one of ('current', 'py3-any', 'all')")
        assert index.requests == []


class TestUserAgent:
    """Every request of the pip download layer presents itself as pip."""

    @pytest.mark.trio
    async def test_every_request_of_a_download_presents_as_pip(self, record_table, dest):
        """The probe, the index page and the wheel present themselves as pip:
        a mirror that rejects uncommon clients serves a package manager."""
        first = MockIndex('https://a.example/simple')
        second = MockIndex('https://b.example/simple')
        first.register('httpx', '0.28.1')
        second.register('httpx', '0.28.1')
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | [Mirror `pypi`] a
"""
        assert first.user_agents == [
            ('HEAD', PIP_USER_AGENT),
            ('GET', PIP_USER_AGENT),
            ('GET', PIP_USER_AGENT),
        ]
        assert second.user_agents == []
        assert PIP_USER_AGENT.startswith('pip/')

    def test_pip_user_agent_is_not_older_than_the_current_pip(self):
        """The hard-coded pip User-Agent is refreshed once the pip of the
        environment is newer: the pip bundled with the running Python (the
        version the CI matrix changes bring: Python patch releases come often,
        the pip they bundle does not) and the pip installed in the
        environment, when there is one, are the versions the User-Agent must
        not be older than. A newer pip fails here so the constant is updated
        instead of drifting silently; a newer User-Agent than the environment
        passes without doing anything."""
        head, sep, payload = PIP_USER_AGENT.partition(' ')
        assert sep == ' '
        name, slash, pip_text = head.partition('/')
        assert (name, slash) == ('pip', '/')
        data = json.loads(payload)
        assert data['installer'] == {'name': 'pip', 'version': pip_text}
        assert data['implementation']['version'] == data['python']

        ua_pip = Version(pip_text)
        # the pip bundled with the running Python: the interpreter of a CI
        # matrix cell has it (ensurepip lives in the stdlib shared by every
        # venv), the uv venv of the test job installs no pip of its own
        try:
            import ensurepip
        except ImportError:
            pass
        else:
            bundled = Version(ensurepip.version())
            assert bundled <= ua_pip, (
                f'PIP_USER_AGENT describes pip {ua_pip}, older than the pip '
                f'{bundled} bundled with the running Python: update '
                f'PIP_USER_AGENT from the pip User-Agent of that pip')
        # the pip installed in the environment (a dev env, or a runner that
        # ships one) is checked too when present
        try:
            installed_text = importlib.metadata.version('pip')
        except importlib.metadata.PackageNotFoundError:
            pass
        else:
            installed = Version(installed_text)
            assert installed <= ua_pip, (
                f'PIP_USER_AGENT describes pip {ua_pip}, older than the '
                f'installed pip {installed}: update PIP_USER_AGENT from the '
                f'pip User-Agent of that pip')

    @pytest.mark.trio
    async def test_get_bytes_presents_as_pip(self, index, dest):
        """A file read into memory (the metadata transfer) presents itself as
        pip too."""
        content = index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        digest = hashlib.sha256(content).hexdigest()
        url = f'{index.file_url("httpx", "httpx-0.28.1-py3-none-any.whl")}#sha256={digest}'
        assert await pypi.get_bytes(url) == content
        assert index.user_agents == [('GET', PIP_USER_AGENT)]


class TestLocalFiles:
    """The files of an earlier run are reused, TOFU included."""

    @pytest.mark.trio
    async def test_valid_file_skipped(self, index, dest):
        """A file that matches the hash of its link is not downloaded again."""
        content = index.register('httpx', '0.28.1')
        dest.makedirs()
        dest.joinpath('httpx-0.28.1-py3-none-any.whl').atomic_write(content)
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Wheel exists, skipped: "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert [file.name for file in files] == ['httpx-0.28.1-py3-none-any.whl']
        assert index.file_requests() == []

    @pytest.mark.trio
    async def test_wrong_file_downloaded(self, index, dest):
        """A file that does not match the hash of its link is downloaded again."""
        content = index.register('httpx', '0.28.1')
        dest.makedirs()
        file = dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        file.atomic_write(b'old content')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert file.atomic_read_bytes() == content
        assert index.file_requests() == [index.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')]

    @pytest.mark.trio
    async def test_no_hash_trusts_local_file(self, index, dest):
        """A link without a hash has nothing to check: the local file is the
        authority (TOFU)."""
        index.register('httpx', '0.28.1', digest='', content=b'served content')
        dest.makedirs()
        file = dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        file.atomic_write(b'local content')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Wheel exists, skipped: "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert file.atomic_read_bytes() == b'local content'
        assert index.file_requests() == []


class TestHashCheck:
    """The downloaded bytes are checked against the hash of the link."""

    @pytest.mark.trio
    async def test_mismatch(self, index, dest):
        """A file that does not match the hash is not written."""
        index.register('httpx', '0.28.1', digest='b' * 64)
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelHashError) as e:
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
WARNING | Request to "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" failed (attempt 1/3): WheelHashError: Hash of "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" does not match the index: {hashlib.sha256(b'httpx-0.28.1-py3-none-any.whl content').hexdigest()} != {'b' * 64}
"""
        assert str(e.value) == (
            f'Hash of "{index.file_url("httpx", "httpx-0.28.1-py3-none-any.whl")}" '
            f'does not match the index: '
            f'{hashlib.sha256(b"httpx-0.28.1-py3-none-any.whl content").hexdigest()} != {"b" * 64}')
        assert not dest.joinpath('httpx-0.28.1-py3-none-any.whl').exists()
        assert list(dest.iter_entry()) == []


class TestMirrors:
    """The mirror selection and the retry of a failed wheel on another one."""

    @pytest.fixture
    def two_mirrors(self):
        """
        Returns:
            tuple[MockIndex, MockIndex]: Two indexes of the same distribution
        """
        return (
            MockIndex('https://a.example/simple'),
            MockIndex('https://b.example/simple'),
        )

    @pytest.mark.trio
    async def test_page_is_head_probed(self, record_table, two_mirrors, dest):
        """The page is probed with a HEAD and fetched once on the winner: the
        page of a big distribution is not transferred by the probe."""
        first, second = two_mirrors
        first.register('httpx', '0.28.1')
        second.register('httpx', '0.28.1')
        pypi = PypiFile(
            {'cn': {'a': first.base, 'b': second.base}}, dest,
            client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | [Mirror `pypi`] a
"""
        assert [file.name for file in files] == ['httpx-0.28.1-py3-none-any.whl']
        assert first.requests == [
            ('HEAD', first.page_url('httpx')),
            ('GET', first.page_url('httpx')),
            ('GET', first.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        assert second.requests == []
        assert record_table.selects >= 1

    @pytest.mark.trio
    async def test_wheel_from_the_page_url(self, record_table, two_mirrors, dest):
        """A wheel whose hash does not match fails without a second host: the
        file is fetched from the url of its page, no other mirror serves it."""
        first, second = two_mirrors
        first.register('httpx', '0.28.1', content=b'corrupted', digest='c' * 64)
        second.register('httpx', '0.28.1', content=b'good content')
        pypi = PypiFile(
            {'cn': {'a': first.base, 'b': second.base}}, dest,
            client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelHashError):
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
WARNING | Request to "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" failed (attempt 1/3): WheelHashError: Hash of "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" does not match the index: {hashlib.sha256(b'corrupted').hexdigest()} != {'c' * 64}
"""
        assert not dest.joinpath('httpx-0.28.1-py3-none-any.whl').exists()
        assert first.file_requests() == [
            first.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')]
        # the second page is never read: the file of the first page is the
        # answer, only a page that does not parse is worth another mirror
        assert second.page_requests() == []
        assert second.file_requests() == []

    @pytest.mark.trio
    async def test_broken_page_falls_back_to_another_mirror(self, record_table, two_mirrors, dest):
        """A page that does not parse is a failure of the mirror: the mirror is
        left out and the fallback runs the download on another candidate."""
        first, second = two_mirrors
        first.register('httpx', '0.28.1')
        first.break_page('httpx')
        content = second.register('httpx', '0.28.1')
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        # the record serves 'a' without a probe: the failure of the page is
        # answered by the fallback, which tries the remaining candidates
        record_table.seed(
            scene=PypiFile.SCENE, name='', digest=Mirrors.from_input(mirrors).digest, result='a')
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Mirror "a" is not usable: WheelNotFoundError: The index page of "https://a.example/simple/httpx/" does not parse: Expecting value: line 1 column 12 (char 11)
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        # the recorded mirror is asked once, the file of its page never
        assert first.requests == [('GET', first.page_url('httpx'))]
        # the fallback candidate is probed with a HEAD, then its page is
        # fetched once
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
            ('GET', second.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        # the fallback mirror served the request and is committed: the record
        # names it
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'

    @pytest.mark.trio
    async def test_first_request_falls_back_to_another_mirror(self, record_table, two_mirrors, dest):
        """No record yet: the probe of the page selects a mirror, and a page of
        it without the version leaves it out of the path and falls back."""
        first, second = two_mirrors
        # the index of a is behind: it only lists the previous version
        first.register('httpx', '0.28.0')
        content = second.register('httpx', '0.28.1')
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Mirror "a" is not usable: WheelNotFoundError: No wheel of "httpx==0.28.1" in the index
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        # a wins the probe of the page (a HEAD), its page has no such version
        assert first.requests == [
            ('HEAD', first.page_url('httpx')),
            ('GET', first.page_url('httpx')),
        ]
        # the fallback tries b, which serves the wheel
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
            ('GET', second.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        # the selection failed its work and the fallback served the request:
        # the mirror that served is committed to the record
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'

    @pytest.mark.trio
    async def test_missing_wheel_falls_back_to_another_mirror(
            self, record_table, two_mirrors, dest):
        """A page without a wheel of the version is a failure of the mirror:
        the download continues on a mirror whose page has it."""
        first, second = two_mirrors
        # the index of a is behind: it only lists the previous version
        first.register('httpx', '0.28.0')
        content = second.register('httpx', '0.28.1')
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        record_table.seed(
            scene=PypiFile.SCENE, name='', digest=Mirrors.from_input(mirrors).digest, result='a')
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Mirror "a" is not usable: WheelNotFoundError: No wheel of "httpx==0.28.1" in the index
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        # the recorded mirror serves its page once and has no file to give
        assert first.requests == [('GET', first.page_url('httpx'))]
        # the fallback tries b, whose page is fetched once and serves the wheel
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
            ('GET', second.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        # the fallback mirror served the request and is committed: the record
        # names it
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'

    @pytest.mark.trio
    async def test_every_page_without_the_wheel(self, record_table, two_mirrors, dest):
        """No mirror has the version: the failure that triggered the fallback is
        the answer, and the failed pages are the only requests made."""
        first, second = two_mirrors
        first.register('httpx', '0.28.0')
        second.register('httpx', '0.28.0')
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        record_table.seed(
            scene=PypiFile.SCENE, name='', digest=Mirrors.from_input(mirrors).digest, result='a')
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelNotFoundError) as e:
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == """\
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Mirror "a" is not usable: WheelNotFoundError: No wheel of "httpx==0.28.1" in the index
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
WARNING | Mirror "b" is not usable: WheelNotFoundError: No wheel of "httpx==0.28.1" in the index
ERROR | Failed to fetch `pypi` for "/httpx/": no mirror is usable
"""
        assert str(e.value) == 'No wheel of "httpx==0.28.1" in the index'
        assert first.file_requests() == []
        assert second.file_requests() == []
        # one attempt per mirror, no wheel is downloaded
        assert first.requests == [('GET', first.page_url('httpx'))]
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
        ]
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'a'

    @pytest.mark.trio
    @pytest.mark.parametrize('status', [403, 404])
    async def test_wheel_status_error_falls_back_to_another_mirror(
            self, record_table, two_mirrors, dest, status):
        """A wheel download rejected with an HTTP status error is a failure of
        the mirror: the mirror is left out, the next candidate serves the page
        and the wheel. The mirror that serves the path is committed."""
        first, second = two_mirrors
        content = first.register('httpx', '0.28.1')
        first.refuse_files('httpx', status)
        second.register('httpx', '0.28.1', content=content)
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        record_table.seed(
            scene=PypiFile.SCENE, name='', digest=Mirrors.from_input(mirrors).digest, result='a')
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        reason = f"Client error '{status} Forbidden'" if status == 403 else "Client error '404 Not Found'"
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
WARNING | Request to "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" failed (attempt 1/3): HTTPStatusError: {reason} for url 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'
WARNING | Mirror "a" is not usable: HTTPStatusError: {reason} for url 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        # the recorded mirror serves its page and the wheel of it is refused
        assert first.requests == [
            ('GET', first.page_url('httpx')),
            ('GET', first.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        # the fallback tries b: its page and wheel are fetched
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
            ('GET', second.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'

    @pytest.mark.trio
    async def test_no_record_wheel_status_error_falls_back_to_another_mirror(
            self, record_table, two_mirrors, dest):
        """The probe of the first request selects a mirror, and a wheel
        download of it rejected with an HTTP status leaves it out of the path
        and falls back to the other candidates."""
        first, second = two_mirrors
        content = first.register('httpx', '0.28.1')
        first.refuse_files('httpx', 403)
        second.register('httpx', '0.28.1', content=content)
        mirrors = {'cn': {'a': first.base, 'b': second.base}}
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
WARNING | Request to "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" failed (attempt 1/3): HTTPStatusError: Client error '403 Forbidden' for url 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'
WARNING | Mirror "a" is not usable: HTTPStatusError: Client error '403 Forbidden' for url 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'

    @pytest.mark.trio
    async def test_fallback_serves_from_another_group(self, record_table, dest):
        """The recorded mirror of the first group does not have the version:
        the fallback leaves it out and the chain of the second group serves
        the path."""
        first = MockIndex('https://a.example/simple')
        second = MockIndex('https://b.example/simple')
        first.register('httpx', '0.28.0')
        content = second.register('httpx', '0.28.1')
        mirrors = {'cn': {'a': first.base}, 'global': {'b': second.base}}
        record_table.seed(
            scene=PypiFile.SCENE, name='', digest=Mirrors.from_input(mirrors).digest, result='a')
        pypi = PypiFile(mirrors, dest, client=make_client(first, second), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Mirror "a" is not usable: WheelNotFoundError: No wheel of "httpx==0.28.1" in the index
INFO | Probing `pypi` for "/httpx/" without "a": b
INFO | Mirror "b" responded in 0ms
INFO | Download index page: "https://b.example/simple/httpx/"
INFO | Download wheel: "https://b.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | Mirror "b" served "/httpx/"
INFO | [Mirror `pypi`] b
"""
        assert len(files) == 1
        assert files[0].atomic_read_bytes() == content
        # the recorded mirror serves its page once and has no such version
        assert first.requests == [('GET', first.page_url('httpx'))]
        # the fallback tries the mirror of the other group, its page is
        # fetched once and serves the wheel
        assert second.requests == [
            ('HEAD', second.page_url('httpx')),
            ('GET', second.page_url('httpx')),
            ('GET', second.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')),
        ]
        # the fallback mirror served the request and is committed: the record
        # names it
        assert record_table.select_one(scene=PypiFile.SCENE, name='').result == 'b'


class TestPublicApi:
    """The paths of the fetcher: get_package_index() and get_wheel()."""

    @pytest.mark.trio
    async def test_get_package_index(self, index, dest):
        """The page is requested once and returned with its links and its body."""
        index.register('httpx', '0.28.0')
        index.register('httpx', '0.28.1', requires_python='>=3.8')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            page = await pypi.get_package_index('HTTPX')
        assert capture.concat() == f"""\
INFO | Download index page: "{index.page_url('httpx')}"
"""
        assert [link.filename for link in page.links] == [
            'httpx-0.28.0-py3-none-any.whl',
            'httpx-0.28.1-py3-none-any.whl',
        ]
        assert page.links[1].requires_python == '>=3.8'
        # the body is the one the mirror served, the url is the base of the
        # relative links of the page: the caller that snapshots the page
        # does not request it again
        assert page.body == index.page('httpx')
        assert page.url == index.page_url('httpx')
        assert index.page_requests() == [index.page_url('httpx')]

    @pytest.mark.trio
    async def test_get_wheel(self, index, dest):
        """A wheel is downloaded by the url of its link, the hash of the
        fragment is the check, and the digests of the bytes are returned."""
        content = index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        digest = hashlib.sha256(content).hexdigest()
        url = f'{index.file_url("httpx", "httpx-0.28.1-py3-none-any.whl")}' \
              f'#sha256={digest}'
        with logger.mock_capture_writer() as capture:
            info = await pypi.get_wheel(url)
        assert capture.concat() == f"""\
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert info.file == dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        assert info.file.atomic_read_bytes() == content
        # the digest is the one computed while the bytes were downloaded
        assert info.hashes == {'sha256': digest}
        # the fragment is not part of the request, and the transfer is not
        # probed: the file is served by the host of its url, not by a mirror
        assert index.requests == [
            ('GET', index.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl'))]

    @pytest.mark.trio
    async def test_hashes_of_a_link_with_another_hash(self, index, dest):
        """A link that carries no sha256: both digests come from the one read."""
        content = index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        md5 = hashlib.md5(content).hexdigest()
        url = f'{index.file_url("httpx", "httpx-0.28.1-py3-none-any.whl")}#md5={md5}'
        with logger.mock_capture_writer() as capture:
            info = await pypi.get_wheel(url)
        assert capture.concat() == f"""\
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        # the hash of the link is the check, the sha256 is what a publisher
        # needs: neither costs a second read of the bytes
        assert info.hashes == {
            'sha256': hashlib.sha256(content).hexdigest(),
            'md5': md5,
        }

    @pytest.mark.trio
    async def test_get_wheel_of_a_files_host(self, dest):
        """The url of a link is used as it is: the page may point at a files
        host that is not the mirror."""
        files = MockIndex('https://files.example/packages')
        content = files.register('httpx', '0.28.1')
        mirror = MockIndex('https://mirror.example/simple', files_base=files.base)
        mirror.register('httpx', '0.28.1')
        pypi = PypiFile(mirror.base, dest, client=make_client(mirror, files), target=PY38_WIN)
        with logger.mock_capture_writer() as capture:
            link = (await pypi.get_package_index('httpx')).links[0]
            info = await pypi.get_wheel(link.url)
        assert capture.concat() == f"""\
INFO | Download index page: "{mirror.page_url('httpx')}"
INFO | Download wheel: "https://files.example/packages/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert link.url.startswith(f'{files.base}/httpx/')
        assert info.file.atomic_read_bytes() == content
        assert mirror.file_requests() == []
        assert files.file_requests() == [
            files.file_url('httpx', 'httpx-0.28.1-py3-none-any.whl')]

    @pytest.mark.trio
    async def test_get_wheel_of_a_local_file(self, index, dest):
        """A wheel that is already there is not requested again."""
        content = index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        digest = hashlib.sha256(content).hexdigest()
        url = f'{index.file_url("httpx", "httpx-0.28.1-py3-none-any.whl")}' \
              f'#sha256={digest}'
        dest.makedirs()
        file = dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        file.atomic_write(content)
        with logger.mock_capture_writer() as capture:
            info = await pypi.get_wheel(url)
        assert info.file == file
        # the digest of the local file is computed by the check it passed
        assert info.hashes == {'sha256': digest}
        assert index.requests == []
        assert capture.concat() == f'INFO | Wheel exists, skipped: "{file}"\n'


class TestHtmlPage:
    """The page of a static host that serves it as a file (html=True)."""

    @pytest.mark.trio
    async def test_get_package_index(self, index, dest):
        """html=True requests {dist}/index.html instead of the folder."""
        index.register('httpx', '0.28.0')
        index.register('httpx', '0.28.1', requires_python='>=3.8')
        pypi = PypiFile(index.base, dest, client=make_client(index), html=True)
        page_url = f'{index.base}/httpx/index.html'
        with logger.mock_capture_writer() as capture:
            page = await pypi.get_package_index('HTTPX')
        assert capture.concat() == f"""\
INFO | Download index page: "{page_url}"
"""
        assert [link.filename for link in page.links] == [
            'httpx-0.28.0-py3-none-any.whl',
            'httpx-0.28.1-py3-none-any.whl',
        ]
        assert page.url == page_url
        assert page.body == index.page('httpx')
        assert index.requests == [('GET', page_url)]

    @pytest.mark.trio
    async def test_download_of_relative_links(self, dest):
        """The page of the pack server links its wheels by their file name: the
        links resolve in the folder of index.html."""
        index = MockIndex('https://a.example/simple', relative=True)
        content = index.register('httpx', '0.28.1')
        pypi = PypiFile(index.base, dest, client=make_client(index), html=True)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "https://a.example/simple/httpx/index.html"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
"""
        assert [file.name for file in files] == ['httpx-0.28.1-py3-none-any.whl']
        assert files[0].atomic_read_bytes() == content
        assert index.requests == [
            ('GET', 'https://a.example/simple/httpx/index.html'),
            ('GET', 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'),
        ]

    @pytest.mark.trio
    async def test_probe_path(self, record_table, dest):
        """The probed path is the page file, not the folder: a static host may
        answer neither the folder nor its redirect."""
        first = MockIndex('https://a.example/simple', relative=True)
        second = MockIndex('https://b.example/simple', relative=True)
        first.register('httpx', '0.28.1')
        second.register('httpx', '0.28.1')
        pypi = PypiFile(
            {'cn': {'a': first.base, 'b': second.base}}, dest,
            client=make_client(first, second), target=PY38_WIN, html=True)
        with logger.mock_capture_writer() as capture:
            files = await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Probing `pypi` for "/httpx/index.html": a, b
INFO | Mirror "a" responded in 0ms
INFO | Download index page: "https://a.example/simple/httpx/index.html"
INFO | Download wheel: "https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl" -> "{dest}/httpx-0.28.1-py3-none-any.whl"
INFO | [Mirror `pypi`] a
"""
        assert [file.name for file in files] == ['httpx-0.28.1-py3-none-any.whl']
        assert first.requests == [
            ('HEAD', 'https://a.example/simple/httpx/index.html'),
            ('GET', 'https://a.example/simple/httpx/index.html'),
            ('GET', 'https://a.example/simple/httpx/httpx-0.28.1-py3-none-any.whl'),
        ]
        assert second.requests == []


class TestIndexErrors:
    """The failures of the index of a mirror."""

    @pytest.mark.trio
    async def test_no_version(self, index, dest):
        """A page without the version fails with the mode in the message."""
        index.register('httpx', '0.28.0')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelNotFoundError) as e:
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "{index.page_url('httpx')}"
"""
        assert str(e.value) == 'No wheel of "httpx==0.28.1" in the index'

    @pytest.mark.trio
    async def test_no_mode_match(self, index, dest):
        """A version without a wheel of the mode fails with the files it has."""
        index.register('httpx', '0.28.1', tags='cp38-cp38-win_amd64')
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelNotFoundError) as e:
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == f"""\
INFO | Download index page: "{index.page_url('httpx')}"
"""
        assert str(e.value) == (
            'No wheel of "httpx==0.28.1" matches "py3-any", the version has: '
            'httpx-0.28.1-cp38-cp38-win_amd64.whl')

    @pytest.mark.trio
    async def test_missing_index(self, index, dest):
        """A 404 of the index page is the answer of the mirror."""
        pypi = make_pypi(index, dest)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.HTTPStatusError):
                await pypi.download('httpx', '0.28.1', 'py3-any')
        assert capture.concat() == """\
INFO | Download index page: "https://a.example/simple/httpx/"
WARNING | Request to "https://a.example/simple/httpx/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'https://a.example/simple/httpx/'
"""


class TestWheelFileLock:
    """The lock of a destination file serializes the transfers of one wheel."""

    @pytest.mark.trio
    async def test_the_lock_is_per_file(self, index, dest):
        """One lock per destination file, created on the first use and free
        until a transfer takes it."""
        pypi = make_pypi(index, dest)
        wheel = dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        other = dest.joinpath('httpcore-1.0.7-py3-none-any.whl')
        lock = pypi._file_lock(wheel)
        assert pypi._file_lock(wheel) is lock
        assert pypi._file_lock(other) is not lock
        assert not lock.locked()

    @pytest.mark.trio
    async def test_two_downloads_of_one_wheel_transfer_it_once(self, index, dest):
        """Two requests of the same wheel at once transfer it once: the second
        waits on the lock of the file, then finds the file by its hash."""
        content = index.register('httpx', '0.28.1')
        pypi = make_pypi(index, dest)
        digest = hashlib.sha256(content).hexdigest()
        file = dest.joinpath('httpx-0.28.1-py3-none-any.whl')
        url = f'{index.file_url("httpx", file.name)}#sha256={digest}'
        with logger.mock_capture_writer() as capture:
            async with trio.open_nursery() as nursery:
                for _ in range(2):
                    nursery.start_soon(pypi.get_wheel, url)
        assert index.file_requests() == [index.file_url('httpx', file.name)]
        log = capture.concat()
        assert log.count('INFO | Download wheel:') == 1
        assert log.count(f'INFO | Wheel exists, skipped: "{file}"\n') == 1
        assert file.atomic_read_bytes() == content
        assert not pypi._file_lock(file).locked()
