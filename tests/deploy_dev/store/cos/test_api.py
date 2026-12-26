from alasio.logger import logger

"""
The COS API layer against the fake COS service.

These tests pin CosApi: the construction and urls, ListObjectsV2 pagination,
HEAD, GET, a single PUT, DELETE, the error mapping and the shared retry policy
of AsyncHttpClient. The binding to a workspace prefix and the ObjectStore
semantics are tested in test_store.py.
"""

import hashlib
import time

# httpx2 resolves the version of its transport with importlib.metadata at import
# time, and the in-memory filesystem of these tests cannot answer that call:
# the transport is imported here, while the disk of the process is still real
import httpcore2  # noqa: F401
import httpx2
import pytest
import trio
import trio.testing

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store.cos import DEFAULT_CONCURRENCY, CosApi, CosError, CosStore
from alasio.deploy_dev.store.cos.utils import CONNECT_TIMEOUT, DEFAULT_TIMEOUT
from alasio.ext.path.atomic_trio import AtomicFile
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

BUCKET = 'alasio-test-1250000000'
REGION = 'ap-shanghai'
PREFIX = 'pack/Author_Repo_master/'
ENDPOINT = 'http://fake-cos.local:9000'


@pytest.fixture
async def api(fake_cos):
    """
    An API client of the fake service.

    Yields:
        CosApi: The API, closed when the test ends
    """
    client = make_api(fake_cos)
    try:
        yield client
    finally:
        await client.aclose()


def make_api(fake_cos, **kwargs):
    """
    Build an API client of the fake service.

    Args:
        fake_cos (FakeCos): The service the API talks to
        **kwargs: Overrides of the constructor arguments (client, secret_key, ...)

    Returns:
        CosApi: The API
    """
    arguments = dict(
        bucket=BUCKET,
        region=REGION,
        secret_id=fake_cos.secret_id,
        secret_key=fake_cos.secret_key,
        endpoint=ENDPOINT,
        client=AsyncHttpClient(fake_cos.client()),
    )
    arguments.update(kwargs)
    return CosApi(**arguments)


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

    async def put(self, fs, api, key, data, **kwargs):
        """
        Upload a content under a bucket key of the API.

        Args:
            fs: The in-memory filesystem of the test
            api (CosApi): The API to upload to
            key (str): Full key of the object in the bucket
            data (bytes): Content of the object
            **kwargs: Extra arguments of CosApi.put()

        Returns:
            ObjectInfo: What the server reports about the object
        """
        path = self.file(fs, data)
        return await api.put(key, path, len(data), hashlib.md5(data).hexdigest(), **kwargs)


@pytest.fixture
def uploader():
    """
    Returns:
        Uploader: The helper that writes and uploads a content
    """
    return Uploader()


