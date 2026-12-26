"""
The 123pan WebDAV API layer against the fake 123pan WebDAV service.

These tests pin Pan123WebDavApi: the WebDAV operations of 123pan one by one
(PROPFIND, MKCOL, a single PUT, the digest read from the 302 Location, GET with
redirects, DELETE), their status and error mapping, the retry policy and the
AsyncHttpClient wrapper. The composition of those operations into ObjectStore
(put -> verify -> re-upload, list, remove_dirs, ...) is tested in test_store.py.
"""

import base64
import hashlib

# httpx2 resolves the version of its transport with importlib.metadata at import
# time, and the in-memory filesystem of these tests cannot answer that call:
# the transport is imported here, while the disk of the process is still real
import httpcore2  # noqa: F401
import httpx2
import pytest
import trio
import trio.testing

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store.pan123webdav import DigestUnavailable, Pan123WebDavApi, Pan123WebDavError
from alasio.deploy_dev.store.pan123webdav.api import DEFAULT_CONCURRENCY
from alasio.deploy_dev.store.pan123webdav.client import RetryableStatusError, WebDavHttpClient
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

BASE_PATH = '/webdav'


class _ExplodingStream(httpx2.AsyncByteStream):
    """
    A response body that fails the test if any code tries to read it.
    """

    async def __aiter__(self):
        raise AssertionError('the response body was read')
        yield b''

    async def aclose(self):
        return None


class Uploader:
    """
    Writes local files into the fake filesystem and uploads them through the API.

    Attributes:
        count (int): Number of files written so far
    """

    def __init__(self):
        self.count = 0

    def file(self, fs, data):
        """
        Create a local file of the fake filesystem.

        Args:
            fs: The in-memory filesystem of the test
            data (bytes): Content of the file

        Returns:
            str: Path of the file
        """
        self.count += 1
        path = '/upload-%d.bin' % self.count
        fs.create_file(path, contents=data)
        return path

    async def upload(self, fs, api, key, data, md5=None, **kwargs):
        """
        Upload a content under a key of the API.

        Args:
            fs: The in-memory filesystem of the test
            api (Pan123WebDavApi): The API to upload to
            key (str): Key relative to the base URL
            data (bytes): Content of the object
            md5 (str): MD5 to send, the MD5 of data when None
            **kwargs: Extra arguments of Pan123WebDavApi.upload()

        Returns:
            int: The status of the PUT
        """
        path = self.file(fs, data)
        digest = hashlib.md5(data).hexdigest() if md5 is None else md5
        return await api.upload(key, path, len(data), digest, **kwargs)


@pytest.fixture
def uploader():
    """
    Returns:
        Uploader: The helper that writes and uploads a content
    """
    return Uploader()


async def mkdirs(api, key):
    """
    Create every parent collection of a key, top down.

    Args:
        api (Pan123WebDavApi): The API to create collections with
        key (str): Key whose parents are created, e.g. 'v1/deep/data.bin'
    """
    parts = key.split('/')[:-1]
    current = ''
    for part in parts:
        current = f'{current}/{part}' if current else part
        await api.mkcol(current)


async def head_request(api, key, collection=False):
    """
    Send one HEAD request to the WebDAV origin without retry or logging.

    The API layer does not expose HEAD: the service answers a file and a
    collection with the same 200 and lacks Last-Modified, which is why the API
    reads metadata with PROPFIND instead. The raw answer is requested here to
    pin that property.

    Args:
        api (Pan123WebDavApi): The API client
        key (str): Key relative to the base URL
        collection (bool): Send the trailing slash of a collection path.
            Defaults to False

    Returns:
        httpx2.Response: The answer of the service
    """
    return await api._client.request_once(
        'HEAD',
        api.url_for_key(key, collection=collection),
        headers=api._headers(),
        timeout=api._request_timeout(),
    )


class TestConstruction:
    """The constructor, its validation and the URL builders."""

    @pytest.mark.trio
    async def test_attributes_and_url_escaping(self):
        """The URL escapes every segment and keeps the collection slash."""
        api = Pan123WebDavApi('http://fake-pan123.local/webdav/', 'u', 'p')
        try:
            assert api.base_url == 'http://fake-pan123.local/webdav'
            assert api.origin == 'http://fake-pan123.local'
            assert api.timeout == 120.0
            assert api.concurrency == DEFAULT_CONCURRENCY
            assert api.default_concurrency == DEFAULT_CONCURRENCY['default']
            assert api._limiter.get_default().total_tokens == DEFAULT_CONCURRENCY['default']
            assert sorted(api.concurrency) == ['default', 'delete', 'get', 'mkcol', 'propfind', 'upload']
            for operation, limit in DEFAULT_CONCURRENCY.items():
                assert api._limiter.get(operation).total_tokens == limit
            assert api._limiter.get('upload') is not api._limiter.get('propfind')
            assert api.url_for_key('Author_Repo_master/v1/中文 目录/a+b.txt') == (
                'http://fake-pan123.local/webdav/'
                'Author_Repo_master/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
            )
            assert api.url_for_key('Author_Repo_master/v1/中文 目录', collection=True) == (
                'http://fake-pan123.local/webdav/'
                'Author_Repo_master/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/'
            )
            assert api.decoded_path('Author_Repo_master/v1/中文 目录', collection=True) == (
                '/webdav/Author_Repo_master/v1/中文 目录/'
            )
            assert api.url_for_key('') == 'http://fake-pan123.local/webdav'
            assert api.url_for_key('', collection=True) == 'http://fake-pan123.local/webdav/'
        finally:
            await api.aclose()

    def test_the_channel_limit_covers_a_write_phase(self):
        """The channel limit is above the sum of the limits a write phase holds.

        The WebDAV proofs (get), uploads and MKCOLs of a publication run at the
        same time: a channel limit not above their sum queues one of them on
        the global limiter instead of its own operation limit.
        """
        limits = DEFAULT_CONCURRENCY
        assert limits['default'] > limits['get'] + limits['upload'] + limits['mkcol']

    @pytest.mark.trio
    async def test_init_validation(self):
        """An unusable argument is a ValueError before any request."""
        with pytest.raises(ValueError, match='username is empty'):
            Pan123WebDavApi('https://host/dav', '', 'p')
        with pytest.raises(ValueError, match='must not contain'):
            Pan123WebDavApi('https://host/dav', 'a:b', 'p')
        with pytest.raises(ValueError, match='timeout'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', timeout=0)
        with pytest.raises(ValueError, match='timeout'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', timeout='soon')
        with pytest.raises(ValueError):
            Pan123WebDavApi('ftp://host/dav', 'u', 'p')
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency=0)
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency='many')
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency={'upload': 0})
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency={'upload': 'many'})
        with pytest.raises(ValueError, match='unknown operations'):
            Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency={'head': 2})

    @pytest.mark.trio
    async def test_concurrency_sets_the_limiter(self):
        """The concurrency mapping overrides the limit of its operation only."""
        api = Pan123WebDavApi(
            'https://host/dav', 'u', 'p', concurrency={'upload': 1, 'propfind': 3})
        try:
            assert api.concurrency == {
                **DEFAULT_CONCURRENCY, 'upload': 1, 'propfind': 3}
            assert api.default_concurrency == DEFAULT_CONCURRENCY['default']
            assert api._limiter.get('upload').total_tokens == 1
            assert api._limiter.get('propfind').total_tokens == 3
            assert api._limiter.get('get').total_tokens == DEFAULT_CONCURRENCY['get']
            assert sorted(DEFAULT_CONCURRENCY) == [
                'default', 'delete', 'get', 'mkcol', 'propfind', 'upload']
            with pytest.raises(KeyError):
                api._limiter.get('digest')
        finally:
            await api.aclose()

    @pytest.mark.trio
    async def test_the_channel_limit_can_be_overridden(self):
        """The default entry of the mapping and an integer set the global lock."""
        mapped = Pan123WebDavApi(
            'https://host/dav', 'u', 'p', concurrency={'default': 2, 'upload': 3})
        try:
            assert mapped.concurrency['upload'] == 3
            assert mapped.default_concurrency == 2
            assert mapped._limiter.get_default().total_tokens == 2
        finally:
            await mapped.aclose()
        integer = Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency=4)
        try:
            assert integer.concurrency == {**DEFAULT_CONCURRENCY, 'default': 4}
            assert integer.default_concurrency == 4
            assert integer._limiter.get_default().total_tokens == 4
        finally:
            await integer.aclose()
        for bad in (0, -1, True, 'many', {'default': 0}, {'default': 'many'}):
            with pytest.raises(ValueError, match='concurrency'):
                Pan123WebDavApi('https://host/dav', 'u', 'p', concurrency=bad)

    @pytest.mark.trio
    async def test_the_password_is_not_kept_or_rendered(self):
        """Only the encoded Authorization value is kept on the instance."""
        api = Pan123WebDavApi('https://host/dav', 'the-user', 'the-password')
        try:
            assert 'the-password' not in repr(api.__dict__)
            assert api._authorization == 'Basic ' + base64.b64encode(
                b'the-user:the-password').decode('ascii')
        finally:
            await api.aclose()


class TestPropfind:
    """PROPFIND Depth 0 / 1 / infinity and the multistatus parser."""

    @pytest.mark.trio
    async def test_depth_0_file(self, api, fake_webdav):
        """Depth 0 answers the entry of the file with size, ETag and time."""
        fake_webdav.now = lambda: 1700000000.0
        obj = fake_webdav.store_file(
            'v1/data.bin', b'payload', 'application/json', last_modified=1700000000)
        result = await api.propfind('v1/data.bin', 0)
        assert result.server_date == 1700000000.0
        assert len(result.entries) == 1
        entry = result.entries[0]
        assert entry.href == f'{BASE_PATH}/v1/data.bin'
        assert entry.collection is False
        assert entry.size == 7
        assert entry.etag == obj.etag
        assert entry.last_modified == 1700000000.0
        request = fake_webdav.requests[-1]
        assert request[0] == 'PROPFIND'
        assert request[1] == f'{BASE_PATH}/v1/data.bin'
        assert request[2]['depth'] == '0'
        assert request[2]['content-type'].startswith('application/xml')
        assert request[2]['authorization'].startswith('Basic ')
        assert b'propfind' in request[3]

    @pytest.mark.trio
    async def test_depth_1_collection(self, api, fake_webdav):
        """Depth 1 lists the collection itself and its direct children."""
        fake_webdav.store_file('v1/a.bin', b'aaa')
        fake_webdav.store_file('v1/deep/b.bin', b'bb')
        result = await api.propfind('v1', 1, collection=True)
        by_href = {entry.href: entry for entry in result.entries}
        assert sorted(by_href) == [
            f'{BASE_PATH}/v1',
            f'{BASE_PATH}/v1/a.bin',
            f'{BASE_PATH}/v1/deep',
        ]
        assert by_href[f'{BASE_PATH}/v1'].collection is True
        assert by_href[f'{BASE_PATH}/v1'].size == 0
        assert by_href[f'{BASE_PATH}/v1'].etag == ''
        assert by_href[f'{BASE_PATH}/v1/deep'].collection is True
        assert by_href[f'{BASE_PATH}/v1/a.bin'].collection is False
        assert by_href[f'{BASE_PATH}/v1/a.bin'].size == 3
        request = fake_webdav.requests[-1]
        assert request[0] == 'PROPFIND'
        assert request[1] == f'{BASE_PATH}/v1/'
        assert request[2]['depth'] == '1'

    @pytest.mark.trio
    async def test_depth_infinity_reaches_descendants(self, api, fake_webdav):
        """The API passes Depth: infinity through and returns every descendant."""
        fake_webdav.store_file('v1/deep/more/c.bin', b'c')
        result = await api.propfind('v1', 'infinity', collection=True)
        hrefs = {entry.href for entry in result.entries}
        assert f'{BASE_PATH}/v1/deep/more/c.bin' in hrefs
        assert fake_webdav.requests[-1][2]['depth'] == 'infinity'

    @pytest.mark.trio
    async def test_missing_path_is_status_404(self, api, fake_webdav):
        """A PROPFIND of a missing path raises Pan123WebDavError with status 404."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.propfind('v1/missing.bin', 0)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/v1/missing.bin'
"""
        assert caught.value.status == 404
        assert 'PROPFIND' in str(caught.value)
        assert 'v1/missing.bin' in str(caught.value)

    @pytest.mark.trio
    async def test_unicode_space_and_plus_href_is_decoded_without_plus_as_space(self, api, fake_webdav):
        """The href of a key with '+', space and non-ascii decodes with '+' kept."""
        key = 'v1/中文 目录/a+b.txt'
        await mkdirs(api, key)
        fake_webdav.store_file(key, b'data')
        result = await api.propfind('v1', 1, collection=True)
        dir_hrefs = {entry.href for entry in result.entries}
        assert f'{BASE_PATH}/v1/中文 目录' in dir_hrefs
        result = await api.propfind('v1/中文 目录', 1, collection=True)
        file_hrefs = {entry.href for entry in result.entries}
        assert f'{BASE_PATH}/v1/中文 目录/a+b.txt' in file_hrefs

    @pytest.mark.trio
    async def test_parse_multistatus_reads_files_and_ignores_404_propstat(self, api):
        """A collection entry (200 + 404 propstat) and a file entry parse correctly."""
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<D:multistatus xmlns:D="DAV:">'
            '<D:response><D:href>/dav/Author_Repo_master/v1/</D:href>'
            '<D:propstat><D:prop><D:resourcetype><D:collection xmlns:D="DAV:"/>'
            '</D:resourcetype><D:getlastmodified>Thu, 06 Nov 2026 19:39:59 GMT</D:getlastmodified>'
            '</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            '<D:propstat><D:prop><D:getcontentlength></D:getcontentlength>'
            '<D:getetag></D:getetag></D:prop>'
            '<D:status>HTTP/1.1 404 Not Found</D:status></D:propstat></D:response>'
            '<D:response><D:href>/dav/Author_Repo_master/v1/a%20b+c.txt</D:href>'
            '<D:propstat><D:prop><D:resourcetype></D:resourcetype>'
            '<D:getcontentlength>5</D:getcontentlength>'
            '<D:getlastmodified>Thu, 06 Nov 2026 19:39:59 GMT</D:getlastmodified>'
            '<D:getetag>"18f1"</D:getetag></D:prop>'
            '<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>'
            '</D:multistatus>'
        ).encode('utf-8')
        entries = api._parse_multistatus(body, 'v1')
        assert len(entries) == 2
        assert entries[0].collection is True
        assert entries[0].href == '/dav/Author_Repo_master/v1'
        assert entries[1].collection is False
        assert entries[1].href == '/dav/Author_Repo_master/v1/a b+c.txt'
        assert entries[1].size == 5
        assert entries[1].etag == '18f1'

    @pytest.mark.trio
    async def test_parse_multistatus_rejects_malformed_xml(self, api):
        """A broken 207 body is a store error, not a parse exception."""
        with pytest.raises(Pan123WebDavError, match='malformed xml'):
            api._parse_multistatus(b'<not-xml', 'v1')

    @pytest.mark.parametrize('props, message', [
        ('<D:getlastmodified>Thu, 06 Nov 2026 19:39:59 GMT</D:getlastmodified>', 'no usable size'),
        ('<D:getcontentlength>5</D:getcontentlength>', 'unusable modification time'),
        ('<D:getcontentlength>five</D:getcontentlength>'
         '<D:getlastmodified>Thu, 06 Nov 2026 19:39:59 GMT</D:getlastmodified>', 'no usable size'),
    ])
    @pytest.mark.trio
    async def test_parse_multistatus_rejects_a_file_missing_size_or_time(self, api, props, message):
        """A file entry without a usable size or modification time is a broken answer."""
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<D:multistatus xmlns:D="DAV:"><D:response>'
            '<D:href>/dav/Author_Repo_master/v1/a.bin</D:href>'
            '<D:propstat><D:prop><D:resourcetype></D:resourcetype>' + props + '</D:prop>'
            '<D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            '</D:response></D:multistatus>'
        ).encode('utf-8')
        with pytest.raises(Pan123WebDavError, match=message):
            api._parse_multistatus(body, 'v1')


class TestHead:
    """HEAD of the server: why the API reads metadata with PROPFIND instead."""

    @pytest.mark.trio
    async def test_head_is_not_usable_for_file_metadata(self, api, fake_webdav):
        """HEAD answers a file and a collection with 200 and lacks Last-Modified."""
        data = b'head payload'
        fake_webdav.store_file('v1/data.bin', data)
        fake_webdav.ensure_dirs('v1')
        file_response = await head_request(api, 'v1/data.bin')
        assert file_response.status_code == 200
        assert file_response.headers['content-length'] == str(len(data))
        assert file_response.headers.get('etag')
        assert 'last-modified' not in file_response.headers
        assert file_response.headers.get('content-type', '').startswith('text/plain')
        collection_response = await head_request(api, 'v1', collection=True)
        assert collection_response.status_code == 200
        assert collection_response.headers.get('content-length') == '0'
        with pytest.raises(httpx2.HTTPStatusError) as caught:
            await head_request(api, 'v1/missing.bin')
        assert caught.value.response.status_code == 404