class TestConstruction:
    """The constructor, its validation and the URL builders."""

    @pytest.mark.trio
    async def test_attributes_and_url_escaping(self):
        """The URL escapes every segment and keeps the root path."""
        api = CosApi(BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT)
        try:
            assert api.bucket == BUCKET
            assert api.region == REGION
            assert api.scheme == 'http'
            assert api.host == 'fake-cos.local'
            assert api.port == 9000
            assert api.authority == 'fake-cos.local:9000'
            assert api.timeout == DEFAULT_TIMEOUT
            assert DEFAULT_TIMEOUT == 120.0
            assert str(api._url(PREFIX + 'v1/中文 目录/a+b.txt')) == (
                'http://fake-cos.local:9000/'
                'pack/Author_Repo_master/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
            )
            assert str(api._url('')) == 'http://fake-cos.local:9000/'
            assert api._describe('') == BUCKET
        finally:
            await api.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('override, message', [
        ({'bucket': ''}, 'bucket is empty'),
        ({'region': ''}, 'region is empty'),
        ({'endpoint': 'ftp://host'}, 'http or https'),
        ({'endpoint': 'https://host/path'}, 'must not carry a path'),
        ({'concurrency': 0}, 'concurrency'),
        ({'concurrency': -1}, 'concurrency'),
        ({'concurrency': 'many'}, 'concurrency'),
    ])
    async def test_init_validation(self, override, message):
        """An unusable argument is a ValueError before any request."""
        arguments = dict(
            bucket=BUCKET, region=REGION, secret_id='AKID', secret_key='SECRET', endpoint=ENDPOINT)
        arguments.update(override)
        with pytest.raises(ValueError, match=message):
            CosApi(**arguments)

    @pytest.mark.trio
    async def test_concurrency_sets_the_channel_limiter(self):
        """The concurrency bounds every operation by the same limiter."""
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, concurrency=3)
        try:
            assert api.concurrency == 3
            default = api._limiter.get_default()
            assert default.total_tokens == 3
            assert api._limiter.get('default') is default
        finally:
            await api.aclose()
        default_api = CosApi(BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT)
        try:
            assert default_api.concurrency == DEFAULT_CONCURRENCY['default']
            assert default_api._limiter.get_default().total_tokens == DEFAULT_CONCURRENCY['default']
        finally:
            await default_api.aclose()

    @pytest.mark.trio
    async def test_timeout_configures_every_request(self, fs):
        """The timeout is the read/write budget of PUT and the other requests."""
        timeouts = []
        data = b'timed transfer'

        def handler(request):
            timeouts.append((request.method, request.extensions['timeout']))
            if request.method == 'HEAD':
                return httpx2.Response(200, headers={
                    'Content-Length': str(len(data)),
                    'ETag': '"%s"' % hashlib.md5(data).hexdigest(),
                })
            if request.method == 'PUT':
                return httpx2.Response(
                    200, headers={'ETag': '"%s"' % hashlib.md5(data).hexdigest()})
            if request.method == 'DELETE':
                return httpx2.Response(204)
            return httpx2.Response(200, content=data)

        fs.create_file('/timed.bin', contents=data)
        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw,
            timeout=321)
        try:
            assert api.timeout == 321.0
            await api.get('v1/data.bin')
            await api.head('v1/data.bin')
            await api.put(
                'v1/data.bin', '/timed.bin', len(data), hashlib.md5(data).hexdigest())
            await api.delete('v1/data.bin')
        finally:
            await api.aclose()
            await raw.aclose()
        expected = {
            'connect': CONNECT_TIMEOUT,
            'read': 321.0,
            'write': 321.0,
            'pool': CONNECT_TIMEOUT,
        }
        assert timeouts == [
            ('GET', expected),
            ('HEAD', expected),
            ('PUT', expected),
            ('DELETE', expected),
        ]

    @pytest.mark.trio
    async def test_prepare_signs_the_host_and_the_token(self):
        """The prepared headers carry the Host, the token and the Authorization."""
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', token='SESSION', endpoint=ENDPOINT,
            clock=lambda: 1761470000)
        try:
            url, headers = api._prepare('GET', PREFIX + 'v1/data.bin')
            assert url == 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin'
            assert headers['Host'] == 'fake-cos.local:9000'
            assert headers['X-Cos-Security-Token'] == 'SESSION'
            assert 'x-cos-security-token' in headers['Authorization']
            assert 'AKID' in headers['Authorization']
            assert 'SECRET' not in headers['Authorization']
            root_url, root_headers = api._prepare('GET', '')
            assert root_url == 'http://fake-cos.local:9000/'
            assert root_headers['Host'] == 'fake-cos.local:9000'
        finally:
            await api.aclose()

    @pytest.mark.trio
    async def test_the_standard_port_is_dropped(self):
        """yarl drops the default port of the scheme from the url and the Host."""
        for scheme, port in (('https', 443), ('http', 80)):
            api = CosApi(
                BUCKET, REGION, 'AKID', 'SECRET', endpoint=f'{scheme}://h.example:{port}')
            try:
                assert api.authority == 'h.example'
                url, headers = api._prepare('GET', 'v1/data.bin')
                assert url == f'{scheme}://h.example/v1/data.bin'
                assert headers['Host'] == 'h.example'
            finally:
                await api.aclose()

    @pytest.mark.trio
    async def test_ipv6_host(self):
        """An ipv6 endpoint keeps its brackets in the authority."""
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint='http://[::1]:9000')
        try:
            assert api.authority == '[::1]:9000'
            url, _headers = api._prepare('GET', 'v1/data.bin')
            assert url == 'http://[::1]:9000/v1/data.bin'
        finally:
            await api.aclose()


class TestList:
    """ListObjectsV2 and its pagination."""

    @pytest.mark.trio
    async def test_list_page_returns_one_page(self, fs, api, uploader):
        """A single request answers one page with its truncation and token."""
        for index in range(5):
            await uploader.put(fs, api, PREFIX + 'v1/f%d.bin' % index, b'x' * (index + 1))
        first = await api.list_page(PREFIX, page_size=2)
        assert [entry.key for entry in first.entries] == [
            PREFIX + 'v1/f0.bin', PREFIX + 'v1/f1.bin']
        assert first.truncated is True
        assert first.next_token
        assert abs(first.server_date - time.time()) < 60
        second = await api.list_page(
            PREFIX, page_size=2, continuation_token=first.next_token)
        assert [entry.key for entry in second.entries] == [
            PREFIX + 'v1/f2.bin', PREFIX + 'v1/f3.bin']
        assert second.truncated is True
        assert second.next_token and second.next_token != first.next_token
        third = await api.list_page(
            PREFIX, page_size=2, continuation_token=second.next_token)
        assert [entry.key for entry in third.entries] == [PREFIX + 'v1/f4.bin']
        assert third.truncated is False
        assert third.next_token == ''

    @pytest.mark.trio
    @pytest.mark.parametrize('bad', [0, -1, 'many'])
    async def test_list_page_rejects_an_unusable_page_size(self, api, bad):
        """A page size must be a positive integer."""
        with pytest.raises(ValueError, match='page size'):
            await api.list_page(PREFIX, page_size=bad)

    @pytest.mark.trio
    async def test_list_reports_progress_before_each_page(
            self, fs, api, uploader, fake_cos):
        """The callback runs right before each page request."""
        for index in range(5):
            await uploader.put(fs, api, PREFIX + 'v1/f%d.bin' % index, b'x' * (index + 1))
        start = len(fake_cos.requests)
        events = []

        def on_progress():
            events.append(len(fake_cos.requests) - start)

        listing = await api.list(PREFIX, page_size=2, on_progress=on_progress)
        assert len(listing.entries) == 5
        # one callback before each of the three pages, none after a request sent
        assert events == [0, 1, 2]

    @pytest.mark.trio
    async def test_list_pagination(self, fs, api, uploader, fake_cos):
        """A listing larger than a page is followed with the continuation token."""
        expected = []
        for index in range(5):
            key = PREFIX + 'v1/f%d.bin' % index
            await uploader.put(fs, api, key, b'x' * (index + 1))
            expected.append(key)
        listing = await api.list(PREFIX, page_size=2)
        assert sorted(entry.key for entry in listing.entries) == expected
        assert abs(listing.server_date - time.time()) < 60
        # five objects, two per page: three requests
        assert len([request for request in fake_cos.requests if request[0] == 'GET']) == 3

    @pytest.mark.trio
    async def test_list_reports_size_etag_time_and_server_date(self, fs, api, uploader):
        """A listing carries the size, ETag, LastModified and Date of the service."""
        before = time.time()
        data = b'listed object'
        await uploader.put(fs, api, PREFIX + 'v1/data.bin', data)
        listing = await api.list(PREFIX)
        assert [entry.key for entry in listing.entries] == [PREFIX + 'v1/data.bin']
        entry = listing.entries[0]
        assert entry.size == len(data)
        assert entry.etag == hashlib.md5(data).hexdigest()
        assert before - 60 <= entry.last_modified <= time.time() + 60
        assert abs(listing.server_date - time.time()) < 60
        assert 0 <= listing.server_date - entry.last_modified <= 300

    @pytest.mark.trio
    async def test_list_is_recursive_without_a_delimiter(self, fs, api, uploader):
        """One listing returns the root file and the deep keys at once."""
        for relative in ('manifest.json', 'packrepo/aaaaaaaa/full.pack'):
            await uploader.put(fs, api, PREFIX + relative, relative.encode())
        listing = await api.list(PREFIX)
        assert sorted(entry.key for entry in listing.entries) == [
            PREFIX + 'manifest.json', PREFIX + 'packrepo/aaaaaaaa/full.pack']
        response = await api._request(
            'GET', '',
            params={'list-type': '2', 'prefix': PREFIX, 'delimiter': '/'},
        )
        text = response.content.decode('utf-8')
        assert '<Key>' in text and 'manifest.json' in text
        assert 'full.pack' not in text
        assert '<CommonPrefixes>' in text

    @pytest.mark.trio
    async def test_list_of_a_missing_prefix_is_empty(self, api):
        """A prefix that does not exist is an empty answer with the server clock."""
        listing = await api.list(PREFIX + 'never-published/')
        assert listing.entries == []
        assert abs(listing.server_date - time.time()) < 60

    @pytest.mark.trio
    async def test_a_prefix_needing_an_escape_lists_its_objects(self, fs, api, uploader):
        """A prefix with a space and non-ascii characters filters correctly."""
        key = PREFIX + '中文 目录/v1/data.bin'
        data = b'in a folder with a space'
        await uploader.put(fs, api, key, data)
        listing = await api.list(PREFIX + '中文 目录/')
        assert [entry.key for entry in listing.entries] == [key]

    @pytest.mark.trio
    async def test_a_token_that_does_not_advance_is_refused(self, fs, api, uploader, fake_cos):
        """A page that names the token it was asked with ends the walk."""
        await uploader.put(fs, api, PREFIX + 'v1/a.bin', b'a')
        fake_cos.repeat_token = 'the-same-page'
        with pytest.raises(CosError) as caught:
            await api.list(PREFIX, page_size=2)
        assert 'continuation token' in str(caught.value)
        # the first page and the refused second one, not a loop
        assert len([request for request in fake_cos.requests if request[0] == 'GET']) == 2

    @pytest.mark.trio
    async def test_a_truncated_page_without_a_token_is_a_broken_answer(self, api):
        """A truncated listing without NextContinuationToken cannot be followed."""
        response = httpx2.Response(
            200, content=b'<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>')
        with pytest.raises(CosError, match='NextContinuationToken'):
            api._parse_listing(response)

    @pytest.mark.trio
    async def test_malformed_xml_is_a_store_error(self, api):
        """A listing body that is not XML is a CosError, not a parse exception."""
        response = httpx2.Response(200, content=b'<not-xml')
        with pytest.raises(CosError, match='malformed xml'):
            api._parse_listing(response)

    @pytest.mark.trio
    async def test_a_missing_bucket_is_a_cos_error_with_the_code(self, api, fake_cos):
        """The API reports the 404 of a missing bucket as a status and a code."""
        fake_cos.bucket_missing = True
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await api.list(PREFIX)
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchBucket'