class TestMkcol:
    """MKCOL and its 123pan statuses."""

    @pytest.mark.trio
    async def test_mkcol_creates_and_existing_returns_201(self, api, fake_webdav):
        """Creating a collection answers 201; creating it again answers 201 as well."""
        status = await api.mkcol('v1')
        assert status == 201
        assert 'v1' in fake_webdav.dirs
        assert fake_webdav.requests[-1][0] == 'MKCOL'
        assert fake_webdav.requests[-1][1] == f'{BASE_PATH}/v1/'
        again = await api.mkcol('v1')
        assert again == 201
        assert len([request for request in fake_webdav.requests if request[0] == 'MKCOL']) == 2

    @pytest.mark.trio
    async def test_mkcol_missing_parent_raises_409(self, api, fake_webdav):
        """MKCOL whose parent collection is missing is refused with 409."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.mkcol('missing/child')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/missing/child/" failed (attempt 1/3): HTTPStatusError: Client error '409 Conflict' for url 'http://fake-pan123.local/webdav/missing/child/'
"""
        assert caught.value.status == 409
        assert 'MKCOL' in str(caught.value)
        assert fake_webdav.dirs == {''}

    @pytest.mark.trio
    @pytest.mark.parametrize('status', [200, 201, 204, 405])
    async def test_mkcol_accepts_the_existing_collection_statuses(self, status):
        """2xx answers and the standard 405 of an existing collection are successes."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(status)))
        api = Pan123WebDavApi(
            'http://fake-pan123.local/webdav', 'u', 'p', client=raw)
        with logger.mock_capture_writer() as capture:
            try:
                assert await api.mkcol('v1') == status
            finally:
                await api.aclose()
                await raw.aclose()
        expected = """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/" failed (attempt 1/3): HTTPStatusError: Client error '405 Method Not Allowed' for url 'http://fake-pan123.local/webdav/v1/'
""" if status == 405 else ''
        assert capture.concat() == expected

    @pytest.mark.trio
    async def test_mkcol_invalid_key_is_refused_before_request(self, api, fake_webdav):
        """A key the API refuses raises ValueError before any request."""
        with pytest.raises(ValueError):
            await api.mkcol('a%b')
        assert fake_webdav.requests == []


class TestUpload:
    """A single PUT attempt loop: headers, validation, retries and statuses."""

    @pytest.mark.trio
    async def test_upload_returns_201_and_sends_headers(self, fs, api, uploader, fake_webdav):
        """The PUT carries Content-Length, Content-MD5 and Content-Type."""
        await api.mkcol('v1')
        data = b'hello world'
        start = len(fake_webdav.requests)
        status = await uploader.upload(fs, api, 'v1/data.bin', data)
        assert status == 201
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['PUT']
        request = requests[0]
        assert request[1] == f'{BASE_PATH}/v1/data.bin'
        headers = request[2]
        assert headers['content-length'] == str(len(data))
        assert headers['content-md5'] == base64.b64encode(hashlib.md5(data).digest()).decode('ascii')
        assert headers['content-type'] == 'application/octet-stream'
        assert headers['authorization'].startswith('Basic ')
        assert 'content-range' not in headers
        assert request[3] == data
        assert fake_webdav.file('v1/data.bin').data == data

    @pytest.mark.trio
    async def test_upload_sends_content_type_and_cache_control(self, fs, api, uploader, fake_webdav):
        """The chosen Content-Type and Cache-Control reach the server."""
        await api.mkcol('v1')
        await uploader.upload(
            fs, api, 'v1/manifest.json', b'{}',
            content_type='application/json; charset=utf-8', cache_control='no-cache')
        put = [request for request in fake_webdav.requests if request[0] == 'PUT'][0]
        assert put[2]['content-type'] == 'application/json; charset=utf-8'
        assert put[2]['cache-control'] == 'no-cache'
        assert fake_webdav.file('v1/manifest.json').content_type == (
            'application/json; charset=utf-8')

    @pytest.mark.trio
    async def test_upload_escapes_the_key(self, fs, api, uploader, fake_webdav):
        """Every segment of the key is escaped, with '+' as %2B."""
        key = 'v1/中文 目录/a+b.txt'
        await mkdirs(api, key)
        start = len(fake_webdav.requests)
        await uploader.upload(fs, api, key, b'unicode')
        put = [request for request in fake_webdav.requests[start:] if request[0] == 'PUT'][0]
        assert put[1] == (
            f'{BASE_PATH}/v1/'
            '%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
        )
        assert fake_webdav.file(key).data == b'unicode'

    @pytest.mark.trio
    async def test_upload_empty_object(self, fs, api, uploader, fake_webdav):
        """A zero byte object is uploaded and its digest is the MD5 of empty."""
        status = await uploader.upload(fs, api, 'empty.bin', b'')
        assert status == 201
        assert fake_webdav.file('empty.bin').data == b''
        assert await api.digest('empty.bin') == hashlib.md5(b'').hexdigest()

    @pytest.mark.trio
    async def test_upload_large_object(self, fs, api, uploader, fake_webdav):
        """An object larger than a megabyte is uploaded whole."""
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        status = await uploader.upload(fs, api, 'large.pack', data)
        assert status == 201
        assert fake_webdav.file('large.pack').data == data

    @pytest.mark.trio
    async def test_upload_returns_201_and_digest_is_content_md5(
            self, fs, api, uploader, fake_webdav):
        """The PUT answers 201; the digest is the MD5 of the stored bytes."""
        data = b'hello real 123pan ' * 128
        status = await uploader.upload(fs, api, 'v1/data.bin', data)
        assert status == 201
        assert await api.digest('v1/data.bin') == hashlib.md5(data).hexdigest()
        assert await api.get('v1/data.bin') == data
        entry = (await api.propfind('v1/data.bin', 0)).entries[0]
        assert entry.size == len(data)
        assert entry.etag != hashlib.md5(data).hexdigest()

    @pytest.mark.trio
    async def test_overwrite_updates_the_stored_bytes_and_digest(
            self, fs, api, uploader, fake_webdav):
        """A second PUT over the same key replaces the bytes and the digest."""
        first = await uploader.upload(fs, api, 'v1/data.bin', b'first')
        second = await uploader.upload(fs, api, 'v1/data.bin', b'second')
        assert first == second == 201
        assert await api.digest('v1/data.bin') == hashlib.md5(b'second').hexdigest()
        assert await api.get('v1/data.bin') == b'second'

    @pytest.mark.trio
    async def test_concurrent_uploads(self, fs, api, uploader, fake_webdav):
        """Four transfers run at once over one client, and all of them arrive."""
        await mkdirs(api, 'v1/x.bin')
        contents = {index: b'concurrent %d' % index for index in range(4)}

        async def send(index):
            await uploader.upload(fs, api, 'v1/c%d.bin' % index, contents[index])

        async with trio.open_nursery() as nursery:
            for index in contents:
                nursery.start_soon(send, index)
        result = await api.propfind('v1', 1, collection=True)
        hrefs = {entry.href for entry in result.entries}
        for index in contents:
            assert api.decoded_path('v1/c%d.bin' % index) in hrefs

    @pytest.mark.trio
    async def test_upload_wrong_content_md5_is_stored_unchecked(self, fs, api, uploader, fake_webdav):
        """123pan stores the bytes even when Content-MD5 names another digest."""
        data = b'payload that is uploaded with a wrong digest'
        actual_md5 = hashlib.md5(data).hexdigest()
        status = await uploader.upload(fs, api, 'bad.bin', data, md5='0' * 32)
        assert status == 201
        assert fake_webdav.file('bad.bin').data == data
        # the server digest reports the stored bytes, not the header that was sent
        assert await api.digest('bad.bin') == actual_md5
        assert actual_md5 != '0' * 32

    @pytest.mark.trio
    async def test_upload_with_a_digest_that_is_not_hex_is_refused(self, fs, api, fake_webdav):
        """A malformed MD5 is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(Pan123WebDavError, match='not a hex string'):
            await api.upload('v1/data.bin', '/data.bin', 4, 'not-a-md5')
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_upload_with_negative_size_is_refused(self, fs, api, fake_webdav):
        """A negative size is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(Pan123WebDavError, match='negative'):
            await api.upload('v1/data.bin', '/data.bin', -1, hashlib.md5(b'data').hexdigest())
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_upload_size_mismatch_is_refused_before_put(self, fs, api, fake_webdav):
        """A declared size that is not the size of the open file never reaches PUT."""
        data = b'x' * 100
        fs.create_file('/short.bin', contents=data)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError, match='declared 10 bytes'):
                await api.upload('v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest())
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/short.bin" failed (attempt 1/3): Pan123WebDavError: Size of "v1/short.bin" is declared 10 bytes, the file has 100
"""
        assert [request for request in fake_webdav.requests if request[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_upload_retries_after_a_dropped_connection_and_sends_the_whole_file(
            self, fs, api, uploader, fake_webdav, autojump_clock):
        """The first PUT is dropped after removing the key; the retry restores it."""
        fake_webdav.store_file('data.bin', b'old content')
        fake_webdav.fail_next_puts = 1
        data = b'retried body' * 1000
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            status = await uploader.upload(fs, api, 'data.bin', data)
            elapsed = trio.current_time() - start
        assert status == 201
        assert fake_webdav.file('data.bin').data == data
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == 2
        assert [len(request[3]) for request in puts] == [len(data), len(data)]
        assert elapsed == pytest.approx(0.5, abs=0.01)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/1): ReadTimeout: the fake service dropped the connection
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/3): ReadTimeout: the fake service dropped the connection
"""

    @pytest.mark.trio
    @pytest.mark.parametrize('status, detail', [
        (423, "Client error '423 Locked'"),
        (500, "Server error '500 Internal Server Error'"),
    ])
    async def test_upload_retries_a_retryable_status(
            self, fs, api, uploader, fake_webdav, autojump_clock, status, detail):
        """423 Locked and 500 are retried with the shared backoff."""
        fake_webdav.fail_next_requests = 1
        fake_webdav.fail_next_status = status
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            result = await uploader.upload(fs, api, 'data.bin', b'data')
            elapsed = trio.current_time() - start
        assert result == 201
        assert len([request for request in fake_webdav.requests if request[0] == 'PUT']) == 2
        assert elapsed == pytest.approx(0.5, abs=0.01)
        assert capture.concat() == f"""\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/1): RetryableStatusError: {detail} for url 'http://fake-pan123.local/webdav/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/3): RetryableStatusError: {detail} for url 'http://fake-pan123.local/webdav/data.bin'
"""

    @pytest.mark.trio
    async def test_upload_status_error_after_retries(
            self, fs, api, uploader, fake_webdav, autojump_clock):
        """A PUT that always answers 500 fails after REQUEST_ATTEMPTS attempts."""
        fake_webdav.fail_put_keys.add('blocked.bin')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await uploader.upload(fs, api, 'blocked.bin', b'data')
        assert caught.value.status == 500
        assert len([request for request in fake_webdav.requests if request[0] == 'PUT']) == (
            api._client.REQUEST_ATTEMPTS)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 2/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
WARNING | Request to "http://fake-pan123.local/webdav/blocked.bin" failed (attempt 3/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/blocked.bin'
"""

    @pytest.mark.trio
    async def test_on_progress_runs_once_before_the_first_put(
            self, fs, api, uploader, fake_webdav, autojump_clock):
        """A retried PUT reports the upload once, right before the first request."""
        fake_webdav.fail_next_puts = 1
        data = b'retried body'
        calls = []
        with logger.mock_capture_writer() as capture:
            status = await uploader.upload(
                fs, api, 'v1/data.bin', data,
                on_progress=lambda: calls.append(len(fake_webdav.requests)))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/data.bin" failed (attempt 1/1): ReadTimeout: the fake service dropped the connection
WARNING | Request to "http://fake-pan123.local/webdav/v1/data.bin" failed (attempt 1/3): ReadTimeout: the fake service dropped the connection
"""
        assert status == 201
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == 2
        assert calls == [0]

    @pytest.mark.trio
    async def test_on_progress_waits_for_the_upload_limiter(self, fs, uploader):
        """The callback runs only after the upload limiter admits the request."""
        started = trio.Event()
        release = trio.Event()
        reports = []

        async def handler(request):
            started.set()
            await release.wait()
            return httpx2.Response(201)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'upload': 1})

        async def upload(name, data):
            await uploader.upload(
                fs, api, 'v1/%s.bin' % name, data,
                on_progress=lambda: reports.append(name))

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(upload, 'a', b'a')
                await started.wait()
                assert reports == ['a']
                nursery.start_soon(upload, 'b', b'b')
                await trio.testing.wait_all_tasks_blocked()
                assert reports == ['a']
                release.set()
        finally:
            await api.aclose()
            await raw.aclose()
        assert reports == ['a', 'b']

    @pytest.mark.trio
    async def test_on_progress_runs_before_the_local_file_is_checked(
            self, fs, api, fake_webdav):
        """The callback fires before the local file is opened and checked."""
        data = b'x' * 100
        fs.create_file('/short.bin', contents=data)
        calls = []
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError, match='declared 10 bytes'):
                await api.upload(
                    'v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest(),
                    on_progress=lambda: calls.append(True))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/short.bin" failed (attempt 1/3): Pan123WebDavError: Size of "v1/short.bin" is declared 10 bytes, the file has 100
"""
        assert calls == [True]
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_upload_follows_a_redirect(self, fs, uploader):
        """A PUT follows a redirect by default."""
        seen = []

        def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path == '/webdav/data.bin':
                return httpx2.Response(307, headers={'Location': '/webdav/final/data.bin'})
            return httpx2.Response(201)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=raw)
        try:
            status = await uploader.upload(fs, api, 'data.bin', b'data')
        finally:
            await api.aclose()
            await raw.aclose()
        assert status == 201
        assert seen == [('PUT', '/webdav/data.bin'), ('PUT', '/webdav/final/data.bin')]

    @pytest.mark.trio
    async def test_upload_a_refused_credential_is_not_retried(self, fs, fake_webdav):
        """A 401 is the answer of the server, not a blip: one PUT is sent."""
        client = fake_webdav.api(password='the-wrong-password')
        fs.create_file('/data.bin', contents=b'data')
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError) as caught:
                    await client.upload('data.bin', '/data.bin', 4, hashlib.md5(b'data').hexdigest())
        finally:
            await client.aclose()
        assert caught.value.status == 401
        assert 'the-wrong-password' not in str(caught.value)
        assert len(fake_webdav.requests) == 1
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/1): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/data.bin'
"""


class TestDigest:
    """The digest read: the MD5 in the 302 Location, headers only."""

    @pytest.mark.trio
    async def test_on_progress_runs_once_before_a_retried_digest(
            self, api, fake_webdav, autojump_clock):
        """A retried digest GET reports the request once, before the first try."""
        fake_webdav.store_file('v1/data.bin', b'data')
        fake_webdav.fail_next_requests = 1
        calls = []
        with logger.mock_capture_writer() as capture:
            digest = await api.digest(
                'v1/data.bin', on_progress=lambda: calls.append(len(fake_webdav.requests)))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/v1/data.bin'
"""
        assert digest == hashlib.md5(b'data').hexdigest()
        assert [request[0] for request in fake_webdav.requests] == ['GET', 'GET']
        assert calls == [0]

    @pytest.mark.trio
    async def test_digest_reads_the_md5_from_the_location_without_following(
            self, api, fake_webdav):
        """The proof is one GET with Range, no redirect followed, no CDN request."""
        fake_webdav.store_file('v1/data.bin', b'data')
        digest = await api.digest('v1/data.bin')
        assert digest == hashlib.md5(b'data').hexdigest()
        requests = fake_webdav.requests
        assert [request[0] for request in requests] == ['GET']
        assert requests[0][1] == f'{BASE_PATH}/v1/data.bin'
        assert requests[0][2]['range'] == 'bytes=0-0'
        assert requests[0][2]['authorization'].startswith('Basic ')
        assert not any('/123-443/' in request[1] for request in requests)

    @pytest.mark.trio
    async def test_digest_missing_raises_404(self, api):
        """A digest GET that answers 404 raises Pan123WebDavError with status 404."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.digest('v1/missing.bin')
        assert caught.value.status == 404
        assert 'GET' in str(caught.value)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_digest_a_redirect_without_a_md5_in_location_is_an_error(self, api, fake_webdav):
        """A 302 whose Location carries no 32-hex segment cannot prove the object."""
        fake_webdav.direct_get = 'redirect_no_md5'
        fake_webdav.store_file('v1/data.bin', b'data')
        with pytest.raises(Pan123WebDavError, match='without a content MD5') as caught:
            await api.digest('v1/data.bin')
        assert caught.value.status == 302

    @pytest.mark.trio
    async def test_digest_direct_200_with_a_digest_header_is_accepted(self, api, fake_webdav):
        """A 200 carrying Content-MD5 proves the object as well as a 302."""
        fake_webdav.direct_get = 'digest_header'
        fake_webdav.store_file('v1/data.bin', b'direct digest')
        digest = await api.digest('v1/data.bin')
        assert digest == hashlib.md5(b'direct digest').hexdigest()
        assert not any('/123-443/' in request[1] for request in fake_webdav.requests)

    @pytest.mark.trio
    async def test_digest_direct_200_without_a_digest_header_is_unavailable(self, api, fake_webdav):
        """A 200 without a digest header raises DigestUnavailable."""
        fake_webdav.direct_get = 'no_digest'
        fake_webdav.store_file('v1/data.bin', b'direct without digest')
        with pytest.raises(DigestUnavailable, match='no content digest header') as caught:
            await api.digest('v1/data.bin')
        assert caught.value.status == 200

    @pytest.mark.trio
    async def test_digest_reads_only_the_headers_of_a_redirect(self):
        """The digest request closes the stream without reading one byte."""
        digest = hashlib.md5(b'content').hexdigest()
        seen = []

        def handler(request):
            seen.append(request)
            if request.method == 'GET':
                return httpx2.Response(
                    302,
                    headers={
                        'Location': f'https://cdn.example/123-443/abcd/1-0/{digest}/c-m8006?t=1',
                        'Content-Type': 'text/html',
                    },
                    stream=_ExplodingStream(),
                )
            raise AssertionError(f'unexpected method {request.method}')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=raw)
        try:
            assert await api.digest('v1/data.bin') == digest
        finally:
            await api.aclose()
            await raw.aclose()
        assert len(seen) == 1
        assert seen[0].method == 'GET'
        assert seen[0].headers['range'] == 'bytes=0-0'
        assert seen[0].url.path == f'{BASE_PATH}/v1/data.bin'

    @pytest.mark.trio
    async def test_digest_reads_only_the_headers_of_a_direct_answer(self):
        """A 200 with Content-MD5 is read from its headers, not from its body."""
        digest = hashlib.md5(b'content').hexdigest()

        def handler(request):
            return httpx2.Response(
                200,
                headers={'Content-MD5': base64.b64encode(bytes.fromhex(digest)).decode('ascii')},
                stream=_ExplodingStream(),
            )

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=raw)
        try:
            assert await api.digest('v1/data.bin') == digest
        finally:
            await api.aclose()
            await raw.aclose()

    @pytest.mark.trio
    async def test_digest_retries_a_retryable_status(self, api, fake_webdav, autojump_clock):
        """A 500 of the digest request is retried with the shared backoff."""
        fake_webdav.store_file('data.bin', b'data')
        fake_webdav.fail_next_requests = 1
        fake_webdav.fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            digest = await api.digest('data.bin')
            elapsed = trio.current_time() - start
        assert digest == hashlib.md5(b'data').hexdigest()
        assert elapsed == pytest.approx(0.5, abs=0.01)
        assert len([request for request in fake_webdav.requests if request[0] == 'GET']) == 2
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/data.bin'
"""

    @pytest.mark.trio
    async def test_digest_retries_exhausted_is_a_status_error(self, api, fake_webdav, autojump_clock):
        """A digest request that keeps answering 500 fails with the status."""
        api._client.REQUEST_ATTEMPTS = 2
        fake_webdav.store_file('data.bin', b'data')
        fake_webdav.fail_next_requests = 10
        fake_webdav.fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.digest('data.bin')
        assert caught.value.status == 500
        assert len([request for request in fake_webdav.requests if request[0] == 'GET']) == 2
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 2/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/data.bin'
"""


class TestGet:
    """GET of an object through the redirect."""

    @pytest.mark.trio
    async def test_get_follows_the_redirect_without_leaking_the_credential(self, api, fake_webdav):
        """The bytes come from the CDN; the Basic header stays on the origin."""
        data = b'redirected content'
        fake_webdav.store_file('v1/data.bin', data)
        assert await api.get('v1/data.bin') == data
        requests = fake_webdav.requests
        assert [request[0] for request in requests] == ['GET', 'GET']
        assert requests[0][1] == f'{BASE_PATH}/v1/data.bin'
        assert requests[0][2]['authorization'].startswith('Basic ')
        assert requests[1][1].startswith('/123-443/')
        assert 'authorization' not in requests[1][2]

    @pytest.mark.trio
    async def test_get_missing_raises_404(self, api):
        """A missing object answers 404 and the API raises the status."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.get('v1/missing.bin')
        assert caught.value.status == 404
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_get_empty_object(self, api, fake_webdav):
        """An empty object returns b'', not an error."""
        fake_webdav.store_file('v1/empty.bin', b'')
        assert await api.get('v1/empty.bin') == b''

    @pytest.mark.trio
    async def test_get_collection_raises_405(self, api, fake_webdav):
        """GET of a collection answers 405 and is a status error."""
        fake_webdav.ensure_dirs('v1')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.get('v1')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1" failed (attempt 1/3): HTTPStatusError: Client error '405 Method Not Allowed' for url 'http://fake-pan123.local/webdav/v1'