class TestObjects:
    """HEAD, GET, PUT and DELETE of one object."""

    @pytest.mark.trio
    async def test_put_get_head_delete(self, fs, api, uploader, fake_cos):
        """The bytes, ETag, checksum and metadata of one object round-trip."""
        data = b'\x00\x01hello world' * 100
        key = PREFIX + 'v1/data.bin'
        info = await uploader.put(
            fs, api, key, data,
            content_type='application/json', cache_control='no-cache')
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum
        assert await api.get(key) == data
        head = await api.head(key)
        assert head.size == len(data)
        assert head.md5 == info.md5
        assert head.checksum == info.checksum
        assert abs(head.last_modified - time.time()) < 60
        written = fake_cos.get(key)
        assert written.data == data
        assert written.content_type == 'application/json'
        assert written.cache_control == 'no-cache'
        assert await api.delete(key) == 204
        assert fake_cos.get(key) is None

    @pytest.mark.trio
    async def test_empty_object(self, fs, api, uploader):
        """A zero byte object is a valid object."""
        key = PREFIX + 'v1/empty.bin'
        info = await uploader.put(fs, api, key, b'')
        assert info.size == 0
        assert await api.get(key) == b''

    @pytest.mark.trio
    async def test_default_content_type(self, fs, api, uploader, fake_cos):
        """An object without a declared type is an octet stream."""
        key = PREFIX + 'v1/data.pack'
        await uploader.put(fs, api, key, b'pack')
        assert fake_cos.get(key).content_type == 'application/octet-stream'

    @pytest.mark.trio
    async def test_get_missing_is_a_cos_error_with_the_code(self, api):
        """The API raises the 404 of a missing key as CosError, not ObjectNotFound."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await api.get(PREFIX + 'v1/missing.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin'
"""
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchKey'

    @pytest.mark.trio
    async def test_head_missing_is_a_cos_error_with_the_status(self, api):
        """A HEAD of a missing key carries the status; its body is empty."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await api.head(PREFIX + 'v1/missing.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin'
"""
        assert caught.value.status == 404
        assert caught.value.code is None

    @pytest.mark.trio
    async def test_delete_missing_is_a_success(self, api):
        """DELETE of a missing key answers 204, as COS does (deletion is idempotent)."""
        assert await api.delete(PREFIX + 'v1/missing.bin') == 204

    @pytest.mark.trio
    async def test_a_broken_content_length_is_a_store_error(self, fs, api, uploader, fake_cos):
        """A HEAD that answers a length that is not a number is a failed read."""
        key = PREFIX + 'v1/data.bin'
        await uploader.put(fs, api, key, b'data')
        fake_cos.bad_length_keys = {key}
        with pytest.raises(CosError) as caught:
            await api.head(key)
        assert 'unusable Content-Length' in str(caught.value)
        assert 'not-a-number' in str(caught.value)

    @pytest.mark.trio
    async def test_the_crc64_of_known_content_is_reported(self, fs, api, uploader):
        """The checksum header is the decimal CRC-64/XZ of the stored content."""
        info = await uploader.put(fs, api, PREFIX + 'v1/known.bin', b'hello world')
        assert info.md5 == hashlib.md5(b'hello world').hexdigest()
        assert info.checksum == '5981764153023615706'
        head = await api.head(PREFIX + 'v1/known.bin')
        assert head.checksum == '5981764153023615706'

    @pytest.mark.trio
    async def test_overwrite_reports_the_md5_and_checksum_of_the_new_content(
            self, fs, api, uploader):
        """A single PUT reports the ETag MD5 and CRC64 of the stored bytes."""
        first = await uploader.put(fs, api, PREFIX + 'v1/data.bin', b'first')
        second = await uploader.put(fs, api, PREFIX + 'v1/data.bin', b'second')
        assert first.md5 == hashlib.md5(b'first').hexdigest()
        assert second.md5 == hashlib.md5(b'second').hexdigest()
        assert first.md5 != second.md5
        assert first.checksum != second.checksum
        assert await api.get(PREFIX + 'v1/data.bin') == b'second'

    @pytest.mark.trio
    async def test_put_of_a_large_object_reports_the_whole_object(
            self, fs, api, uploader):
        """An object larger than a megabyte is uploaded and reported whole."""
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await uploader.put(fs, api, PREFIX + 'v1/large.pack', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        head = await api.head(PREFIX + 'v1/large.pack')
        assert head.size == len(data)
        assert head.md5 == info.md5

    @pytest.mark.trio
    async def test_a_large_upload_never_reads_the_object_back(
            self, fs, api, uploader, fake_cos):
        """An upload costs one PUT and no GET at all."""
        start = len(fake_cos.requests)
        data = b'no read back ' * (1 << 17)
        assert len(data) > (1 << 20)
        await uploader.put(fs, api, PREFIX + 'v1/large.pack', data)
        assert [request[0] for request in fake_cos.requests[start:]] == ['PUT']

    @pytest.mark.trio
    @pytest.mark.parametrize('segment', [
        'a#b.txt', 'a?b.txt', 'a%b.txt', 'a&b.txt', 'a=b.txt', 'a b.txt',
        'a+b.txt', '中文 目录.bin',
    ])
    async def test_a_key_needing_an_escape_roundtrips(
            self, fs, api, uploader, segment):
        """A key of reserved or non-ascii characters is stored under that very key."""
        relative = f'v1/{segment}'
        data = ('content of ' + segment).encode('utf-8')
        info = await uploader.put(fs, api, PREFIX + relative, data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await api.get(PREFIX + relative) == data

    @pytest.mark.trio
    async def test_object_headers_reach_the_bucket(self, fs, api, uploader):
        """Content-Type and Cache-Control are stored on the object."""
        await uploader.put(
            fs, api, PREFIX + 'manifest.json', b'{}',
            content_type='application/json; charset=utf-8', cache_control='no-cache')
        response = await api._request('HEAD', PREFIX + 'manifest.json')
        assert response.headers['Content-Type'] == 'application/json; charset=utf-8'
        assert response.headers['Cache-Control'] == 'no-cache'

    @pytest.mark.trio
    async def test_an_etag_missing_from_put_costs_one_head(self, fs, uploader):
        """A PUT answer without an ETag is completed by a HEAD of the object."""
        data = b'no etag in the put answer'
        path = '/no-etag.bin'
        fs.create_file(path, contents=data)
        seen = []

        def handler(request):
            seen.append((request.method, request.url.path))
            if request.method == 'PUT':
                return httpx2.Response(200, headers={'Date': 'Thu, 06 Nov 2026 19:39:59 GMT'})
            return httpx2.Response(
                200, headers={
                    'Content-Length': str(len(data)),
                    'ETag': '"%s"' % hashlib.md5(data).hexdigest(),
                    'Date': 'Thu, 06 Nov 2026 19:39:59 GMT',
                    'x-cos-hash-crc64ecma': '42',
                })

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw)
        try:
            info = await api.put(
                PREFIX + 'v1/data.bin', path, len(data), hashlib.md5(data).hexdigest())
        finally:
            await api.aclose()
            await raw.aclose()
        assert [method for method, _path in seen] == ['PUT', 'HEAD']
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum == '42'


class TestPutValidation:
    """The caller errors and the server refusal of a PUT."""

    @pytest.mark.trio
    async def test_md5_must_be_hex(self, fs, api, fake_cos):
        """A MD5 that is not a hex string is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(CosError) as caught:
            await api.put(PREFIX + 'v1/data.bin', '/data.bin', 4, 'not-a-md5')
        assert 'not a hex string' in str(caught.value)
        assert fake_cos.requests == []

    @pytest.mark.trio
    async def test_size_mismatch_is_refused_before_the_request(self, fs, api, fake_cos):
        """A declared size that is not the size of the file is refused up front."""
        data = b'x' * 100
        fs.create_file('/short.bin', contents=data)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await api.put(
                    PREFIX + 'v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest())
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/short.bin" failed (attempt 1/3): CosError: Size of "pack/Author_Repo_master/v1/short.bin" is declared 10 bytes, the file has 100
"""
        assert 'declared 10 bytes' in str(caught.value)
        assert fake_cos.requests == []

    @pytest.mark.trio
    async def test_negative_size_is_refused(self, fs, api):
        """A negative declared size is refused before opening the file."""
        with pytest.raises(CosError, match='negative'):
            await api.put(PREFIX + 'v1/data.bin', '/missing.bin', -1, '0' * 32)

    @pytest.mark.trio
    async def test_put_beyond_the_limit(self, fs, api):
        """An object larger than a single PUT is refused before the request."""
        api.MAX_PUT_SIZE = 10
        fs.create_file('/big.bin', contents=b'x' * 100)
        with pytest.raises(CosError, match='single PUT'):
            await api.put(PREFIX + 'v1/big.bin', '/big.bin', 100, '0' * 32)

    @pytest.mark.trio
    async def test_mismatch_is_refused_and_nothing_is_written(self, fs, api, fake_cos):
        """A wrong MD5 answers 400 BadDigest and the object does not exist."""
        data = b'the bytes that are sent'
        path = '/wrong-md5.bin'
        fs.create_file(path, contents=data)
        key = PREFIX + 'v1/wrong.bin'
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await api.put(key, path, len(data), '0' * 32)
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin" failed (attempt 1/1): HTTPStatusError: Client error '400 Bad Request' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin'
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin" failed (attempt 1/3): HTTPStatusError: Client error '400 Bad Request' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin'
"""
        assert caught.value.status == 400
        assert caught.value.code == 'BadDigest'
        assert 'local file changed' in str(caught.value)
        assert fake_cos.get(key) is None


class TestPutProgress:
    """The upload progress callback of a PUT."""

    @pytest.mark.trio
    async def test_on_progress_runs_once_before_the_first_put(
            self, fs, api, uploader, fake_cos, autojump_clock):
        """A retried PUT reports the upload once, right before the first request."""
        fake_cos.fail_next_puts = 1
        data = b'retried body'
        calls = []
        with logger.mock_capture_writer() as capture:
            info = await uploader.put(
                fs, api, PREFIX + 'v1/data.bin', data,
                on_progress=lambda: calls.append(len(fake_cos.requests)))
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/1): ReadTimeout: the fake service dropped the connection
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ReadTimeout: the fake service dropped the connection
"""
        assert info.md5 == hashlib.md5(data).hexdigest()
        puts = [request for request in fake_cos.requests if request[0] == 'PUT']
        assert len(puts) == 2
        assert calls == [0]

    @pytest.mark.trio
    async def test_on_progress_waits_for_the_channel_limiter(self, fs):
        """The callback runs after the limiter admits the request."""
        data = b'payload'
        md5 = hashlib.md5(data).hexdigest()
        started = trio.Event()
        release = trio.Event()
        reports = []

        async def handler(request):
            started.set()
            await release.wait()
            return httpx2.Response(200, headers={'ETag': '"%s"' % md5})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw,
            concurrency=1)
        fs.create_file('/a.bin', contents=data)
        fs.create_file('/b.bin', contents=data)

        async def put(name):
            await api.put(
                'v1/%s.bin' % name, '/%s.bin' % name, len(data), md5,
                on_progress=lambda: reports.append(name))

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(put, 'a')
                await started.wait()
                assert reports == ['a']
                nursery.start_soon(put, 'b')
                await trio.testing.wait_all_tasks_blocked()
                assert reports == ['a']
                release.set()
        finally:
            await api.aclose()
            await raw.aclose()
        assert reports == ['a', 'b']

    @pytest.mark.trio
    async def test_on_progress_runs_before_the_local_file_is_checked(self, fs, api, fake_cos):
        """The callback fires before the local file is opened and checked."""
        data = b'x' * 100
        fs.create_file('/short.bin', contents=data)
        calls = []
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError, match='declared 10 bytes'):
                await api.put(
                    PREFIX + 'v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest(),
                    on_progress=lambda: calls.append(True))
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/short.bin" failed (attempt 1/3): CosError: Size of "pack/Author_Repo_master/v1/short.bin" is declared 10 bytes, the file has 100
"""
        assert calls == [True]
        assert fake_cos.requests == []


class TestRequestProgress:
    """The request progress callbacks of HEAD and DELETE."""

    @pytest.mark.trio
    async def test_on_progress_runs_before_the_head(self, fs, api, uploader, fake_cos):
        """The HEAD callback fires right before the request reaches the service."""
        key = PREFIX + 'v1/data.bin'
        await uploader.put(fs, api, key, b'data')
        start = len(fake_cos.requests)
        calls = []
        await api.head(key, on_progress=lambda: calls.append(len(fake_cos.requests)))
        assert calls == [start]
        assert fake_cos.requests[start][0] == 'HEAD'

    @pytest.mark.trio
    async def test_on_progress_runs_once_before_a_retried_delete(
            self, api, fake_cos, autojump_clock, monkeypatch):
        """A retried DELETE reports the request once, before the first attempt."""
        original = api._client.request_once
        attempts = []

        async def flaky(method, url, **kwargs):
            attempts.append(method)
            if len(attempts) == 1:
                raise httpx2.ConnectError('dropped')
            return await original(method, url, **kwargs)

        monkeypatch.setattr(api._client, 'request_once', flaky)
        calls = []
        with logger.mock_capture_writer() as capture:
            assert await api.delete(
                PREFIX + 'v1/data.bin',
                on_progress=lambda: calls.append(len(fake_cos.requests))) == 204
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ConnectError: dropped
"""
        assert attempts == ['DELETE', 'DELETE']
        assert calls == [0]
        assert fake_cos.requests[0][0] == 'DELETE'