"""
        assert caught.value.status == 405

    @pytest.mark.trio
    async def test_get_a_direct_200(self, api, fake_webdav):
        """get() accepts a server that answers 200 without redirecting."""
        fake_webdav.direct_get = 'no_digest'
        fake_webdav.store_file('v1/data.bin', b'direct')
        assert await api.get('v1/data.bin') == b'direct'

    @pytest.mark.trio
    async def test_get_retries_a_retryable_status(self, api, fake_webdav, autojump_clock):
        """A 500 of the origin GET is retried before following the redirect."""
        fake_webdav.store_file('data.bin', b'data')
        fake_webdav.fail_next_requests = 1
        fake_webdav.fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            assert await api.get('data.bin') == b'data'
            elapsed = trio.current_time() - start
        assert elapsed == pytest.approx(0.5, abs=0.01)
        assert len([request for request in fake_webdav.requests if request[0] == 'GET']) == 3
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/data.bin'
"""

    @pytest.mark.trio
    async def test_redirect_without_a_location_is_an_error(self):
        """A 302 without a Location cannot be followed."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(
            lambda request: httpx2.Response(302)))
        api = Pan123WebDavApi(
            'http://fake-pan123.local/webdav', 'u', 'p', client=raw)
        try:
            with pytest.raises(Pan123WebDavError, match='without a Location') as caught:
                await api.get('a.bin')
        finally:
            await api.aclose()
            await raw.aclose()
        assert caught.value.status == 302

    @pytest.mark.trio
    async def test_redirect_chain_is_bounded(self):
        """A redirect loop stops after MAX_REDIRECTS jumps."""
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(302, headers={'Location': '/webdav/a.bin'})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            'http://fake-pan123.local/webdav', 'u', 'p', client=raw)
        try:
            with pytest.raises(Pan123WebDavError, match='exceeded 5 redirects'):
                await api.get('a.bin')
        finally:
            await api.aclose()
            await raw.aclose()
        assert len(requests) == 6


class TestDelete:
    """DELETE of a file or a collection."""

    @pytest.mark.trio
    async def test_on_progress_runs_once_before_a_retried_delete(
            self, api, fake_webdav, autojump_clock):
        """A retried DELETE reports the request once, before the first attempt."""
        fake_webdav.store_file('v1/data.bin', b'data')
        fake_webdav.fail_next_requests = 1
        calls = []
        with logger.mock_capture_writer() as capture:
            status = await api.delete(
                'v1/data.bin', on_progress=lambda: calls.append(len(fake_webdav.requests)))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/v1/data.bin'
"""
        assert status == 204
        assert [request[0] for request in fake_webdav.requests] == ['DELETE', 'DELETE']
        assert calls == [0]

    @pytest.mark.trio
    async def test_on_progress_waits_for_the_delete_limiter(self):
        """The callback runs only after the delete limiter admits the request."""
        started = trio.Event()
        release = trio.Event()
        reports = []

        async def handler(request):
            started.set()
            await release.wait()
            return httpx2.Response(204)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'delete': 1})

        async def remove(name):
            await api.delete(
                'v1/%s.bin' % name, on_progress=lambda: reports.append(name))

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(remove, 'a')
                await started.wait()
                assert reports == ['a']
                nursery.start_soon(remove, 'b')
                await trio.testing.wait_all_tasks_blocked()
                assert reports == ['a']
                release.set()
        finally:
            await api.aclose()
            await raw.aclose()
        assert reports == ['a', 'b']

    @pytest.mark.trio
    async def test_delete_returns_204_and_removes_the_file(self, api, fake_webdav):
        """A successful delete answers 204 and the file is gone."""
        fake_webdav.store_file('v1/data.bin', b'data')
        status = await api.delete('v1/data.bin')
        assert status == 204
        assert fake_webdav.file('v1/data.bin') is None
        request = fake_webdav.requests[-1]
        assert request[0] == 'DELETE'
        assert request[1] == f'{BASE_PATH}/v1/data.bin'

    @pytest.mark.trio
    async def test_delete_missing_raises_404(self, api):
        """A missing key answers 404 and the API raises the status."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.delete('v1/never.bin')
        assert caught.value.status == 404
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/never.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/v1/never.bin'
"""

    @pytest.mark.trio
    async def test_delete_collection_is_recursive(self, api, fake_webdav):
        """DELETE of a collection removes every child (123pan is recursive)."""
        fake_webdav.store_file('v1/a.bin', b'a')
        fake_webdav.store_file('v1/deep/b.bin', b'b')
        status = await api.delete('v1', collection=True)
        assert status == 204
        assert fake_webdav.requests[-1][1] == f'{BASE_PATH}/v1/'
        assert fake_webdav.files == {}
        assert 'v1' not in fake_webdav.dirs

    @pytest.mark.trio
    async def test_delete_a_refused_credential_is_not_swallowed(self, fake_webdav):
        """A refused credential raises 401 and names no secret."""
        client = fake_webdav.api(password='the-wrong-password')
        fake_webdav.store_file('v1/data.bin', b'data')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(Pan123WebDavError) as caught:
                    await client.delete('v1/data.bin')
            finally:
                await client.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/v1/data.bin'
"""
        assert caught.value.status == 401
        assert 'the-wrong-password' not in str(caught.value)


class TestHttpClient:
    """Every request goes through the AsyncHttpClient wrapper of the project."""

    @pytest.mark.trio
    async def test_requests_and_streams_go_through_the_wrapper(self, fs, api, uploader):
        """The API sends every request and stream through the AsyncHttpClient wrapper."""
        requests = []
        streams = []
        original_request_once = api._client.request_once
        original_stream_once = api._client.stream_once

        async def record_request_once(method, url, **kwargs):
            requests.append(method)
            return await original_request_once(method, url, **kwargs)

        async def record_stream(url, consume, **kwargs):
            streams.append(url)
            return await original_stream_once(url, consume, **kwargs)

        api._client.request_once = record_request_once
        api._client.stream_once = record_stream
        await uploader.upload(fs, api, 'data.bin', b'data')
        assert requests == ['PUT']
        assert streams == []
        assert await api.digest('data.bin') == hashlib.md5(b'data').hexdigest()
        assert len(streams) == 1
        assert streams[0].endswith('/data.bin')
        assert await api.get('data.bin') == b'data'
        # the origin GET and the CDN GET are requests of the wrapper as well
        assert requests[-2:] == ['GET', 'GET']

    @pytest.mark.trio
    async def test_the_wrapper_returns_redirects_and_raises_other_statuses(self, api, fake_webdav):
        """A 302 is a response; a 404 or a 500 still raises HTTPStatusError."""
        fake_webdav.store_file('v1/data.bin', b'data')
        with logger.mock_capture_writer() as capture:
            response = await api._client.request(
                'GET', api.url_for_key('v1/data.bin'),
                headers=api._headers(), follow_redirects=False)
            assert response.status_code == 302
            assert response.headers['location'].startswith('https://')
            with pytest.raises(httpx2.HTTPStatusError) as caught:
                await api._client.request(
                    'PROPFIND', api.url_for_key('v1/missing.bin'),
                    headers=api._headers(), content=b'')
            assert caught.value.response.status_code == 404
            seen = []

            async def consume(response):
                seen.append(response.status_code)

            await api._client.stream(
                api.url_for_key('v1/data.bin'), consume,
                headers=api._headers(), follow_redirects=False)
            assert seen == [302]
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_api_requests_follow_redirects_by_default(self):
        """A redirect is followed by default; only digest() turns following off."""
        requests = []

        def handler(request):
            requests.append((request.method, str(request.url)))
            if request.url.path == '/webdav/a.bin':
                return httpx2.Response(307, headers={'Location': '/webdav/final/a.bin'})
            return httpx2.Response(204)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=raw)
        try:
            assert await api.delete('a.bin') == 204
        finally:
            await api.aclose()
            await raw.aclose()
        assert requests == [
            ('DELETE', 'http://fake-pan123.local/webdav/a.bin'),
            ('DELETE', 'http://fake-pan123.local/webdav/final/a.bin'),
        ]

    @pytest.mark.trio
    async def test_an_injected_client_is_wrapped_and_not_closed(self):
        """The API wraps an injected client, shares it, and leaves it open."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request: httpx2.Response(200)))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=raw)
        try:
            assert isinstance(api._client, WebDavHttpClient)
            assert isinstance(api._client, AsyncHttpClient)
            assert api._client.client is raw
        finally:
            await api.aclose()
        assert raw.is_closed is False
        await raw.aclose()

    @pytest.mark.trio
    async def test_a_wrapped_injected_async_client_shares_one_client(self):
        """An injected AsyncHttpClient passes its raw client through, still unclosed."""
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request: httpx2.Response(200)))
        injected = AsyncHttpClient(raw)
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav',
            username='u', password='p', client=injected)
        try:
            assert isinstance(api._client, WebDavHttpClient)
            assert api._client.client is raw
        finally:
            await api.aclose()
        assert raw.is_closed is False
        await raw.aclose()

    @pytest.mark.trio
    async def test_a_retryable_status_of_the_wrapper_is_retried(
            self, api, fake_webdav, autojump_clock):
        """A 500 is declared retryable by the wrapper and retried by the shared loop.

        WebDavHttpClient declares the retryable statuses in retry_errors()
        (as RetryableStatusError), so the retry loop, the backoff and the log
        are those of AsyncHttpClient: a 500 costs one RETRY_BACKOFF wait.
        """
        fake_webdav.store_file('v1/a.bin', b'a')
        fake_webdav.fail_next_requests = 1
        fake_webdav.fail_next_status = 500
        with logger.mock_capture_writer() as capture:
            start = trio.current_time()
            result = await api.propfind('v1', 1, collection=True)
            elapsed = trio.current_time() - start
        assert sorted(entry.href for entry in result.entries) == [
            f'{BASE_PATH}/v1', f'{BASE_PATH}/v1/a.bin']
        assert elapsed == pytest.approx(api._client.RETRY_BACKOFF, abs=0.01)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/v1/" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/v1/'
"""

    @pytest.mark.trio
    async def test_the_retry_policy_is_the_shared_one_of_async_http_client(self, api):
        """The wrapper inherits the policy of AsyncHttpClient and adds the statuses."""
        assert WebDavHttpClient.REQUEST_ATTEMPTS == AsyncHttpClient.REQUEST_ATTEMPTS
        assert WebDavHttpClient.RETRY_BACKOFF == AsyncHttpClient.RETRY_BACKOFF
        assert WebDavHttpClient.retry is AsyncHttpClient.retry
        assert WebDavHttpClient._log_attempt_failure is AsyncHttpClient._log_attempt_failure
        errors = WebDavHttpClient.retry_errors()
        assert httpx2.TransportError in errors
        assert RetryableStatusError in errors
        assert len(errors) == len(AsyncHttpClient.retry_errors()) + 1

    @pytest.mark.trio
    @pytest.mark.parametrize('status, detail', [
        (408, "Client error '408 Request Timeout'"),
        (423, "Client error '423 Locked'"),
        (429, "Client error '429 Too Many Requests'"),
        (500, "Server error '500 Internal Server Error'"),
        (502, "Server error '502 Bad Gateway'"),
        (503, "Server error '503 Service Unavailable'"),
        (504, "Server error '504 Gateway Timeout'"),
    ])
    async def test_a_retryable_status_raises_a_retryable_status_error(self, api, status, detail):
        """A retryable status raises the subclass; the plain status error is not retried."""
        def handler(request):
            return httpx2.Response(status)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        client = WebDavHttpClient(raw)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(httpx2.HTTPStatusError) as caught:
                    await client.request('GET', 'http://fake-pan123.local/webdav/a.bin', attempts=1)
            assert isinstance(caught.value, RetryableStatusError)
            assert caught.value.response.status_code == status
        finally:
            await client.aclose()
            await raw.aclose()
        assert capture.concat() == (
            'WARNING | Request to "http://fake-pan123.local/webdav/a.bin" failed '
            f'(attempt 1/1): RetryableStatusError: {detail} for url '
            "'http://fake-pan123.local/webdav/a.bin'\n"
        )

    @pytest.mark.trio
    async def test_a_non_retryable_status_is_the_plain_status_error(self, api):
        """404 is not in retry_errors(): one attempt, plain HTTPStatusError."""
        def handler(request):
            return httpx2.Response(404)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        client = WebDavHttpClient(raw)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(httpx2.HTTPStatusError) as caught:
                    await client.request('GET', 'http://fake-pan123.local/webdav/a.bin', attempts=1)
            assert type(caught.value) is httpx2.HTTPStatusError
        finally:
            await client.aclose()
            await raw.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/a.bin" failed (attempt 1/1): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/a.bin'
"""