class TestRequestConcurrency:
    """Every request of the API shares one channel-wide limiter."""

    @pytest.mark.trio
    async def test_every_operation_shares_the_channel_limiter(self):
        """GET and DELETE running together never exceed the concurrency."""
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
            if request.method == 'DELETE':
                return httpx2.Response(204)
            return httpx2.Response(200, content=b'body')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw, concurrency=2)
        try:
            async with trio.open_nursery() as nursery:
                for index in range(4):
                    nursery.start_soon(api.get, 'v1/%d.bin' % index)
                    nursery.start_soon(api.delete, 'v1/%d.bin' % index)
        finally:
            await api.aclose()
            await raw.aclose()
        assert peak == 2
        assert api._limiter.get_default().borrowed_tokens == 0

    @pytest.mark.trio
    async def test_put_attempts_share_the_channel_limiter(self, fs, uploader):
        """Concurrent PUTs are bounded by the same limiter as the other verbs."""
        data = b'payload'
        md5 = hashlib.md5(data).hexdigest()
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
            return httpx2.Response(200, headers={'ETag': '"%s"' % md5})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw, concurrency=2)
        try:
            async with trio.open_nursery() as nursery:
                for index in range(4):
                    nursery.start_soon(uploader.put, fs, api, 'v1/%d.bin' % index, data)
        finally:
            await api.aclose()
            await raw.aclose()
        assert peak == 2
        assert api._limiter.get_default().borrowed_tokens == 0

    @pytest.mark.trio
    async def test_the_limiter_is_released_between_retries(self, autojump_clock):
        """A retry waits outside the limiter, so another request can use the slot."""
        failed_once = trio.Event()
        acquired = trio.Event()
        release = trio.Event()
        calls = []

        async def handler(request):
            calls.append(request.method)
            if len(calls) == 1:
                failed_once.set()
                raise httpx2.ConnectError('refused', request=request)
            return httpx2.Response(200, content=b'body')

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw, concurrency=1)
        api._client.RETRY_BACKOFF = 10
        done = trio.Event()

        async def fetch():
            await api.get('v1/data.bin')
            done.set()

        async def holder():
            await failed_once.wait()
            async with api._limiter.get_default():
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
WARNING | Request to "http://fake-cos.local:9000/v1/data.bin" failed (attempt 1/3): ConnectError: refused
"""
        assert calls == ['GET', 'GET']
        assert api._limiter.get_default().borrowed_tokens == 0


class TestRetry:
    """The shared retry policy of AsyncHttpClient, with a fresh body per attempt."""

    @pytest.mark.trio
    async def test_the_retry_policy_is_the_shared_one_of_async_http_client(self, api):
        """The API inherits the retry loop, policy and log of AsyncHttpClient."""
        assert api._client.REQUEST_ATTEMPTS == AsyncHttpClient.REQUEST_ATTEMPTS
        assert api._client.RETRY_BACKOFF == AsyncHttpClient.RETRY_BACKOFF
        assert type(api._client).retry is AsyncHttpClient.retry
        assert type(api._client)._log_attempt_failure is AsyncHttpClient._log_attempt_failure
        assert not hasattr(CosApi, 'retry_wait')
        assert not hasattr(CosStore, 'retry_wait')
        assert not hasattr(CosStore, 'ATTEMPTS')

    @pytest.mark.trio
    async def test_put_retries_after_a_dropped_connection(self, fs, api, uploader, fake_cos):
        """The server drops the first PUT, the second one writes the full body."""
        fake_cos.fail_next_puts = 1
        data = b'retried body' * 1000
        key = PREFIX + 'v1/data.bin'
        with logger.mock_capture_writer() as capture:
            info = await uploader.put(fs, api, key, data)
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/1): ReadTimeout: the fake service dropped the connection
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ReadTimeout: the fake service dropped the connection
"""
        assert info.size == len(data)
        assert await api.get(key) == data
        puts = [request for request in fake_cos.requests if request[0] == 'PUT']
        assert len(puts) == 2
        assert [len(request[3]) for request in puts] == [len(data), len(data)]

    @pytest.mark.trio
    async def test_the_retry_sends_the_whole_file(self, fs, autojump_clock):
        """The body of every attempt is the whole file."""
        data = b'x' * 5000
        fs.create_file('/retry.bin', contents=data)
        bodies = []

        def handler(request):
            bodies.append(len(request.read()))
            if len(bodies) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(
                200, headers={'ETag': '"%s"' % hashlib.md5(data).hexdigest()})

        raw = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        api = CosApi(
            BUCKET, REGION, 'AKID', 'SECRET', endpoint=ENDPOINT, client=raw)
        with logger.mock_capture_writer() as capture:
            try:
                info = await api.put(
                    PREFIX + 'v1/data.bin', '/retry.bin', len(data), hashlib.md5(data).hexdigest())
            finally:
                await api.aclose()
                await raw.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/1): ReadTimeout: read timed out
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ReadTimeout: read timed out
"""
        assert bodies == [len(data), len(data)]
        assert info.size == len(data)

    @pytest.mark.trio
    async def test_the_client_retry_would_send_an_empty_body(self, fs, autojump_clock):
        """AsyncHttpClient.request() reuses the body, and the second attempt is empty.

        This is the hazard the API avoids for PUT by passing attempts=1 inside
        the attempt callback of AsyncHttpClient.retry().
        """
        data = b'x' * 5000
        fs.create_file('/client-retry.bin', contents=data)
        bodies = []

        def handler(request):
            bodies.append(len(request.read()))
            if len(bodies) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(200)

        client = AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
        with logger.mock_capture_writer() as capture:
            try:
                async with await AtomicFile.open('/client-retry.bin', 'rb') as f:
                    await client.request(
                        'PUT', 'http://h.example/k',
                        content=f.read_chunks(),
                        headers={'Content-Length': str(len(data))}, attempts=2)
            finally:
                await client.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://h.example/k" failed (attempt 1/2): ReadTimeout: read timed out
"""
        assert bodies == [len(data), 0]

    @pytest.mark.trio
    async def test_a_status_error_is_not_retried(self, fake_cos):
        """A refused response is the answer of the server, not a blip to retry."""
        api = make_api(fake_cos)
        with logger.mock_capture_writer() as capture:
            try:
                fake_cos.fail_next_requests = 2
                with pytest.raises(CosError) as caught:
                    await api.list(PREFIX)
            finally:
                await api.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Server error '500 Internal Server Error' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 500
        assert caught.value.code == 'InternalError'
        assert len(fake_cos.requests) == 1

    @pytest.mark.trio
    async def test_backoff_schedule(self, autojump_clock, fake_cos):
        """The wait before every retry is RETRY_BACKOFF of AsyncHttpClient."""
        sent = []

        def handler(request):
            sent.append(request.method)
            raise httpx2.ConnectError('refused', request=request)

        client = AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
        api = make_api(fake_cos, client=client)
        with logger.mock_capture_writer() as capture:
            try:
                api._client.REQUEST_ATTEMPTS = 6
                start = trio.current_time()
                with pytest.raises(CosError) as caught:
                    await api.list(PREFIX)
                elapsed = trio.current_time() - start
            finally:
                await api.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 2/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 3/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 4/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 5/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 6/6): ConnectError: refused