class TestRequestConcurrency:
    """Each WebDAV operation has its own trio.CapacityLimiter."""

    @pytest.mark.trio
    async def test_origin_requests_in_flight_are_bounded(self, autojump_clock):
        """No more than the delete limit of origin requests are in flight at once."""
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
            return httpx2.Response(204)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'delete': 2})
        try:
            start = trio.current_time()
            async with trio.open_nursery() as nursery:
                for index in range(5):
                    nursery.start_soon(api.delete, 'v1/%d.bin' % index)
            elapsed = trio.current_time() - start
            statistics = api._limiter.get('delete').statistics()
        finally:
            await api.aclose()
            await raw.aclose()
        assert peak == 2
        assert elapsed == pytest.approx(0.3, abs=0.01)
        assert statistics.total_tokens == 2
        assert statistics.borrowed_tokens == 0

    @pytest.mark.trio
    async def test_upload_requests_in_flight_are_bounded(self, fs, uploader):
        """The PUT path takes a place of the upload limiter."""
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
            return httpx2.Response(201)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'upload': 2})
        try:
            async with trio.open_nursery() as nursery:
                for index in range(4):
                    nursery.start_soon(
                        uploader.upload, fs, api, 'v1/%d.bin' % index, b'data')
        finally:
            await api.aclose()
            await raw.aclose()
        assert peak == 2

    @pytest.mark.trio
    async def test_digest_requests_in_flight_are_bounded(self, autojump_clock):
        """The streamed digest GET takes a place of the get budget."""
        active = 0
        peak = 0
        digest = 'a' * 32
        location = f'https://cdn.fake-pan123.local/123-443/abcd/1-0/{digest}/c-m1'

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await trio.sleep(0.1)
            finally:
                active -= 1
            return httpx2.Response(302, headers={'Location': location})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'get': 2})
        results = []

        async def fetch(index):
            results.append(await api.digest('v1/%d.bin' % index))

        try:
            async with trio.open_nursery() as nursery:
                for index in range(4):
                    nursery.start_soon(fetch, index)
        finally:
            await api.aclose()
            await raw.aclose()
        assert results == [digest] * 4
        assert peak == 2

    @pytest.mark.trio
    async def test_digest_shares_the_get_limiter_with_get(self):
        """digest() is a GET: a slow get holds the get limiter and digest waits."""
        in_cdn = trio.Event()
        release_cdn = trio.Event()
        digest_done = trio.Event()
        md5 = 'a' * 32
        location = f'https://cdn.fake-pan123.local/123-443/abcd/1-0/{md5}/c-m1'

        async def handler(request):
            if request.url.host == 'cdn.fake-pan123.local':
                in_cdn.set()
                await release_cdn.wait()
                return httpx2.Response(200, content=b'body')
            if request.method == 'GET':
                return httpx2.Response(302, headers={'Location': location})
            raise AssertionError(f'unexpected request: {request.method} {request.url}')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'get': 1})

        async def fetch_get():
            await api.get('a.bin')

        async def fetch_digest():
            assert await api.digest('a.bin') == md5
            digest_done.set()

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(fetch_get)
                await in_cdn.wait()
                # the get limiter is full: digest() shares it and waits
                nursery.start_soon(fetch_digest)
                await trio.sleep(0)
                assert not digest_done.is_set()
                release_cdn.set()
                with trio.fail_after(1):
                    await digest_done.wait()
        finally:
            await api.aclose()
            await raw.aclose()
        assert api._limiter.get('get').borrowed_tokens == 0

    @pytest.mark.trio
    async def test_each_redirect_hop_takes_the_get_limiter(self):
        """Every request of a get() redirect chain acquires the get limiter."""
        acquires = []
        md5 = 'a' * 32
        location = f'https://cdn.fake-pan123.local/123-443/abcd/1-0/{md5}/c-m1'

        def handler(request):
            if request.url.host == 'cdn.fake-pan123.local':
                return httpx2.Response(200, content=b'body')
            return httpx2.Response(302, headers={'Location': location})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'get': 1})
        original_get = api._limiter.get

        class Recording:
            def __init__(self, name):
                self._name = name
                self._inner = original_get(name)

            async def __aenter__(self):
                acquires.append(self._name)
                return await self._inner.__aenter__()

            async def __aexit__(self, *exc_info):
                return await self._inner.__aexit__(*exc_info)

        api._limiter.get = Recording
        try:
            with trio.fail_after(1):
                assert await api.get('a.bin') == b'body'
            # the origin GET and the CDN GET are two hops, two acquisitions,
            # without re-entering the limiter while it is already held
            assert acquires == ['get', 'get']
            acquires.clear()
            with trio.fail_after(1):
                assert await api.digest('a.bin') == md5
            assert acquires == ['get']
        finally:
            api._limiter.get = original_get
            await api.aclose()
            await raw.aclose()
        assert api._limiter.get('get').borrowed_tokens == 0

    @pytest.mark.trio
    async def test_cdn_download_holds_the_get_limit(self):
        """A slow CDN body read holds the get limiter; other operations proceed."""
        in_cdn = trio.Event()
        release_cdn = trio.Event()
        digest = 'a' * 32
        get_requests = []

        async def handler(request):
            if request.url.host == 'cdn.fake-pan123.local':
                get_requests.append(request.url.path)
                if len(get_requests) == 1:
                    in_cdn.set()
                    await release_cdn.wait()
                return httpx2.Response(200, content=b'body')
            if request.method == 'GET':
                return httpx2.Response(
                    302, headers={
                        'Location': f'https://cdn.fake-pan123.local/123-443/abcd/1-0/{digest}/c-m1',
                    })
            if request.method == 'DELETE':
                return httpx2.Response(204)
            raise AssertionError(f'unexpected request: {request.method} {request.url}')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'get': 1, 'delete': 1})
        bodies = []
        second_finished = trio.Event()

        async def fetch(name):
            bodies.append(await api.get(name))
            if len(bodies) == 2:
                second_finished.set()

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(fetch, 'a.bin')
                await in_cdn.wait()
                # the get limiter is full: a second get waits for the CDN read
                nursery.start_soon(fetch, 'b.bin')
                await trio.sleep(0)
                assert not second_finished.is_set()
                # delete has a limiter of its own and is not blocked
                with trio.fail_after(1):
                    assert await api.delete('other.bin') == 204
                release_cdn.set()
                with trio.fail_after(1):
                    await second_finished.wait()
        finally:
            await api.aclose()
            await raw.aclose()
        assert bodies == [b'body', b'body']
        assert api._limiter.get('get').borrowed_tokens == 0

    @pytest.mark.trio
    async def test_operations_do_not_block_each_other(self, fs, uploader):
        """A slow operation holds only its own limiter."""
        in_upload = trio.Event()
        release_upload = trio.Event()

        async def handler(request):
            if request.method == 'PUT':
                in_upload.set()
                await release_upload.wait()
                return httpx2.Response(201)
            if request.method == 'PROPFIND':
                return httpx2.Response(207, content=b'<D:multistatus xmlns:D="DAV:"></D:multistatus>')
            raise AssertionError(f'unexpected request: {request.method} {request.url}')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'upload': 1, 'propfind': 1})
        result = None
        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(uploader.upload, fs, api, 'data.bin', b'data')
                await in_upload.wait()
                # the upload limiter is full: propfind has a limiter of its own
                with trio.fail_after(1):
                    result = await api.propfind('', 0, collection=True)
                release_upload.set()
        finally:
            await api.aclose()
            await raw.aclose()
        assert result.entries == []

    @pytest.mark.trio
    async def test_the_channel_limit_blocks_another_operation(self, fs, uploader):
        """The global lock of the channel is held across operations."""
        in_upload = trio.Event()
        release_upload = trio.Event()
        propfind_done = trio.Event()

        async def handler(request):
            if request.method == 'PUT':
                in_upload.set()
                await release_upload.wait()
                return httpx2.Response(201)
            if request.method == 'PROPFIND':
                return httpx2.Response(207, content=b'<D:multistatus xmlns:D="DAV:"></D:multistatus>')
            raise AssertionError(f'unexpected request: {request.method} {request.url}')

        async def fetch_propfind():
            await api.propfind('', 0, collection=True)
            propfind_done.set()

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'default': 1, 'upload': 2, 'propfind': 2})
        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(uploader.upload, fs, api, 'data.bin', b'data')
                await in_upload.wait()
                nursery.start_soon(fetch_propfind)
                await trio.sleep(0)
                # the operation budget has a place, the channel lock has none
                assert not propfind_done.is_set()
                release_upload.set()
                with trio.fail_after(1):
                    await propfind_done.wait()
        finally:
            await api.aclose()
            await raw.aclose()

    @pytest.mark.trio
    async def test_every_operation_takes_the_channel_lock(self, fs, uploader):
        """Every API operation acquires the channel limiter for its request."""
        acquires = []
        method = None
        md5 = 'a' * 32
        location = f'https://cdn.fake-pan123.local/123-443/abcd/1-0/{md5}/c-m1'

        async def handler(request):
            if request.url.host == 'cdn.fake-pan123.local':
                return httpx2.Response(200, content=b'body')
            if request.method == 'PROPFIND':
                return httpx2.Response(207, content=b'<D:multistatus xmlns:D="DAV:"></D:multistatus>')
            if request.method == 'MKCOL':
                return httpx2.Response(201)
            if request.method == 'GET':
                return httpx2.Response(302, headers={'Location': location})
            if request.method == 'PUT':
                return httpx2.Response(201)
            return httpx2.Response(204)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p', client=raw)
        original = api._limiter.get_default

        class Recording:
            def __init__(self):
                self._inner = original()

            async def __aenter__(self):
                acquires.append(method)
                return await self._inner.__aenter__()

            async def __aexit__(self, *exc_info):
                return await self._inner.__aexit__(*exc_info)

        api._limiter.get_default = Recording
        try:
            method = 'propfind'
            with trio.fail_after(1):
                await api.propfind('', 0, collection=True)
            method = 'mkcol'
            with trio.fail_after(1):
                await api.mkcol('v1')
            method = 'upload'
            with trio.fail_after(1):
                await uploader.upload(fs, api, 'upload.bin', b'data')
            method = 'digest'
            with trio.fail_after(1):
                assert await api.digest('v1/data.bin') == md5
            method = 'get'
            with trio.fail_after(1):
                assert await api.get('v1/data.bin') == b'body'
            method = 'delete'
            with trio.fail_after(1):
                await api.delete('v1/data.bin')
        finally:
            api._limiter.get_default = original
            await api.aclose()
            await raw.aclose()
        assert acquires == ['propfind', 'mkcol', 'upload', 'digest', 'get', 'get', 'delete']

    @pytest.mark.trio
    async def test_the_limiter_is_released_between_retries(self, autojump_clock):
        """A retry waits outside the limiter, so another request can use the slot."""
        failed_once = trio.Event()
        acquired = trio.Event()
        release = trio.Event()
        done = trio.Event()
        calls = []

        async def handler(request):
            calls.append(request.method)
            if len(calls) == 1:
                failed_once.set()
                raise httpx2.ConnectError('refused', request=request)
            return httpx2.Response(
                207, content=b'<D:multistatus xmlns:D="DAV:"></D:multistatus>')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url='http://fake-pan123.local/webdav', username='u', password='p',
            client=raw, concurrency={'propfind': 1})
        api._client.RETRY_BACKOFF = 10

        async def fetch():
            await api.propfind('', 0, collection=True)
            done.set()

        async def holder():
            await failed_once.wait()
            async with api._limiter.get('propfind'):
                acquired.set()
                await release.wait()

        with logger.mock_capture_writer() as capture:
            try:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(fetch)
                    nursery.start_soon(holder)
                    with trio.fail_after(1):
                        await acquired.wait()
                    release.set()
                    with trio.fail_after(20):
                        await done.wait()
            finally:
                await api.aclose()
                await raw.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/" failed (attempt 1/3): ConnectError: refused