"""
        # 5 retries of RETRY_BACKOFF (0.5 s) for six attempts
        assert elapsed == pytest.approx(5 * AsyncHttpClient.RETRY_BACKOFF, abs=0.01)
        assert len(sent) == 6
        assert 'failed after 6 attempts' in str(caught.value)

    @pytest.mark.trio
    async def test_attempts_are_bounded(self, autojump_clock, fake_cos):
        """No more than REQUEST_ATTEMPTS requests of one call are sent."""
        sent = []

        def handler(request):
            sent.append(request.method)
            raise httpx2.ConnectError('refused', request=request)

        client = AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
        api = make_api(fake_cos, client=client)
        with logger.mock_capture_writer() as capture:
            try:
                api._client.REQUEST_ATTEMPTS = 4
                with pytest.raises(CosError):
                    await api.list(PREFIX)
            finally:
                await api.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 2/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 3/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 4/4): ConnectError: refused
"""
        assert len(sent) == 4


class TestErrors:
    """A refused answer carries the status and the code of the service."""

    @pytest.mark.trio
    async def test_bad_secret_is_a_signature_error(self, fake_cos):
        """A wrong SecretKey answers 403 SignatureDoesNotMatch."""
        api = make_api(fake_cos, secret_key='WRONG-SECRET')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(CosError) as caught:
                    await api.list(PREFIX)
            finally:
                await api.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '403 Forbidden' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 403
        assert caught.value.code == 'SignatureDoesNotMatch'
        assert 'WRONG-SECRET' not in str(caught.value)

    @pytest.mark.trio
    async def test_bad_secret_id_is_a_signature_error(self, fake_cos):
        """A SecretId the service does not know is refused with InvalidAccessKeyId."""
        api = make_api(fake_cos, secret_id='AKIDOTHER')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(CosError) as caught:
                    await api.list(PREFIX)
            finally:
                await api.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '403 Forbidden' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 403
        assert caught.value.code == 'InvalidAccessKeyId'