"""
        assert calls == ['PROPFIND', 'PROPFIND']
        assert api._limiter.get('propfind').borrowed_tokens == 0
        assert api._limiter.get_default().borrowed_tokens == 0


class TestErrorsAndRetries:
    """Credential errors, missing base collections and the retry schedule."""

    @pytest.mark.trio
    @pytest.mark.parametrize('override', [
        {'password': 'the-wrong-password-of-the-test'},
        {'username': 'the-wrong-username-of-the-test'},
    ])
    async def test_a_wrong_credential_is_refused_with_401(self, fake_webdav, override):
        """A wrong username or password answers 401, naming no credential."""
        client = fake_webdav.api(**override)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError) as caught:
                    await client.propfind('', 0, collection=True)
        finally:
            await client.aclose()
        assert caught.value.status == 401
        for value in override.values():
            assert value not in str(caught.value)
        assert len(fake_webdav.requests) == 1
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/'
"""

    @pytest.mark.trio
    async def test_a_missing_base_collection_is_status_404(self, fake_webdav):
        """A BaseUrl the server cannot find answers 404."""
        client = fake_webdav.api(base_url='http://fake-pan123.local/missing')
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError) as caught:
                    await client.propfind('', 0, collection=True)
        finally:
            await client.aclose()
        assert caught.value.status == 404
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/missing/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/missing/'
"""

    @pytest.mark.trio
    async def test_backoff_schedule(self, fake_webdav, autojump_clock):
        """The wait before every retry is RETRY_BACKOFF of AsyncHttpClient."""
        sent = []

        def _refuse(request):
            sent.append(request.method)
            raise httpx2.ConnectError('refused', request=request)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(_refuse))
        api = Pan123WebDavApi(
            base_url=fake_webdav.base_url,
            username=fake_webdav.username, password=fake_webdav.password, client=raw)
        try:
            api._client.REQUEST_ATTEMPTS = 6
            with logger.mock_capture_writer() as capture:
                start = trio.current_time()
                with pytest.raises(Pan123WebDavError) as caught:
                    await api.propfind('')
                elapsed = trio.current_time() - start
        finally:
            await api.aclose()
            await raw.aclose()
        # 5 retries of RETRY_BACKOFF (0.5 s) for six attempts
        assert elapsed == pytest.approx(5 * api._client.RETRY_BACKOFF, abs=0.01)
        assert len(sent) == 6
        assert 'failed after 6 attempts' in str(caught.value)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 1/6): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 2/6): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 3/6): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 4/6): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 5/6): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 6/6): ConnectError: refused
"""

    @pytest.mark.trio
    async def test_attempts_are_bounded(self, fake_webdav, autojump_clock):
        """No more than REQUEST_ATTEMPTS requests of one call are sent."""
        sent = []

        def handler(request):
            sent.append(request.method)
            raise httpx2.ConnectError('refused', request=request)

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = Pan123WebDavApi(
            base_url=fake_webdav.base_url,
            username=fake_webdav.username, password=fake_webdav.password, client=raw)
        try:
            api._client.REQUEST_ATTEMPTS = 4
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError):
                    await api.propfind('')
        finally:
            await api.aclose()
            await raw.aclose()
        assert len(sent) == 4
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 1/4): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 2/4): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 3/4): ConnectError: refused
WARNING | Request to "http://fake-pan123.local/webdav" failed (attempt 4/4): ConnectError: refused
"""

    @pytest.mark.trio
    async def test_server_error_after_retries(self, api, fake_webdav, autojump_clock):
        """A repeated 500 is a Pan123WebDavError carrying the status."""
        api._client.REQUEST_ATTEMPTS = 2
        fake_webdav.fail_next_requests = 10
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.propfind('', 0, collection=True)
        assert caught.value.status == 500
        assert len(fake_webdav.requests) == 2
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/" failed (attempt 1/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/'
WARNING | Request to "http://fake-pan123.local/webdav/" failed (attempt 2/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/'
"""