class TestUrl:
    """The url of a request, as the server receives it."""

    @pytest.mark.trio
    async def test_path_is_escaped(self, fs, api, uploader, fake_cos):
        """Every segment of a key is escaped down to the unreserved set."""
        await uploader.put(fs, api, PREFIX + 'v1/a+b c/中文.txt', b'x')
        method, path, _headers, _body = fake_cos.requests[0]
        assert method == 'PUT'
        assert path == '/pack/Author_Repo_master/v1/a%2Bb%20c/%E4%B8%AD%E6%96%87.txt'

    @pytest.mark.trio
    async def test_query_is_sorted(self, api, fake_cos):
        """The parameters of a request are sent in name order."""
        await api.list(PREFIX)
        method, path, _headers, _body = fake_cos.requests[0]
        assert method == 'GET'
        assert path == '/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'

    @pytest.mark.trio
    async def test_root_path_is_a_slash(self, api, fake_cos):
        """A request of the bucket itself carries '/', not an empty path."""
        await api.list()
        assert fake_cos.requests[0][1].startswith('/?')

    @pytest.mark.trio
    async def test_the_host_header_reaches_the_service(self, api, fake_cos):
        """The Host of the request is the authority the API signed."""
        await api.list(PREFIX)
        assert fake_cos.requests[0][2]['host'] == 'fake-cos.local:9000'
