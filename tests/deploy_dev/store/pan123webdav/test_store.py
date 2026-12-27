"""
The 123pan WebDAV store against the fake 123pan WebDAV service.

The store layer composes the API operations (Pan123WebDavApi, tested in
test_api.py) into ObjectStore: workspace prefix binding, listing across
collections, head, the upload -> digest -> re-upload cycle of put(),
idempotent delete, non-recursive empty collection removal and the translation
of API errors to store errors.

Every request goes over the in-process ASGI transport to
fake_pan123webdav.FakePan123WebDav. The local file of a PUT lives in the
in-memory filesystem of the project, the server never touches a file.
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
from alasio.deploy_dev.store import (
    BucketNotFound, Capabilities, ListProgress, ObjectInfo, ObjectNotFound, VerifyRequest
)
from alasio.deploy_dev.store.pan123webdav import Pan123WebDavError, Pan123WebDavStore
from alasio.deploy_dev.store.pan123webdav.api import DEFAULT_CONCURRENCY
from alasio.deploy_dev.store.pan123webdav.store import CdnVerifyUnavailable, build_forest
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

PREFIX = 'Author_Repo_master'
BASE_PATH = '/webdav'


def full(relative):
    """
    The full key of a relative key in the fake service.

    Args:
        relative (str): Key relative to the workspace

    Returns:
        str: Key relative to the base collection, e.g.
            'Author_Repo_master/v1/data.bin'
    """
    return f'{PREFIX}/{relative}'


def make_store(fake_webdav, prefix=PREFIX, **kwargs):
    """
    Build a store of the fake service.

    The fake simulates the HTTP API of the service only; the real store is
    constructed here, as a caller of the store layer would.

    Args:
        fake_webdav (FakePan123WebDav): The service the store talks to
        prefix (str): Prefix of the store. Defaults to PREFIX
        **kwargs: Overrides of the constructor arguments (client, password, ...)

    Returns:
        Pan123WebDavStore: The store
    """
    arguments = dict(
        base_url=fake_webdav.base_url,
        username=fake_webdav.username,
        password=fake_webdav.password,
        prefix=prefix,
        client=AsyncHttpClient(fake_webdav.client()),
    )
    arguments.update(kwargs)
    return Pan123WebDavStore(**arguments)


@pytest.fixture
async def store(fake_webdav):
    """
    A store bound to the prefix of the test workspace.

    Yields:
        Pan123WebDavStore: The store, closed when the test ends
    """
    store = make_store(fake_webdav)
    try:
        yield store
    finally:
        await store.aclose()


@pytest.fixture
async def cdn_store(fake_webdav):
    """
    A store with the direct-link channel enabled, bound to the test workspace.

    Yields:
        Pan123WebDavStore: The store, closed when the test ends
    """
    store = fake_webdav.store(prefix=PREFIX)
    try:
        yield store
    finally:
        await store.aclose()


def direct_relative_keys(fake_webdav):
    """
    Relative keys of every direct-link request the fake served, in order.

    Args:
        fake_webdav (FakePan123WebDav): The fake service

    Returns:
        list[str]: Workspace-relative keys, one per request
    """
    keys = []
    prefix = PREFIX + '/'
    for _method, path, _headers, _body in fake_webdav.requests:
        if not path.startswith(fake_webdav.direct_base_path + '/'):
            continue
        relative = path[len(fake_webdav.direct_base_path) + 1:].split('?')[0]
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
        keys.append(relative)
    return keys


def digest_relative_keys(fake_webdav):
    """
    Relative keys of the WebDAV 302 digest requests the fake served, in order.

    Args:
        fake_webdav (FakePan123WebDav): The fake service

    Returns:
        list[str]: Workspace-relative keys of GET Range bytes=0-0 requests
    """
    keys = []
    prefix = PREFIX + '/'
    for method, path, headers, _body in fake_webdav.requests:
        if method != 'GET' or headers.get('range') != 'bytes=0-0':
            continue
        if not path.startswith(fake_webdav.base_path + '/'):
            continue
        relative = path[len(fake_webdav.base_path) + 1:].split('?')[0]
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
        keys.append(relative)
    return keys


def verify_request(relative, data, size=None):
    """
    One request of a batch proof.

    Args:
        relative (str): Relative key of the object
        data (bytes): Content whose size the listing reports
        size (int): Size reported by the listing, len(data) when None

    Returns:
        VerifyRequest: The request, built from a listing entry of that size
    """
    return VerifyRequest(
        relative=relative,
        info=ObjectInfo(
            size=len(data) if size is None else size,
            last_modified=0.0,
        ),
    )


async def collect_verify(store, requests):
    """
    Consume verify_many() of a store and collect its results.

    Args:
        store (Pan123WebDavStore): The store
        requests (list[VerifyRequest]): The requests

    Returns:
        list[VerifyResult]: Results in yield order
    """
    results = []
    results_generator = store.verify_many(requests)
    try:
        async for result in results_generator:
            results.append(result)
    finally:
        await results_generator.aclose()
    return results


async def stream_verify(store, requests, results, done, ready=None, ready_count=None):
    """
    Consume verify_many() of a store in a task, signalling progress.

    Args:
        store (Pan123WebDavStore): The store
        requests (list[VerifyRequest]): The requests
        results (list): List the results are appended to
        done (trio.Event): Event set after the generator closed
        ready (trio.Event): Event set when ready_count results arrived. Defaults
            to None
        ready_count (int): Count of results that sets ready. Defaults to None
    """
    results_generator = store.verify_many(requests)
    try:
        async for result in results_generator:
            results.append(result)
            if ready is not None and len(results) == ready_count:
                ready.set()
    finally:
        await results_generator.aclose()
        done.set()


class Uploader:
    """
    Writes local files into the fake filesystem and uploads them.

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

    async def put(self, fs, store, relative, data, **kwargs):
        """
        Upload a content under a key of the store.

        Args:
            fs: The in-memory filesystem of the test
            store (Pan123WebDavStore): The store to upload to
            relative (str): Relative key
            data (bytes): Content of the object
            **kwargs: Extra arguments of Pan123WebDavStore.put(), e.g. md5

        Returns:
            ObjectInfo: What the server reports about the object
        """
        md5 = kwargs.pop('md5', None)
        if md5 is None:
            md5 = hashlib.md5(data).hexdigest()
        path = self.file(fs, data)
        return await store.put(relative, path, len(data), md5, **kwargs)


@pytest.fixture
def uploader():
    """
    Returns:
        Uploader: The helper that writes and uploads a content
    """
    return Uploader()


class TestStoreBasics:
    """The constructor, the capabilities and the attributes of the store."""

    @pytest.mark.trio
    async def test_capabilities(self):
        """The store declares no MD5 ETag, a content checksum and collections."""
        assert Pan123WebDavStore.CAPABILITIES == Capabilities(dirs=True)
        assert Pan123WebDavStore.VERIFY_ATTEMPTS == 3

    @pytest.mark.trio
    async def test_attributes(self):
        """The store binds a prefix and delegates the URL settings to the API."""
        store = Pan123WebDavStore('https://host/dav', 'u', 'p')
        try:
            assert store.base_url == 'https://host/dav'
            assert store.origin == 'https://host'
            assert store.prefix == ''
            assert store.timeout == 120.0
            assert store.concurrency == DEFAULT_CONCURRENCY
            assert store.default_concurrency == DEFAULT_CONCURRENCY['default']
            assert store.limiter is store.api.limiter
            assert store.api.limiter is store.api._limiter
            assert store.api.base_url == 'https://host/dav'
        finally:
            await store.aclose()
        prefixed = Pan123WebDavStore('https://host/dav', 'u', 'p', prefix='pack')
        try:
            assert prefixed.prefix == 'pack/'
        finally:
            await prefixed.aclose()
        limited = Pan123WebDavStore(
            'https://host/dav', 'u', 'p', concurrency={'upload': 1, 'propfind': 3})
        try:
            assert limited.concurrency == {
                **DEFAULT_CONCURRENCY, 'upload': 1, 'propfind': 3}
            assert limited.api.concurrency == limited.concurrency
            assert limited.api._limiter.get('upload').total_tokens == 1
            assert limited.api._limiter.get('propfind').total_tokens == 3
            assert limited.api._limiter.get('delete').total_tokens == DEFAULT_CONCURRENCY['delete']
            assert limited.api._limiter.get_default().total_tokens == DEFAULT_CONCURRENCY['default']
        finally:
            await limited.aclose()
        channel_limited = Pan123WebDavStore(
            'https://host/dav', 'u', 'p', concurrency={'default': 2, 'upload': 1})
        try:
            assert channel_limited.default_concurrency == 2
            assert channel_limited.api._limiter.get_default().total_tokens == 2
        finally:
            await channel_limited.aclose()

    @pytest.mark.trio
    async def test_init_validation(self):
        """An unusable argument is a ValueError before any request."""
        with pytest.raises(ValueError, match='username is empty'):
            Pan123WebDavStore('https://host/dav', '', 'p')
        with pytest.raises(ValueError, match='must not contain'):
            Pan123WebDavStore('https://host/dav', 'a:b', 'p')
        with pytest.raises(ValueError, match='timeout'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', timeout=0)
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', concurrency=0)
        with pytest.raises(ValueError, match='concurrency'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', concurrency={'upload': 0})
        with pytest.raises(ValueError, match='unknown operations'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', concurrency={'head': 2})
        with pytest.raises(ValueError):
            Pan123WebDavStore('https://host/dav', 'u', 'p', prefix='a#b')


class TestPutGet:
    """A written object reads back with the bytes that were sent."""

    @pytest.mark.trio
    async def test_put_get_roundtrip(self, fs, store, uploader, fake_webdav):
        """The bytes, the server digest and the metadata come back."""
        data = b'\x00\x01hello world' * 100
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum == ''
        # the ETag of 123pan is mtime + size, never the MD5 of the content
        entry = (await store.api.propfind(full('v1/data.bin'), 0)).entries[0]
        assert entry.etag != info.md5
        assert abs(info.last_modified - time.time()) < 60
        assert await store.get('v1/data.bin') == data
        assert fake_webdav.file(full('v1/data.bin')).data == data
        assert fake_webdav.keys() == [full('v1/data.bin')]

    @pytest.mark.trio
    async def test_nested_key_creates_every_parent_with_mkcol(
            self, fs, store, uploader, fake_webdav):
        """MKCOL is issued top down for every missing collection."""
        await uploader.put(fs, store, 'v1/deep/folder/data.bin', b'nested')
        assert full('v1/deep/folder') in fake_webdav.dirs
        mkcols = [request[1] for request in fake_webdav.requests if request[0] == 'MKCOL']
        assert mkcols == [
            f'{BASE_PATH}/{PREFIX}/',
            f'{BASE_PATH}/{PREFIX}/v1/',
            f'{BASE_PATH}/{PREFIX}/v1/deep/',
            f'{BASE_PATH}/{PREFIX}/v1/deep/folder/',
        ]
        assert await store.get('v1/deep/folder/data.bin') == b'nested'
        # a second file in a known folder issues no MKCOL at all
        before = len([request for request in fake_webdav.requests if request[0] == 'MKCOL'])
        await uploader.put(fs, store, 'v1/deep/folder/other.bin', b'other')
        after = len([request for request in fake_webdav.requests if request[0] == 'MKCOL'])
        assert after == before

    @pytest.mark.trio
    async def test_unicode_space_and_plus_key(self, fs, store, uploader, fake_webdav):
        """Every path segment is escaped, with '+' as %2B, and comes back."""
        data = b'unicode'
        relative = 'v1/中文 目录/a+b.txt'
        await uploader.put(fs, store, relative, data)
        assert await store.get(relative) == data
        assert sorted((await store.list()).objects) == [relative]
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert puts[0][1] == (
            f'{BASE_PATH}/{PREFIX}/v1/'
            '%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
        )

    @pytest.mark.trio
    @pytest.mark.parametrize('segment', [
        'a b.txt',
        'a+b.txt',
        'a b+c.txt',
        '中文 目录.txt',
    ])
    async def test_key_needing_an_escape(self, fs, store, uploader, fake_webdav, segment):
        """A key with spaces, a plus or non-ascii characters is escaped and listed."""
        data = ('content of ' + segment).encode('utf-8')
        relative = f'v1/{segment}/data.bin'
        await uploader.put(fs, store, relative, data)
        assert await store.get(relative) == data
        assert sorted((await store.list()).objects) == [relative]
        assert fake_webdav.file(full(relative)).data == data

    @pytest.mark.trio
    async def test_empty_object(self, fs, store, uploader, fake_webdav):
        """A zero byte object is a valid object."""
        info = await uploader.put(fs, store, 'v1/empty.bin', b'')
        assert info.size == 0
        assert info.md5 == hashlib.md5(b'').hexdigest()
        assert await store.get('v1/empty.bin') == b''
        assert fake_webdav.file(full('v1/empty.bin')).data == b''

    @pytest.mark.trio
    async def test_large_object(self, fs, store, uploader, fake_webdav):
        """An object larger than a megabyte is uploaded and its digest is the MD5."""
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await uploader.put(fs, store, 'v1/large.pack', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert fake_webdav.file(full('v1/large.pack')).data == data

    @pytest.mark.trio
    async def test_overwrite_same_second_keeps_etag_but_changes_md5(
            self, fs, store, uploader, fake_webdav):
        """The ETag is mtime + size; the server MD5 is what proves the content.

        Two different contents of the same size written in the same second of
        the server keep the same ETag, measured on the real service. The server
        digest of the stored bytes changes, and the store returns that value.
        """
        async def etag_of(relative):
            result = await store.api.propfind(full(relative), 0)
            return result.entries[0].etag

        fake_webdav.now = lambda: 1700000000.0
        first = await uploader.put(fs, store, 'v1/data.bin', b'AAAA')
        first_etag = await etag_of('v1/data.bin')
        second = await uploader.put(fs, store, 'v1/data.bin', b'BBBB')
        second_etag = await etag_of('v1/data.bin')
        assert first_etag == second_etag
        assert first.md5 != second.md5
        assert second.md5 == hashlib.md5(b'BBBB').hexdigest()
        assert await store.get('v1/data.bin') == b'BBBB'
        # another second moves the ETag
        fake_webdav.now = lambda: 1700000001.0
        third = await uploader.put(fs, store, 'v1/data.bin', b'CCCC')
        third_etag = await etag_of('v1/data.bin')
        assert third_etag != second_etag
        assert third.md5 == hashlib.md5(b'CCCC').hexdigest()

    @pytest.mark.trio
    async def test_overwrite_updates_the_bytes_and_digest(
            self, fs, store, uploader, fake_webdav):
        """A second put replaces the stored bytes; verify proves the new content."""
        first = await uploader.put(fs, store, 'v1/data.bin', b'first')
        second = await uploader.put(fs, store, 'v1/data.bin', b'second')
        assert first.md5 != second.md5
        assert second.md5 == hashlib.md5(b'second').hexdigest()
        assert await store.get('v1/data.bin') == b'second'
        listed = (await store.list()).objects['v1/data.bin']
        assert await store.verify('v1/data.bin', second.md5, listed) is True
        assert await store.verify('v1/data.bin', first.md5, listed) is False

    @pytest.mark.trio
    async def test_content_type_and_headers_reach_the_service(
            self, fs, store, uploader, fake_webdav):
        """Content-Type and Content-MD5 are sent; Content-Range never is."""
        data = b'{}'
        await uploader.put(
            fs, store, 'v1/manifest.json', data,
            content_type='application/json; charset=utf-8', cache_control='no-cache')
        put = [request for request in fake_webdav.requests if request[0] == 'PUT'][0]
        headers = put[2]
        assert headers['content-type'] == 'application/json; charset=utf-8'
        assert headers['cache-control'] == 'no-cache'
        assert headers['content-md5'] == base64_md5(data)
        assert headers['content-length'] == str(len(data))
        # Content-Range is silently truncated by 123pan: the store must never
        # send it
        assert 'content-range' not in headers
        assert fake_webdav.file(full('v1/manifest.json')).content_type == (
            'application/json; charset=utf-8')

    @pytest.mark.trio
    async def test_default_content_type(self, fs, store, uploader, fake_webdav):
        """An object without a declared type is an octet stream."""
        await uploader.put(fs, store, 'v1/data.pack', b'pack')
        put = [request for request in fake_webdav.requests if request[0] == 'PUT'][0]
        assert put[2]['content-type'] == 'application/octet-stream'
        assert fake_webdav.file(full('v1/data.pack')).content_type == 'application/octet-stream'

    @pytest.mark.trio
    async def test_key_at_the_workspace_root(self, fs, store, uploader, fake_webdav):
        """A key without a folder is the layout of the published contract."""
        data = b'{"schema": 1}'
        info = await uploader.put(fs, store, 'manifest.json', data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await store.get('manifest.json') == data
        assert sorted((await store.list()).objects) == ['manifest.json']
        assert (await store.list()).objects['manifest.json'].size == len(data)

    @pytest.mark.trio
    @pytest.mark.parametrize('relative', [
        'v1/a%b.txt',
        'v1/a#b.txt',
        'v1/%20.txt',
    ])
    async def test_key_with_percent_or_hash_is_refused_before_request(
            self, fs, store, fake_webdav, relative):
        """The direct link cannot serve '%' or '#': such a key is refused up front."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(ValueError, match='%'):
            await store.put(relative, '/data.bin', 4, hashlib.md5(b'data').hexdigest())
        assert fake_webdav.requests == []

    @pytest.mark.trio
    @pytest.mark.parametrize('relative', ['', '/abs', 'a//b', 'a/./b', 'a/../b'])
    async def test_invalid_relative_is_refused_before_request(self, fs, store, fake_webdav, relative):
        """An empty, absolute or dot-segment key is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(ValueError):
            await store.put(relative, '/data.bin', 4, hashlib.md5(b'data').hexdigest())
        assert fake_webdav.requests == []


def base64_md5(data):
    """
    Args:
        data (bytes): Content of an object

    Returns:
        str: Base64 form of its MD5 for Content-MD5
    """
    import base64

    return base64.b64encode(hashlib.md5(data).digest()).decode('ascii')


class TestVerification:
    """The store composes upload and digest into one verified write."""

    @pytest.mark.trio
    async def test_put_returns_the_server_md5(self, fs, store, uploader, fake_webdav):
        """The md5 of put() is the digest of the stored bytes, not the local value."""
        data = b'the server digest of this object'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        expected = hashlib.md5(data).hexdigest()
        assert info.md5 == expected
        assert info.checksum == ''
        assert fake_webdav.file(full('v1/data.bin')).md5 == expected
        listed = (await store.list()).objects['v1/data.bin']
        assert listed.md5 == ''
        assert await store.verify('v1/data.bin', expected, listed) is True

    @pytest.mark.trio
    async def test_listing_never_carries_a_digest(self, fs, store, uploader):
        """PROPFIND has no digest; only put() and verify() report one."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        listed = (await store.list()).objects['v1/data.bin']
        assert listed.md5 == ''
        assert listed.checksum == ''

    @pytest.mark.trio
    async def test_put_with_a_digest_that_is_not_hex_is_refused(self, fs, store, fake_webdav):
        """A malformed MD5 is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(Pan123WebDavError, match='not a hex string'):
            await store.put('v1/data.bin', '/data.bin', 4, 'not-a-md5')
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_put_with_negative_size_is_refused(self, fs, store, fake_webdav):
        """A negative size is refused before any request."""
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(Pan123WebDavError, match='negative'):
            await store.put('v1/data.bin', '/data.bin', -1, hashlib.md5(b'data').hexdigest())
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_size_mismatch_is_refused_before_put(self, fs, store, fake_webdav):
        """A declared size that is not the size of the open file never reaches PUT."""
        data = b'x' * 100
        fs.create_file('/short.bin', contents=data)
        calls = []
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError, match='declared 10 bytes'):
                await store.put(
                    'v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest(),
                    on_progress=lambda: calls.append(True))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/short.bin" failed (attempt 1/3): Pan123WebDavError: Size of "Author_Repo_master/v1/short.bin" is declared 10 bytes, the file has 100
"""
        # the callback runs before the local file is opened and checked
        assert calls == [True]
        assert [request for request in fake_webdav.requests if request[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_put_reports_the_upload_once_before_the_first_request(
            self, fs, store, uploader, fake_webdav):
        """on_progress runs once before the first PUT across a re-upload cycle."""
        fake_webdav.wrong_digest_checks = 1
        data = b'the bytes that were sent'
        calls = []
        with logger.mock_capture_writer() as capture:
            info = await uploader.put(
                fs, store, 'v1/data.bin', data,
                on_progress=lambda: calls.append(len(fake_webdav.requests)))
        assert capture.concat() == """\
WARNING | Digest of "Author_Repo_master/v1/data.bin" after PUT is 00000000000000000000000000000000, expected 81b5fc56178055c822b6837a2560df22 (24 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/data.bin" again (attempt 1/3)
"""
        assert info.md5 == hashlib.md5(data).hexdigest()
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == 2
        assert len(calls) == 1
        assert fake_webdav.requests[calls[0]][0] == 'PUT'

    @pytest.mark.trio
    async def test_a_failed_proof_uploads_the_file_again(
            self, fs, store, uploader, fake_webdav):
        """Upload -> digest mismatch -> upload again; the second proof succeeds."""
        fake_webdav.wrong_digest_checks = 1
        data = b'the bytes that were sent'
        with logger.mock_capture_writer() as capture:
            info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert capture.concat() == """\
WARNING | Digest of "Author_Repo_master/v1/data.bin" after PUT is 00000000000000000000000000000000, expected 81b5fc56178055c822b6837a2560df22 (24 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/data.bin" again (attempt 1/3)
"""
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert fake_webdav.file(full('v1/data.bin')).data == data
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == 2
        gets = [request for request in fake_webdav.requests if request[0] == 'GET']
        assert len(gets) == 2

    @pytest.mark.trio
    async def test_all_proofs_failing_fails_after_the_verify_attempts_and_keeps_the_object(
            self, fs, store, uploader, fake_webdav):
        """A digest that never matches repeats the upload and fails, keeping the object."""
        data = b'the bytes that were sent'
        fake_webdav.digest_override[full('v1/data.bin')] = '0' * 32
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await uploader.put(fs, store, 'v1/data.bin', data)
        assert capture.concat() == """\
WARNING | Digest of "Author_Repo_master/v1/data.bin" after PUT is 00000000000000000000000000000000, expected 81b5fc56178055c822b6837a2560df22 (24 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/data.bin" again (attempt 1/3)
WARNING | Digest of "Author_Repo_master/v1/data.bin" after PUT is 00000000000000000000000000000000, expected 81b5fc56178055c822b6837a2560df22 (24 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/data.bin" again (attempt 2/3)
"""
        assert hashlib.md5(data).hexdigest() in str(caught.value)
        assert '0' * 32 in str(caught.value)
        assert 'stored bytes differ' in str(caught.value)
        assert 'after 3 upload attempts' in str(caught.value)
        # the object is left in place: the next run resolves it by its digest
        assert fake_webdav.file(full('v1/data.bin')).data == data
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == store.VERIFY_ATTEMPTS

    @pytest.mark.trio
    async def test_a_wrong_md5_is_accepted_by_the_server_and_caught_by_the_proof(
            self, fs, store, uploader, fake_webdav):
        """The server ignores Content-MD5; the post-write digest catches it."""
        data = b'payload that is uploaded with a wrong digest'
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await uploader.put(fs, store, 'v1/bad.bin', data, md5='0' * 32)
        assert capture.concat() == """\
WARNING | Digest of "Author_Repo_master/v1/bad.bin" after PUT is 9d9decdf55e9c0b4beb0ca18181982a7, expected 00000000000000000000000000000000 (44 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/bad.bin" again (attempt 1/3)
WARNING | Digest of "Author_Repo_master/v1/bad.bin" after PUT is 9d9decdf55e9c0b4beb0ca18181982a7, expected 00000000000000000000000000000000 (44 bytes were sent): the stored bytes differ from the local file; uploading "Author_Repo_master/v1/bad.bin" again (attempt 2/3)
"""
        assert 'stored bytes differ' in str(caught.value)
        assert hashlib.md5(data).hexdigest() in str(caught.value)
        # the bytes did land: the server did not refuse the wrong Content-MD5
        assert fake_webdav.file(full('v1/bad.bin')).data == data
        assert await store.get('v1/bad.bin') == data
        puts = [request for request in fake_webdav.requests if request[0] == 'PUT']
        assert len(puts) == store.VERIFY_ATTEMPTS

    @pytest.mark.trio
    async def test_verify_is_a_range_get_without_following(self, fs, store, uploader, fake_webdav):
        """The proof is one GET with Range and no redirect followed, without a PROPFIND."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        info = (await store.list()).objects['v1/data.bin']
        start = len(fake_webdav.requests)
        assert await store.verify(
            'v1/data.bin', hashlib.md5(b'data').hexdigest(), info) is True
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['GET']
        assert requests[0][2]['range'] == 'bytes=0-0'
        assert requests[0][2]['authorization'].startswith('Basic ')
        # the CDN address is never requested by the proof itself
        assert not any('/123-443/' in request[1] for request in requests)

    @pytest.mark.trio
    async def test_a_server_answering_directly_with_a_digest_header_is_accepted(
            self, fs, store, uploader, fake_webdav):
        """A 200 carrying Content-MD5 proves the object as well as a 302."""
        fake_webdav.direct_get = 'digest_header'
        data = b'direct digest'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        listed = (await store.list()).objects['v1/data.bin']
        assert await store.verify(
            'v1/data.bin', hashlib.md5(data).hexdigest(), listed) is True
        # no request went to the CDN
        assert not any('/123-443/' in request[1] for request in fake_webdav.requests)

    @pytest.mark.trio
    async def test_a_server_answering_directly_without_digest_is_incomplete(
            self, fs, store, uploader, fake_webdav):
        """A 200 without a digest header fails as incomplete, not by downloading."""
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
        fake_webdav.direct_get = 'no_digest'
        data = b'direct without digest'
        with pytest.raises(IncompleteStore, match='no content digest header'):
            await uploader.put(fs, store, 'v1/data.bin', data)
        # the PUT landed before the proof failed
        assert fake_webdav.file(full('v1/data.bin')).data == data
        listed = ObjectInfo(size=len(data), last_modified=0.0)
        with pytest.raises(IncompleteStore, match='no content digest header'):
            await store.verify('v1/data.bin', hashlib.md5(data).hexdigest(), listed)

    @pytest.mark.trio
    async def test_a_redirect_without_a_md5_in_location_is_an_error(
            self, fs, store, uploader, fake_webdav):
        """A 302 whose Location carries no 32-hex segment cannot prove the object."""
        fake_webdav.direct_get = 'redirect_no_md5'
        with pytest.raises(Pan123WebDavError, match='without a content MD5'):
            await uploader.put(fs, store, 'v1/data.bin', b'data')


class TestList:
    """The listing of the prefix of the store."""

    @pytest.mark.trio
    async def test_objects_of_all_depths(self, fs, store, uploader, fake_webdav):
        """Every file of every collection is listed with size, ETag and mtime."""
        fake_webdav.now = lambda: 1700000000.0
        contents = {
            'manifest.json': b'{}',
            'v1/a.bin': b'aaa',
            'v1/deep/b.bin': b'bb',
            'v1/deep/more/c.bin': b'c',
        }
        for relative, data in contents.items():
            await uploader.put(fs, store, relative, data)
        start = len(fake_webdav.requests)
        listing = await store.list()
        assert sorted(listing.objects) == sorted(contents)
        assert listing.folders == ['v1', 'v1/deep', 'v1/deep/more']
        for relative, data in contents.items():
            info = listing.objects[relative]
            assert info.size == len(data)
            assert info.md5 == ''
            assert info.checksum == ''
            assert info.last_modified == 1700000000.0
        # the clock of the cleaner comes from the Date header of the server
        assert listing.server_date == 1700000000.0
        # the walk is Depth 1 per collection, never Depth infinity
        requests = fake_webdav.requests[start:]
        assert requests
        assert all(request[0] == 'PROPFIND' for request in requests)
        assert [request[2]['depth'] for request in requests] == ['1'] * 4
        assert [request[1] for request in requests] == [
            f'{BASE_PATH}/{PREFIX}/',
            f'{BASE_PATH}/{PREFIX}/v1/',
            f'{BASE_PATH}/{PREFIX}/v1/deep/',
            f'{BASE_PATH}/{PREFIX}/v1/deep/more/',
        ]

    @pytest.mark.trio
    async def test_every_collection_is_listed_including_empty_ones(self, fake_webdav):
        """The listing carries collections no object names, for later cleanup."""
        fake_webdav.store_file(full('v1/a.bin'), b'a')
        fake_webdav.store_file(full('v1/deep/b.bin'), b'b')
        fake_webdav.ensure_dirs(full('empty/inside'))
        store = make_store(fake_webdav)
        try:
            listing = await store.list()
        finally:
            await store.aclose()
        assert sorted(listing.objects) == ['v1/a.bin', 'v1/deep/b.bin']
        assert listing.folders == [
            'empty', 'empty/inside', 'v1', 'v1/deep']

    @pytest.mark.trio
    async def test_progress_reports_every_collection_before_its_request(
            self, fs, store, uploader):
        """Each collection is reported before its PROPFIND."""
        contents = {
            'manifest.json': b'{}',
            'v1/a.bin': b'aaa',
            'v1/deep/b.bin': b'bb',
        }
        for relative, data in contents.items():
            await uploader.put(fs, store, relative, data)
        events = []
        listing = await store.list(on_progress=events.append)
        assert sorted(listing.objects) == sorted(contents)
        assert events == [
            ListProgress(key='', index=1, total=1),
            ListProgress(key='v1', index=2, total=2),
            ListProgress(key='v1/deep', index=3, total=3),
        ]

    @pytest.mark.trio
    async def test_progress_reports_every_collection_once(self, fake_webdav):
        """Every collection of the tree is reported with its relative key."""
        for relative in ('c/z.bin', 'b/sub/w.bin', 'a/x.bin', 'b/y.bin'):
            fake_webdav.store_file(full(relative), relative.encode())
        store = make_store(fake_webdav)
        events = []
        try:
            listing = await store.list(on_progress=events.append)
        finally:
            await store.aclose()
        assert sorted(listing.objects) == ['a/x.bin', 'b/sub/w.bin', 'b/y.bin', 'c/z.bin']
        assert events[0] == ListProgress(key='', index=1, total=1)
        assert sorted(event.key for event in events) == ['', 'a', 'b', 'b/sub', 'c']
        assert [event.index for event in events] == [1, 2, 3, 4, 5]
        assert all(event.index <= event.total for event in events)

    @pytest.mark.trio
    async def test_a_single_propfind_place_lists_a_deep_tree(self, fake_webdav):
        """A task releases the limiter before spawning children, so depth cannot deadlock."""
        fake_webdav.store_file(full('v1/deep/more/c.bin'), b'c')
        store = make_store(
            fake_webdav, concurrency={'propfind': 1, 'default': 1})
        events = []
        try:
            with trio.fail_after(5):
                listing = await store.list(on_progress=events.append)
        finally:
            await store.aclose()
        assert sorted(listing.objects) == ['v1/deep/more/c.bin']
        assert events == [
            ListProgress(key='', index=1, total=1),
            ListProgress(key='v1', index=2, total=2),
            ListProgress(key='v1/deep', index=3, total=3),
            ListProgress(key='v1/deep/more', index=4, total=4),
        ]

    @pytest.mark.trio
    async def test_progress_precedes_each_request(self, fs, store, uploader, monkeypatch):
        """When a PROPFIND starts, its event has already been delivered."""
        for relative, data in {'manifest.json': b'{}', 'v1/a.bin': b'aaa',
                               'v1/deep/b.bin': b'bb'}.items():
            await uploader.put(fs, store, relative, data)
        events = []
        original = store.api.propfind

        async def recording(key, depth=0, collection=False):
            if depth == 1:
                relative = '' if key == PREFIX else key[len(PREFIX) + 1:]
                assert events[-1].key == relative
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', recording)
        await store.list(on_progress=events.append)
        assert len(events) == 3
        assert sorted(event.index for event in events) == [1, 2, 3]

    @pytest.mark.trio
    async def test_progress_of_an_empty_workspace_is_the_root(self, fake_webdav):
        """An existing empty workspace reports its one root request before it starts."""
        fake_webdav.ensure_dirs(PREFIX)
        store = make_store(fake_webdav)
        events = []
        try:
            listing = await store.list(on_progress=events.append)
        finally:
            await store.aclose()
        assert listing.objects == {}
        assert listing.folders == []
        assert events == [ListProgress(key='', index=1, total=1)]

    @pytest.mark.trio
    async def test_missing_workspace_reports_only_the_root_request(self, fake_webdav):
        """A missing workspace reports the root request; the base check adds nothing."""
        store = make_store(fake_webdav, 'never-published')
        events = []
        with logger.mock_capture_writer() as capture:
            try:
                listing = await store.list(on_progress=events.append)
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/never-published/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/never-published/'
"""
        assert listing.objects == {}
        assert listing.folders == []
        assert events == [ListProgress(key='', index=1, total=1)]

    @pytest.mark.trio
    async def test_sibling_collections_are_listed_concurrently(
            self, store, fake_webdav, monkeypatch):
        """Collections of one level are requested together, not one by one."""
        for name in ('a', 'b', 'c'):
            fake_webdav.store_file(full(f'{name}/data.bin'), name.encode())
        original = store.api.propfind
        started = []
        release = trio.Event()

        async def gated_propfind(key, depth=0, collection=False):
            if depth == 1 and key != PREFIX:
                started.append(key)
                await release.wait()
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', gated_propfind)
        listing = []

        async def run_list():
            listing.append(await store.list())

        async with trio.open_nursery() as nursery:
            nursery.start_soon(run_list)
            with trio.fail_after(5):
                while len(started) < 3:
                    await trio.sleep(0)
            assert sorted(started) == sorted(full(name) for name in ('a', 'b', 'c'))
            release.set()
        assert sorted(listing[0].objects) == ['a/data.bin', 'b/data.bin', 'c/data.bin']

    @pytest.mark.trio
    async def test_a_failing_collection_raises_the_api_error(
            self, store, fake_webdav, monkeypatch):
        """A failed collection of the walk surfaces as the API error, not a group."""
        fake_webdav.store_file(full('a/data.bin'), b'a')
        fake_webdav.store_file(full('b/data.bin'), b'b')
        original = store.api.propfind

        async def failing_propfind(key, depth=0, collection=False):
            if key == full('b'):
                raise Pan123WebDavError(f'PROPFIND of "{key}" failed: 500', status=500)
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', failing_propfind)
        with pytest.raises(Pan123WebDavError) as caught:
            await store.list()
        assert caught.value.status == 500
        assert str(caught.value) == f'PROPFIND of "{full("b")}" failed: 500'

    @pytest.mark.trio
    async def test_a_vanished_subcollection_is_object_not_found(
            self, store, fake_webdav, monkeypatch):
        """A subcollection that disappears during the walk is ObjectNotFound."""
        fake_webdav.store_file(full('a/data.bin'), b'a')
        fake_webdav.store_file(full('b/data.bin'), b'b')
        original = store.api.propfind

        async def vanishing_propfind(key, depth=0, collection=False):
            if key == full('b'):
                raise Pan123WebDavError(f'PROPFIND of "{key}" failed: 404', status=404)
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', vanishing_propfind)
        with pytest.raises(ObjectNotFound) as caught:
            await store.list()
        assert str(caught.value) == f'Object "{full("b")}" does not exist'

    @pytest.mark.trio
    async def test_missing_workspace_lists_nothing(self, fake_webdav):
        """First publication: the workspace collection does not exist yet."""
        fake_webdav.now = lambda: 1700000000.0
        store = make_store(fake_webdav, 'never-published')
        with logger.mock_capture_writer() as capture:
            try:
                listing = await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/never-published/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/never-published/'
"""
        assert listing.objects == {}
        assert listing.server_date == 1700000000.0
        # the workspace 404 is confirmed against the base collection, which
        # exists, so the remote itself is reachable
        assert [request[0] for request in fake_webdav.requests] == ['PROPFIND', 'PROPFIND']
        assert fake_webdav.requests[0][1] == f'{BASE_PATH}/never-published/'
        assert fake_webdav.requests[0][2]['depth'] == '1'
        assert fake_webdav.requests[1][1] == f'{BASE_PATH}/'
        assert fake_webdav.requests[1][2]['depth'] == '0'

    @pytest.mark.trio
    async def test_missing_base_collection_is_bucket_not_found(self, fake_webdav):
        """A BaseUrl the server cannot find is a bucket error, not an empty workspace."""
        store = make_store(fake_webdav, 'ws', base_url='http://fake-pan123.local/missing')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(BucketNotFound) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/missing/ws/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/missing/ws/'
WARNING | Request to "http://fake-pan123.local/missing/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/missing/'
"""
        assert 'BaseUrl' in str(caught.value)
        assert not isinstance(caught.value, ObjectNotFound)
        assert [request[0] for request in fake_webdav.requests] == ['PROPFIND', 'PROPFIND']

    @pytest.mark.trio
    async def test_prefix_isolation(self, fake_webdav):
        """A store never sees the files of a sibling workspace."""
        fake_webdav.store_file(full('v1/mine.bin'), b'mine')
        fake_webdav.store_file(PREFIX + '2/v1/theirs.bin', b'theirs')
        store = make_store(fake_webdav)
        other = make_store(fake_webdav, PREFIX + '2')
        try:
            assert sorted((await store.list()).objects) == ['v1/mine.bin']
            assert sorted((await other.list()).objects) == ['v1/theirs.bin']
        finally:
            await store.aclose()
            await other.aclose()

    @pytest.mark.trio
    async def test_empty_workspace_lists_nothing(self, fake_webdav):
        """A workspace collection that exists but holds nothing is an empty listing."""
        fake_webdav.ensure_dirs(PREFIX)
        store = make_store(fake_webdav)
        try:
            listing = await store.list()
        finally:
            await store.aclose()
        assert listing.objects == {}
        assert listing.folders == []
        assert [request[1] for request in fake_webdav.requests] == [f'{BASE_PATH}/{PREFIX}/']

    @pytest.mark.trio
    async def test_a_workspace_prefix_needing_an_escape(self, fs, fake_webdav):
        """A workspace whose collection name has space and non-ascii works."""
        store = make_store(fake_webdav, '中文 目录')
        try:
            data = b'in a workspace with a space'
            path = '/upload.bin'
            fs.create_file(path, contents=data)
            info = await store.put('v1/data.bin', path, len(data), hashlib.md5(data).hexdigest())
            assert info.md5 == hashlib.md5(data).hexdigest()
            assert await store.get('v1/data.bin') == data
            assert sorted((await store.list()).objects) == ['v1/data.bin']
        finally:
            await store.aclose()


class TestVerify:
    """Proving the stored bytes of one key against a local MD5."""

    @pytest.mark.trio
    async def test_put_reports_size_time_and_server_md5(self, fs, store, uploader, fake_webdav):
        """The answer of put() carries the server MD5, and the listing carries none."""
        data = b'verify me'
        written = await uploader.put(fs, store, 'v1/data.bin', data)
        assert written.size == len(data)
        assert written.md5 == hashlib.md5(data).hexdigest()
        assert written.checksum == ''
        assert abs(written.last_modified - time.time()) < 60
        listed = (await store.list()).objects['v1/data.bin']
        assert listed.size == len(data)
        assert listed.last_modified == written.last_modified
        assert listed.md5 == ''
        assert fake_webdav.file(full('v1/data.bin')).content_type == 'application/octet-stream'
        assert await store.verify('v1/data.bin', written.md5, listed) is True

    @pytest.mark.trio
    async def test_verify_reports_the_digest_request(self, fs, store, uploader, fake_webdav):
        """on_progress fires once right before the digest GET and not for an MD5 answer."""
        data = b'verify me'
        written = await uploader.put(fs, store, 'v1/data.bin', data)
        listed = (await store.list()).objects['v1/data.bin']
        start = len(fake_webdav.requests)
        calls = []
        assert await store.verify(
            'v1/data.bin', written.md5, listed,
            on_progress=lambda: calls.append(len(fake_webdav.requests))) is True
        assert calls == [start]
        assert fake_webdav.requests[start][0] == 'GET'
        calls = []
        info = ObjectInfo(size=len(data), last_modified=0.0, md5=written.md5)
        assert await store.verify(
            'v1/data.bin', written.md5, info,
            on_progress=lambda: calls.append(True)) is True
        assert calls == []

    @pytest.mark.trio
    async def test_verify_reports_another_content(self, fs, store, uploader):
        """A server MD5 that differs from the local one is a proven difference."""
        await uploader.put(fs, store, 'v1/data.bin', b'first')
        listed = (await store.list()).objects['v1/data.bin']
        assert await store.verify(
            'v1/data.bin', hashlib.md5(b'second').hexdigest(), listed) is False

    @pytest.mark.trio
    async def test_verify_uses_a_reported_md5_without_a_request(self, store, fake_webdav):
        """An answer that already carries the md5 is compared without a request."""
        data = b'known bytes'
        md5 = hashlib.md5(data).hexdigest()
        info = ObjectInfo(size=len(data), last_modified=0.0, md5=md5)
        assert await store.verify('v1/data.bin', md5, info) is True
        assert await store.verify('v1/data.bin', hashlib.md5(b'other').hexdigest(), info) is False
        assert fake_webdav.requests == []

    @pytest.mark.trio
    async def test_verify_missing(self, store):
        """A missing object raises ObjectNotFound."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ObjectNotFound):
                await store.verify(
                    'v1/missing.bin', hashlib.md5(b'').hexdigest(),
                    ObjectInfo(size=0, last_modified=0.0))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_verify_of_a_collection_is_an_error(self, fake_webdav, store):
        """A collection is not an object: the GET used for the digest answers 405."""
        fake_webdav.ensure_dirs(full('v1'))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.verify(
                    'v1', hashlib.md5(b'').hexdigest(),
                    ObjectInfo(size=0, last_modified=0.0))
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1" failed (attempt 1/3): HTTPStatusError: Client error '405 Method Not Allowed' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1'
"""
        assert caught.value.status == 405


class TestGet:
    """Reading an object through the redirect to the signed CDN."""

    @pytest.mark.trio
    async def test_get_follows_redirect_without_leaking_the_credential(
            self, fs, store, uploader, fake_webdav):
        """The bytes come from the CDN; the Basic header stays on the origin."""
        data = b'redirected content'
        await uploader.put(fs, store, 'v1/data.bin', data)
        start = len(fake_webdav.requests)
        assert await store.get('v1/data.bin') == data
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['GET', 'GET']
        assert requests[0][1] == f'{BASE_PATH}/{PREFIX}/v1/data.bin'
        assert requests[0][2]['authorization'].startswith('Basic ')
        assert requests[1][1].startswith('/123-443/')
        assert 'authorization' not in requests[1][2]

    @pytest.mark.trio
    async def test_get_missing(self, store):
        """A missing object raises ObjectNotFound."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ObjectNotFound):
                await store.get('v1/missing.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_get_empty_object(self, fs, store, uploader):
        """An empty object returns b'', not an error."""
        await uploader.put(fs, store, 'v1/empty.bin', b'')
        assert await store.get('v1/empty.bin') == b''

    @pytest.mark.trio
    async def test_get_collection_is_an_error(self, fake_webdav, store):
        """GET of a collection answers 405 and is a store error."""
        fake_webdav.ensure_dirs(full('v1'))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.get('v1')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1" failed (attempt 1/3): HTTPStatusError: Client error '405 Method Not Allowed' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1'
"""
        assert caught.value.status == 405

    @pytest.mark.trio
    async def test_get_a_direct_200(self, store, fake_webdav):
        """get() accepts a server that answers 200 without redirecting."""
        fake_webdav.direct_get = 'no_digest'
        fake_webdav.store_file(full('v1/data.bin'), b'direct')
        assert await store.get('v1/data.bin') == b'direct'


class TestDelete:
    """Deleting an object, twice or not at all."""

    @pytest.mark.trio
    async def test_delete(self, fs, store, uploader, fake_webdav):
        """The object is gone after the delete."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        await store.delete('v1/data.bin')
        assert fake_webdav.file(full('v1/data.bin')) is None

    @pytest.mark.trio
    async def test_delete_reports_the_request(self, fs, store, uploader, fake_webdav):
        """on_progress fires once right before the DELETE request."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        start = len(fake_webdav.requests)
        calls = []
        await store.delete(
            'v1/data.bin', on_progress=lambda: calls.append(len(fake_webdav.requests)))
        assert calls == [start]
        assert fake_webdav.requests[start][0] == 'DELETE'

    @pytest.mark.trio
    async def test_delete_is_idempotent(self, fs, store, uploader):
        """A second delete of the same key is a success."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        await store.delete('v1/data.bin')
        with logger.mock_capture_writer() as capture:
            await store.delete('v1/data.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
"""

    @pytest.mark.trio
    async def test_delete_of_a_missing_key(self, store):
        """A key that never existed is a success as well."""
        with logger.mock_capture_writer() as capture:
            await store.delete('v1/never.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/never.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/never.bin'
"""

    @pytest.mark.trio
    async def test_delete_does_not_touch_the_others(self, fs, store, uploader):
        """Only the requested key is removed."""
        await uploader.put(fs, store, 'v1/a.bin', b'a')
        await uploader.put(fs, store, 'v1/b.bin', b'b')
        await store.delete('v1/a.bin')
        assert sorted((await store.list()).objects) == ['v1/b.bin']

    @pytest.mark.trio
    async def test_delete_auth_error_is_not_swallowed(self, fake_webdav):
        """Only a 404 is idempotent; a refused credential is an error."""
        store = make_store(fake_webdav, password='wrong-password')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(Pan123WebDavError) as caught:
                    await store.delete('v1/data.bin')
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
"""
        assert caught.value.status == 401
        assert 'wrong-password' not in str(caught.value)


class TestBuildForest:
    """The parent/child forest of the collections of one removal call."""

    def test_no_candidates_has_no_forest(self):
        """An empty candidate list is an empty forest."""
        assert build_forest([]) == ({}, [])

    def test_duplicates_are_removed_and_input_order_is_kept(self):
        """A duplicate candidate is one node; roots keep their input order."""
        children, roots = build_forest([
            'ddd/eee', 'aaa/bbb/ccc', 'aaa/bbb', 'aaa/bbb', 'top',
        ])
        assert children == {
            'ddd/eee': [],
            'aaa/bbb/ccc': [],
            'aaa/bbb': ['aaa/bbb/ccc'],
            'top': [],
        }
        assert roots == ['ddd/eee', 'aaa/bbb', 'top']

    def test_the_nearest_candidate_ancestor_is_the_parent(self):
        """A missing intermediate collection does not break the relation."""
        children, roots = build_forest(['aaa', 'aaa/bbb/ccc'])
        assert children == {'aaa': ['aaa/bbb/ccc'], 'aaa/bbb/ccc': []}
        assert roots == ['aaa']

    def test_unrelated_trees_are_separate_roots(self):
        """Collections of different trees do not wait for one another."""
        children, roots = build_forest(['aaa/bbb/ccc', 'ddd/eee'])
        assert children == {'aaa/bbb/ccc': [], 'ddd/eee': []}
        assert roots == ['aaa/bbb/ccc', 'ddd/eee']


class TestRemoveDirs:
    """Removing empty collections without recursing into a non-empty one."""

    @pytest.mark.trio
    async def test_empty_collection_is_removed_after_a_propfind(self, fs, store, uploader, fake_webdav):
        """An empty collection is confirmed with Depth 1 and then deleted."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        await store.delete('v1/data.bin')
        start = len(fake_webdav.requests)
        await store.remove_dirs(['v1'])
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['PROPFIND', 'DELETE']
        assert requests[0][1] == f'{BASE_PATH}/{PREFIX}/v1/'
        assert requests[0][2]['depth'] == '1'
        assert requests[1][1] == f'{BASE_PATH}/{PREFIX}/v1/'
        assert full('v1') not in fake_webdav.dirs
        assert full('v1') not in fake_webdav.ghost_dirs

    @pytest.mark.trio
    async def test_a_non_empty_collection_is_never_deleted(self, fs, store, uploader, fake_webdav):
        """A collection that still holds a file is kept; DELETE is recursive."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        start = len(fake_webdav.requests)
        await store.remove_dirs(['v1'])
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['PROPFIND']
        assert full('v1') in fake_webdav.dirs
        assert fake_webdav.file(full('v1/data.bin')).data == b'data'

    @pytest.mark.trio
    async def test_a_nested_empty_collection_does_not_block_its_parent(
            self, fs, store, uploader, fake_webdav):
        """A deleted child still visible in the parent listing does not keep the parent."""
        fake_webdav.ghost_deleted_dirs = True
        await uploader.put(fs, store, 'v1/deep/data.bin', b'data')
        await store.delete('v1/deep/data.bin')
        await store.remove_dirs(['v1/deep', 'v1'])
        assert full('v1/deep') not in fake_webdav.dirs
        assert full('v1') not in fake_webdav.dirs
        assert full('v1/deep') not in fake_webdav.ghost_dirs

    @pytest.mark.trio
    async def test_child_is_removed_before_parent_whatever_the_input_order(
            self, fs, store, uploader, fake_webdav):
        """The parent waits for its child even when the parent is listed first."""
        fake_webdav.ghost_deleted_dirs = True
        await uploader.put(fs, store, 'v1/deep/data.bin', b'data')
        await store.delete('v1/deep/data.bin')
        await store.remove_dirs(['v1', 'v1/deep'])
        assert full('v1/deep') not in fake_webdav.dirs
        assert full('v1') not in fake_webdav.dirs
        assert full('v1/deep') not in fake_webdav.ghost_dirs

    @pytest.mark.trio
    async def test_a_missing_collection_is_ignored(self, store):
        """Removing a collection that is already gone is a success."""
        with logger.mock_capture_writer() as capture:
            await store.remove_dirs(['v1/never'])
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/never/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/never/'
"""

    @pytest.mark.trio
    async def test_progress_reports_each_candidate_before_its_check(
            self, store, fake_webdav, monkeypatch):
        """Each candidate is reported before its confirm request starts."""
        for name in ('v1', 'v2'):
            fake_webdav.ensure_dirs(full(name))
        events = []
        seen = {}
        original = store.api.propfind

        async def recording(key, depth=0, collection=False):
            if depth == 1:
                relative = key[len(PREFIX) + 1:]
                seen[relative] = list(events)
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', recording)
        await store.remove_dirs(['v1', 'v2'], on_progress=events.append)
        assert sorted(events) == ['v1', 'v2']
        for name in ('v1', 'v2'):
            assert name in seen[name]
        assert full('v1') not in fake_webdav.dirs
        assert full('v2') not in fake_webdav.dirs

    @pytest.mark.trio
    async def test_sibling_collections_are_removed_concurrently(
            self, store, fake_webdav, monkeypatch):
        """Sibling candidates start together instead of one after another."""
        for name in ('a', 'b', 'c'):
            fake_webdav.ensure_dirs(full(name))
        original = store.api.propfind
        started = []
        release = trio.Event()

        async def gated_propfind(key, depth=0, collection=False):
            if depth == 1 and key != PREFIX:
                started.append(key)
                await release.wait()
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', gated_propfind)
        done = []

        async def run_remove():
            await store.remove_dirs(['a', 'b', 'c'])
            done.append(True)

        async with trio.open_nursery() as nursery:
            nursery.start_soon(run_remove)
            with trio.fail_after(5):
                while len(started) < 3:
                    await trio.sleep(0)
            assert sorted(started) == sorted(full(name) for name in ('a', 'b', 'c'))
            release.set()
        assert done == [True]
        assert all(full(name) not in fake_webdav.dirs for name in ('a', 'b', 'c'))

    @pytest.mark.trio
    async def test_an_unrelated_tree_does_not_wait_for_a_deeper_chain(
            self, store, fake_webdav, monkeypatch):
        """A pending child chain blocks its parent, not another tree."""
        fake_webdav.ensure_dirs(full('aaa/bbb/ccc'))
        fake_webdav.ensure_dirs(full('ddd/eee'))
        original = store.api.propfind
        started = trio.Event()
        release = trio.Event()

        async def gated_propfind(key, depth=0, collection=False):
            if depth == 1 and key == full('aaa/bbb/ccc'):
                started.set()
                await release.wait()
            return await original(key, depth=depth, collection=collection)

        monkeypatch.setattr(store.api, 'propfind', gated_propfind)
        done = []

        async def run_remove():
            await store.remove_dirs(['aaa/bbb/ccc', 'ddd/eee'])
            done.append(True)

        async with trio.open_nursery() as nursery:
            nursery.start_soon(run_remove)
            with trio.fail_after(5):
                await started.wait()
                while full('ddd/eee') in fake_webdav.dirs:
                    await trio.sleep(0)
            assert full('aaa/bbb/ccc') in fake_webdav.dirs
            release.set()
        assert done == [True]
        assert full('aaa/bbb/ccc') not in fake_webdav.dirs
        assert full('ddd/eee') not in fake_webdav.dirs

    @pytest.mark.trio
    async def test_a_failed_delete_does_not_stop_the_others(self, fake_webdav, store):
        """A failed delete is logged as a warning and the next collection is removed."""
        fake_webdav.ensure_dirs(full('v1'))
        fake_webdav.ensure_dirs(full('v2'))
        fake_webdav.fail_delete_keys.add(full('v1'))
        store.api._client.REQUEST_ATTEMPTS = 1
        with logger.mock_capture_writer() as capture:
            await store.remove_dirs(['v1', 'v2'])
        assert full('v1') in fake_webdav.dirs
        assert full('v2') not in fake_webdav.dirs
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/'
WARNING | Cannot remove WebDAV collection "Author_Repo_master/v1": DELETE of "Author_Repo_master/v1" failed: 500 Internal Server Error
"""


class TestErrors:
    """The failures of the API become the errors of the store layer."""

    @pytest.mark.trio
    async def test_a_wrong_password_is_a_store_error_without_the_secret(self, fake_webdav):
        """A wrong credential answers 401 and the message never names it."""
        store = make_store(fake_webdav, password='the-wrong-password')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(Pan123WebDavError) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/Author_Repo_master/'
"""
        assert caught.value.status == 401
        assert 'the-wrong-password' not in str(caught.value)
        assert len(fake_webdav.requests) == 1

    @pytest.mark.trio
    async def test_a_wrong_username_is_a_store_error_without_the_secret(self, fake_webdav):
        """A wrong username is refused the same way."""
        store = make_store(fake_webdav, username='the-wrong-user')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(Pan123WebDavError) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '401 Unauthorized' for url 'http://fake-pan123.local/webdav/Author_Repo_master/'
"""
        assert caught.value.status == 401
        assert 'the-wrong-user' not in str(caught.value)

    @pytest.mark.trio
    async def test_a_missing_base_on_put_is_bucket_not_found(self, fs, fake_webdav):
        """MKCOL of the first collection below a missing BaseUrl is BucketNotFound."""
        store = make_store(fake_webdav, 'ws', base_url='http://fake-pan123.local/missing')
        fs.create_file('/data.bin', contents=b'data')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(BucketNotFound) as caught:
                    await store.put('v1/data.bin', '/data.bin', 4, hashlib.md5(b'data').hexdigest())
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/missing/ws/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/missing/ws/'
"""
        assert 'BaseUrl' in str(caught.value)
        assert [request[0] for request in fake_webdav.requests] == ['MKCOL']

    @pytest.mark.trio
    async def test_server_error_after_retries(self, fake_webdav, autojump_clock):
        """A repeated 500 is a Pan123WebDavError carrying the status."""
        fake_webdav.fail_next_requests = 10
        store = make_store(fake_webdav)
        store.api._client.REQUEST_ATTEMPTS = 2
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError) as caught:
                    await store.list()
        finally:
            await store.aclose()
        assert caught.value.status == 500
        # two attempts, both recorded
        assert len(fake_webdav.requests) == 2
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/" failed (attempt 1/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/" failed (attempt 2/2): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/'
"""

    @pytest.mark.trio
    async def test_put_status_error_after_retries(self, fs, fake_webdav, autojump_clock):
        """A PUT that always answers 500 fails after REQUEST_ATTEMPTS attempts."""
        fake_webdav.fail_put_keys.add(full('v1/data.bin'))
        fs.create_file('/data.bin', contents=b'data')
        store = make_store(fake_webdav)
        store.api._client.REQUEST_ATTEMPTS = 3
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(Pan123WebDavError) as caught:
                    await store.put('v1/data.bin', '/data.bin', 4, hashlib.md5(b'data').hexdigest())
        finally:
            await store.aclose()
        assert caught.value.status == 500
        assert len([request for request in fake_webdav.requests if request[0] == 'PUT']) == 3
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 2/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 1/1): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin" failed (attempt 3/3): RetryableStatusError: Server error '500 Internal Server Error' for url 'http://fake-pan123.local/webdav/Author_Repo_master/v1/data.bin'
"""


class TestConcurrency:
    """The store is shared by the tasks of an upload."""

    @pytest.mark.trio
    async def test_concurrent_puts(self, fs, store, fake_webdav):
        """Eight tasks write eight keys at once, all of them arrive."""
        contents = {}
        for index in range(8):
            data = b'concurrent %d' % index
            path = '/concurrent-%d.bin' % index
            fs.create_file(path, contents=data)
            contents[index] = (path, data)

        async def upload(index):
            path, data = contents[index]
            await store.put(
                'v1/c%d.bin' % index, path, len(data), hashlib.md5(data).hexdigest())

        async with trio.open_nursery() as nursery:
            for index in range(8):
                nursery.start_soon(upload, index)
        assert sorted((await store.list()).objects) == sorted(
            'v1/c%d.bin' % index for index in range(8))
        assert len(fake_webdav.files) == 8

    @pytest.mark.trio
    async def test_concurrent_puts_create_each_collection_once(
            self, fs, store, fake_webdav, monkeypatch):
        """Concurrent puts share one MKCOL per collection instead of racing.

        123pan answers 423 Locked when two MKCOLs hit the same collection; the
        store serializes the creation of each collection and the waiters skip
        the MKCOL once the first one created it.
        """
        original = store.api.mkcol
        first_started = trio.Event()
        release = trio.Event()
        called = []

        async def gated_mkcol(key):
            called.append(key)
            first_started.set()
            await release.wait()
            return await original(key)

        monkeypatch.setattr(store.api, 'mkcol', gated_mkcol)
        contents = {}
        for index in range(8):
            data = b'concurrent %d' % index
            path = '/shared-%d.bin' % index
            fs.create_file(path, contents=data)
            contents[index] = (path, data)

        async def upload(index):
            path, data = contents[index]
            await store.put(
                'v1/shared/c%d.bin' % index, path, len(data), hashlib.md5(data).hexdigest())

        async with trio.open_nursery() as nursery:
            for index in range(8):
                nursery.start_soon(upload, index)
            await first_started.wait()
            await trio.testing.wait_all_tasks_blocked()
            # one MKCOL holds the collection lock; the other puts wait on it
            assert called == [PREFIX]
            release.set()
        assert sorted(fake_webdav.files) == sorted(
            full('v1/shared/c%d.bin' % index) for index in range(8))
        mkcols = [request[1] for request in fake_webdav.requests if request[0] == 'MKCOL']
        assert mkcols == [
            f'{BASE_PATH}/{PREFIX}/',
            f'{BASE_PATH}/{PREFIX}/v1/',
            f'{BASE_PATH}/{PREFIX}/v1/shared/',
        ]


class TestCdnConfiguration:
    """The direct-link settings of the store constructor."""

    @pytest.mark.trio
    async def test_the_direct_channel_is_disabled_by_default(self):
        """Without a direct base URL the store has no CDN API."""
        store = Pan123WebDavStore('https://host/dav', 'u', 'p')
        try:
            assert store.cdn_api is None
            assert store.readback_max_bytes == 1 << 20
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_direct_settings_build_the_cdn_api(self):
        """The direct URL, timeout, concurrency and bound reach the CDN API."""
        store = Pan123WebDavStore(
            'https://host/dav', 'u', 'p',
            direct_base_url='https://vip.123pan.cn/123/pack/',
            readback_max_bytes=1234,
            readback_timeout=12.5,
            cdn_concurrency={'default': 3},
        )
        try:
            assert store.readback_max_bytes == 1234
            assert store.cdn_api is not None
            assert store.cdn_api.base_url == 'https://vip.123pan.cn/123/pack'
            assert store.cdn_api.timeout == 12.5
            assert store.cdn_api.default_concurrency == 3
        finally:
            await store.aclose()

    @pytest.mark.parametrize('kwargs', [
        {'direct_base_url': ''},
        {'direct_base_url': None},
        {'direct_base_url': 'https://vip.123pan.cn/123/pack', 'readback_max_bytes': 0},
    ])
    @pytest.mark.trio
    async def test_the_direct_channel_can_be_turned_off(self, kwargs):
        """An empty URL or a zero bound leaves the CDN API unbuilt."""
        store = Pan123WebDavStore('https://host/dav', 'u', 'p', **kwargs)
        try:
            assert store.cdn_api is None
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_init_validation_of_the_direct_settings(self):
        """A broken direct URL or bound is a ValueError before any request."""
        with pytest.raises(ValueError, match='http or https'):
            Pan123WebDavStore(
                'https://host/dav', 'u', 'p', direct_base_url='ftp://vip.example/pack')
        with pytest.raises(ValueError, match='query or a fragment'):
            Pan123WebDavStore(
                'https://host/dav', 'u', 'p',
                direct_base_url='https://vip.example/pack?x=1')
        with pytest.raises(ValueError, match='credentials'):
            Pan123WebDavStore(
                'https://host/dav', 'u', 'p',
                direct_base_url='https://user:pass@vip.example/pack')
        with pytest.raises(ValueError, match='http or https'):
            Pan123WebDavStore(
                'https://host/dav', 'u', 'p', direct_base_url='ftp://vip.example/pack',
                readback_max_bytes=0)
        with pytest.raises(ValueError, match='readback_max_bytes'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', readback_max_bytes=-1)
        with pytest.raises(ValueError, match='readback_max_bytes'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', readback_max_bytes='many')
        with pytest.raises(ValueError, match='readback_max_bytes'):
            Pan123WebDavStore('https://host/dav', 'u', 'p', readback_max_bytes=True)

    @pytest.mark.trio
    async def test_aclose_closes_both_created_clients(self):
        """Both API clients the store created are closed by aclose()."""
        store = Pan123WebDavStore(
            'https://host/dav', 'u', 'p',
            direct_base_url='https://vip.example/123/pack')
        raw_api = store.api._client._get_aclient()
        raw_cdn = store.cdn_api._client._get_aclient()
        try:
            assert raw_api.is_closed is False
            assert raw_cdn.is_closed is False
        finally:
            await store.aclose()
        assert raw_api.is_closed is True
        assert raw_cdn.is_closed is True

    @pytest.mark.trio
    async def test_an_injected_client_is_shared_and_never_closed(self, fake_webdav):
        """The store hands the injected client to both APIs and leaves it open."""
        store = fake_webdav.store(prefix=PREFIX)
        await store.aclose()
        assert fake_webdav._clients[-1].is_closed is False


class TestVerifyCdn:
    """Proving one object by reading it back through the public direct link."""

    @pytest.mark.trio
    async def test_reads_back_the_digest(self, cdn_store, fake_webdav):
        """The read-back bytes are hashed and returned, never compared here."""
        data = b'direct bytes'
        fake_webdav.store_file(full('v1/data.bin'), data)
        info = ObjectInfo(size=len(data), last_modified=0.0)
        start = len(fake_webdav.requests)
        assert await cdn_store.verify_cdn('v1/data.bin', info) == (
            hashlib.md5(data).hexdigest())
        requests = fake_webdav.requests[start:]
        assert [request[0] for request in requests] == ['GET', 'GET']
        assert all(
            request[1].startswith(fake_webdav.direct_base_path + '/') for request in requests)
        assert all('authorization' not in request[2] for request in requests)

    @pytest.mark.trio
    async def test_a_size_different_from_the_listing_falls_back(
            self, cdn_store, fake_webdav):
        """The expected listing size guards the read-back before hashing."""
        data = b'data'
        fake_webdav.store_file(full('v1/data.bin'), data)
        info = ObjectInfo(size=len(data) + 1, last_modified=0.0)
        with pytest.raises(CdnVerifyUnavailable, match='expected 5') as caught:
            await cdn_store.verify_cdn('v1/data.bin', info)
        assert not isinstance(caught.value, ObjectNotFound)

    @pytest.mark.trio
    async def test_a_missing_or_unavailable_key_is_not_object_not_found(
            self, cdn_store, fake_webdav):
        """403 code 1023 means the channel has no answer, never ObjectNotFound."""
        data = b'data'
        fake_webdav.store_file(full('v1/data.bin'), data)
        fake_webdav.direct_unavailable_keys.add(full('v1/data.bin'))
        info = ObjectInfo(size=len(data), last_modified=0.0)
        for relative in ('v1/data.bin', 'v1/missing.bin'):
            with pytest.raises(CdnVerifyUnavailable) as caught:
                await cdn_store.verify_cdn(relative, info)
            assert not isinstance(caught.value, ObjectNotFound)
            message = str(caught.value)
            assert '403' in message
            assert '1023' in message

    @pytest.mark.trio
    async def test_a_server_error_falls_back(self, cdn_store, fake_webdav):
        """A 5xx after retries cannot prove anything and falls back."""
        data = b'data'
        fake_webdav.store_file(full('v1/data.bin'), data)
        fake_webdav.direct_fail_keys.add(full('v1/data.bin'))
        cdn_store.cdn_api._client.REQUEST_ATTEMPTS = 1
        info = ObjectInfo(size=len(data), last_modified=0.0)
        with logger.mock_capture_writer():
            with pytest.raises(CdnVerifyUnavailable, match='500'):
                await cdn_store.verify_cdn('v1/data.bin', info)

    @pytest.mark.trio
    async def test_an_empty_object_416_falls_back(self, cdn_store, fake_webdav):
        """The stable CDN answers 416 for a zero-byte object, so it falls back."""
        fake_webdav.store_file(full('v1/empty.bin'), b'')
        info = ObjectInfo(size=0, last_modified=0.0)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CdnVerifyUnavailable, match='416') as caught:
                await cdn_store.verify_cdn('v1/empty.bin', info)
        # the message of the status error is httpx's own: the reason phrase of
        # the status comes from the table of its version
        phrase = httpx2.Response(416).reason_phrase
        assert capture.concat() == f"""\
WARNING | Request to "http://vip.fake-pan123.local/test-uid/pack/Author_Repo_master/v1/empty.bin" failed (attempt 1/3): HTTPStatusError: Client error '416 {phrase}' for url 'https://test-uid.cdn.123clouddisk.com/test-uid/pack/Author_Repo_master/v1/empty.bin'
"""
        assert not isinstance(caught.value, ObjectNotFound)

    @pytest.mark.trio
    async def test_a_body_over_the_bound_falls_back(self, fake_webdav):
        """A body larger than readback_max_bytes is refused and falls back."""
        data = b'data'
        fake_webdav.store_file(full('v1/data.bin'), data)
        store = fake_webdav.store(prefix=PREFIX, readback_max_bytes=3)
        info = ObjectInfo(size=len(data), last_modified=0.0)
        try:
            with pytest.raises(CdnVerifyUnavailable, match='exceeds'):
                await store.verify_cdn('v1/data.bin', info)
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_a_different_body_yields_its_own_digest(
            self, cdn_store, fake_webdav):
        """A complete body of another content is hashed, without a fallback."""
        data = b'good'
        fake_webdav.store_file(full('v1/data.bin'), data)
        fake_webdav.direct_body_override[full('v1/data.bin')] = b'evil'
        info = ObjectInfo(size=len(data), last_modified=0.0)
        start = len(fake_webdav.requests)
        assert await cdn_store.verify_cdn('v1/data.bin', info) == (
            hashlib.md5(b'evil').hexdigest())
        requests = fake_webdav.requests[start:]
        assert len(requests) == 2
        assert all(
            request[1].startswith(fake_webdav.direct_base_path + '/') for request in requests)

    @pytest.mark.trio
    async def test_unconfigured_or_invalid_arguments(self, fake_webdav):
        """No direct channel is an unavailable answer; an invalid key is ValueError."""
        data = b'data'
        fake_webdav.store_file(full('v1/data.bin'), data)
        info = ObjectInfo(size=len(data), last_modified=0.0)
        store = make_store(fake_webdav)
        try:
            with pytest.raises(CdnVerifyUnavailable, match='not configured'):
                await store.verify_cdn('v1/data.bin', info)
            assert fake_webdav.requests == []
            with pytest.raises(ValueError):
                await store.verify_cdn('v1/a#b.bin', info)
            assert fake_webdav.requests == []
        finally:
            await store.aclose()


class TestVerifyManyScheduling:
    """The two-sided scheduler of verify_many() over WebDAV and the direct link."""

    @pytest.mark.trio
    async def test_on_progress_reports_each_proof_when_admitted(self, fake_webdav):
        """A proof reports its event only when admitted, not for the whole batch."""
        store = fake_webdav.store(
            prefix=PREFIX, readback_max_bytes=0, concurrency={'get': 1})
        requests = []
        for name, size in (('a', 10), ('b', 20), ('c', 30)):
            data = bytes([65 + (size // 10)]) * size
            fake_webdav.store_file(full(f'v1/{name}.bin'), data)
            requests.append(verify_request(f'v1/{name}.bin', data))
        events = []
        results = []
        all_done = trio.Event()
        fake_webdav.get_gate = trio.Event()

        async def consume():
            generator = store.verify_many(requests, on_progress=events.append)
            try:
                async for result in generator:
                    results.append(result)
            finally:
                await generator.aclose()
                all_done.set()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(consume)
                    with trio.fail_after(5):
                        while not digest_relative_keys(fake_webdav):
                            await trio.sleep(0)
                    assert [event.relative for event in events] == ['v1/c.bin']
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 0 files, 0.0 MiB; digest: 3 files
"""
            assert [event.relative for event in events] == [
                'v1/c.bin', 'v1/b.bin', 'v1/a.bin']
            assert sorted(result.relative for result in results) == [
                'v1/a.bin', 'v1/b.bin', 'v1/c.bin']
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_cdn_takes_smallest_eligible_and_waits_for_webdav(self, fake_webdav):
        """While WebDAV is blocked, CDN proves the smallest keys and then waits."""
        store = fake_webdav.store(prefix=PREFIX, cdn_concurrency=1)
        fake_webdav.get_gate = trio.Event()
        fake_webdav.direct_gate = trio.Event()
        keys = [f'wheel/p{index}/1.0/file{index}.whl' for index in range(8)]
        requests = []
        expected = {}
        for index, relative in enumerate(keys):
            data = bytes([65 + index]) * (10 * (index + 1))
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
        results = []
        readback_ready = trio.Event()
        all_done = trio.Event()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done, readback_ready, 3)
                    with trio.fail_after(5):
                        # all five WebDAV workers have claimed the largest keys and
                        # wait on the digest gate; the single CDN worker holds the
                        # smallest key behind the direct gate
                        while (len(digest_relative_keys(fake_webdav)) < 5
                               or len(direct_relative_keys(fake_webdav)) < 1):
                            await trio.sleep(0)
                    assert direct_relative_keys(fake_webdav) == [keys[0]]
                    assert results == []
                    fake_webdav.direct_gate.set()
                    with trio.fail_after(5):
                        await readback_ready.wait()
                    # results arrive in completion order; WebDAV is still blocked
                    assert [result.relative for result in results] == keys[:3]
                    assert all(result.md5 == expected[result.relative] for result in results)
                    assert direct_relative_keys(fake_webdav) == [
                        key for key in keys[:3] for _ in range(2)]
                    direct_records = [
                        record for record in fake_webdav.requests
                        if record[1].startswith(fake_webdav.direct_base_path + '/')
                    ]
                    assert all('authorization' not in record[2] for record in direct_records)
                    assert set(digest_relative_keys(fake_webdav)) == set(keys[3:])
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 3 files, 0.0 MiB; digest: 5 files
"""
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_effective_webdav_slots_respect_the_channel_limit(self, fake_webdav):
        """The WebDAV slot count is min(get, default), so the channel limit gates overflow."""
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=1,
            concurrency={'get': 5, 'default': 1})
        fake_webdav.direct_gate = trio.Event()
        fake_webdav.get_gate = trio.Event()
        keys = [f'wheel/p{index}/1.0/file{index}.whl' for index in range(4)]
        requests = []
        expected = {}
        for index, relative in enumerate(keys):
            data = bytes([65 + index]) * (10 * (index + 1))
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
        results = []
        all_done = trio.Event()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        while (not direct_relative_keys(fake_webdav)
                               or not digest_relative_keys(fake_webdav)):
                            await trio.sleep(0)
                    # the channel limit leaves one WebDAV slot: the largest key is
                    # proven by the digest and the smallest overflows to the direct
                    # link, rather than the five get slots claiming every key
                    assert digest_relative_keys(fake_webdav) == [keys[3]]
                    assert direct_relative_keys(fake_webdav) == [keys[0]]
                    fake_webdav.get_gate.set()
                    fake_webdav.direct_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 2 files, 0.0 MiB; digest: 2 files
"""
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_webdav_proves_small_files_when_cdn_is_blocked(self, fake_webdav):
        """A slow direct link lets WebDAV claim small eligible keys too."""
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=1, concurrency={'get': 1})
        fake_webdav.direct_gate = trio.Event()
        fake_webdav.get_gate = trio.Event()
        keys = [f'wheel/p{index}/1.0/file{index}.whl' for index in range(4)]
        requests = []
        expected = {}
        for index, relative in enumerate(keys):
            data = bytes([65 + index]) * (10 * (index + 1))
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
        results = []
        proofs_ready = trio.Event()
        all_done = trio.Event()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done, proofs_ready, 3)
                    with trio.fail_after(5):
                        while (not direct_relative_keys(fake_webdav)
                               or not digest_relative_keys(fake_webdav)):
                            await trio.sleep(0)
                    # the direct worker holds the smallest key; the single WebDAV
                    # worker waits on the largest key at the digest gate
                    assert direct_relative_keys(fake_webdav) == [keys[0]]
                    assert digest_relative_keys(fake_webdav) == [keys[3]]
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await proofs_ready.wait()
                    assert {result.relative for result in results} == set(keys[1:])
                    assert all(result.md5 == expected[result.relative] for result in results)
                    # the smallest key holds the single direct-link task; the others
                    # were proven by the WebDAV digest even though they are small
                    assert direct_relative_keys(fake_webdav) == [keys[0]]
                    assert set(digest_relative_keys(fake_webdav)) == set(keys[1:])
                    fake_webdav.direct_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 1 files, 0.0 MiB; digest: 3 files
"""
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_a_single_direct_failure_falls_back_to_webdav(self, fake_webdav):
        """One unavailable direct link is proven by the WebDAV digest instead."""
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=1, concurrency={'get': 1})
        small = 'wheel/a/1.0/a.whl'
        small_data = b'data'
        big = 'wheel/b/1.0/b.whl'
        big_data = b'larger content'
        fake_webdav.store_file(full(small), small_data)
        fake_webdav.store_file(full(big), big_data)
        fake_webdav.direct_unavailable_keys.add(full(small))
        fake_webdav.get_gate = trio.Event()
        fake_webdav.direct_gate = trio.Event()
        requests = [
            verify_request(small, small_data),
            verify_request(big, big_data),
        ]
        expected = {
            small: hashlib.md5(small_data).hexdigest(),
            big: hashlib.md5(big_data).hexdigest(),
        }
        results = []
        all_done = trio.Event()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        while (not direct_relative_keys(fake_webdav)
                               or not digest_relative_keys(fake_webdav)):
                            await trio.sleep(0)
                    assert direct_relative_keys(fake_webdav) == [small]
                    assert digest_relative_keys(fake_webdav) == [big]
                    fake_webdav.direct_gate.set()
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 0 files, 0.0 MiB; digest: 2 files
"""
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
            assert direct_relative_keys(fake_webdav) == [small]
            assert sorted(digest_relative_keys(fake_webdav)) == sorted([small, big])
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_a_proven_direct_body_yields_its_own_digest(self, fake_webdav):
        """A complete body of another content is hashed, never a fallback."""
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=1, concurrency={'get': 1})
        small = 'wheel/a/1.0/a.whl'
        small_data = b'good'
        big = 'wheel/b/1.0/b.whl'
        big_data = b'x' * 20
        fake_webdav.store_file(full(small), small_data)
        fake_webdav.store_file(full(big), big_data)
        fake_webdav.direct_body_override[full(small)] = b'evil'
        fake_webdav.get_gate = trio.Event()
        requests = [
            verify_request(small, small_data),
            verify_request(big, big_data),
        ]
        expected = {
            small: hashlib.md5(b'evil').hexdigest(),
            big: hashlib.md5(big_data).hexdigest(),
        }
        results = []
        all_done = trio.Event()

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        while len(results) < 1:
                            await trio.sleep(0)
                    assert [(result.relative, result.md5) for result in results] == [
                        (small, hashlib.md5(b'evil').hexdigest())]
                    assert direct_relative_keys(fake_webdav) == [small, small]
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert capture.concat() == """\
INFO | readback: 1 files, 0.0 MiB; digest: 1 files
"""
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
            assert direct_relative_keys(fake_webdav) == [small, small]
            assert digest_relative_keys(fake_webdav) == [big]
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_three_consecutive_failures_open_the_breaker(self, fake_webdav):
        """After three fallbacks the rest of the batch uses WebDAV only."""
        fake_webdav.direct_unavailable = True
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=4, concurrency={'get': 1})
        fake_webdav.get_gate = trio.Event()
        keys = [f'wheel/p{index}/1.0/file{index}.whl' for index in range(6)]
        requests = []
        expected = {}
        for index, relative in enumerate(keys):
            data = bytes([65 + index]) * (10 * (index + 1))
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
        results = []
        all_done = trio.Event()
        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        # the four CDN workers issue their direct-link requests
                        # and wait on the digest gate in their fallback
                        while len(direct_relative_keys(fake_webdav)) < 4:
                            await trio.sleep(0)
                        while 'CDN readback disabled' not in capture.concat():
                            await trio.sleep(0)
                    # the four CDN workers claimed the four smallest keys; once
                    # the breaker opened, no further direct-link request is made
                    assert sorted(direct_relative_keys(fake_webdav)) == sorted(keys[:4])
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
                text = capture.concat()
        finally:
            await store.aclose()
        assert sorted((result.relative, result.md5) for result in results) == sorted(
            expected.items())
        assert sorted(direct_relative_keys(fake_webdav)) == sorted(keys[:4])
        assert sorted(digest_relative_keys(fake_webdav)) == sorted(keys)
        warning_lines = [
            line for line in text.splitlines() if line.startswith('WARNING |')]
        assert len(warning_lines) == 1
        assert 'after 3 consecutive failures' in warning_lines[0]
        assert '3 object(s) fell back to the WebDAV digest' in warning_lines[0]
        assert '403' in warning_lines[0]
        assert '1023' in warning_lines[0]
        assert 'INFO | readback: 0 files, 0.0 MiB; digest: 6 files' in text

    @pytest.mark.trio
    async def test_a_success_resets_the_consecutive_failure_count(self, fake_webdav):
        """A successful read-back breaks the failure streak, so no breaker opens."""
        store = fake_webdav.store(
            prefix=PREFIX, cdn_concurrency=4, concurrency={'get': 1})
        keys = [f'wheel/p{index}/1.0/file{index}.whl' for index in range(5)]
        requests = []
        expected = {}
        for index, relative in enumerate(keys):
            data = bytes([65 + index]) * (10 * (index + 1))
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
        for index in (0, 1, 3):
            fake_webdav.direct_unavailable_keys.add(full(keys[index]))
        gates = {full(relative): trio.Event() for relative in keys[:4]}
        fake_webdav.direct_gates = gates
        fake_webdav.get_gate = trio.Event()
        results = []
        all_done = trio.Event()

        async def wait_results(count):
            with trio.fail_after(5):
                while len(results) < count:
                    await trio.sleep(0)

        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        # the four CDN workers hold keys 0..3 behind their gates
                        # and the WebDAV worker holds key 4 at the digest gate
                        while (sorted(direct_relative_keys(fake_webdav)) != sorted(keys[:4])
                               or not digest_relative_keys(fake_webdav)):
                            await trio.sleep(0)
                    fake_webdav.get_gate.set()
                    await wait_results(1)
                    assert results[0].relative == keys[4]
                    # release the direct-link workers in order so the failure
                    # streak follows the order of the keys
                    for count, index in enumerate(range(4), start=2):
                        gates[full(keys[index])].set()
                        await wait_results(count)
                    with trio.fail_after(5):
                        await all_done.wait()
                text = capture.concat()
            assert sorted((result.relative, result.md5) for result in results) == sorted(
                expected.items())
            assert 'CDN readback disabled' not in text
            assert sorted(direct_relative_keys(fake_webdav)) == sorted([
                keys[0], keys[1], keys[2], keys[2], keys[3]])
            assert sorted(digest_relative_keys(fake_webdav)) == sorted([
                keys[0], keys[1], keys[3], keys[4]])
            assert 'INFO | readback: 1 files, 0.0 MiB; digest: 4 files' in text
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_results_once_and_summary_counts(self, fake_webdav):
        """Every request is reported once and the summary counts both channels."""
        store = fake_webdav.store(
            prefix=PREFIX, readback_max_bytes=500_000, concurrency={'get': 1})
        requests = []
        expected = {}
        wheel_keys = []
        for index in range(3):
            relative = f'wheel/p{index}/1.0/file{index}.whl'
            data = bytes([65 + index]) * 300_000
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
            wheel_keys.append(relative)
        pack_keys = []
        for index in range(2):
            relative = f'packrepo/c{index}/full.pack'
            data = bytes([75 + index]) * 600_000
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
            expected[relative] = hashlib.md5(data).hexdigest()
            pack_keys.append(relative)
        fake_webdav.get_gate = trio.Event()
        results = []
        all_done = trio.Event()
        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(
                        stream_verify, store, requests, results, all_done)
                    with trio.fail_after(5):
                        while len(results) < 3:
                            await trio.sleep(0)
                    # the three wheels were read back while the WebDAV worker
                    # waits on the first pack at the digest gate
                    assert {result.relative for result in results} == set(wheel_keys)
                    fake_webdav.get_gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
                text = capture.concat()
        finally:
            await store.aclose()
        assert len(results) == len(requests)
        assert sorted((result.relative, result.md5) for result in results) == sorted(
            expected.items())
        assert text == (
            'INFO | readback: 3 files, 0.9 MiB; digest: 2 files\n')
        assert sorted(set(direct_relative_keys(fake_webdav))) == sorted(wheel_keys)
        assert sorted(set(digest_relative_keys(fake_webdav))) == sorted(pack_keys)

    @pytest.mark.trio
    async def test_disabled_readback_uses_webdav_only(self, fake_webdav):
        """With the direct channel off, verify_many() proves through WebDAV only."""
        for kwargs in (
                {'direct_base_url': None},
                {'readback_max_bytes': 0}):
            fake_webdav.files.clear()
            fake_webdav.requests.clear()
            relative = 'wheel/a/1.0/a.whl'
            data = b'data'
            fake_webdav.store_file(full(relative), data)
            store = fake_webdav.store(prefix=PREFIX, **kwargs)
            with logger.mock_capture_writer() as capture:
                try:
                    results = await collect_verify(
                        store, [verify_request(relative, data)])
                finally:
                    await store.aclose()
            assert capture.concat() == """\
INFO | readback: 0 files, 0.0 MiB; digest: 1 files
"""
            assert [(result.relative, result.md5, result.via) for result in results] == [
                (relative, hashlib.md5(data).hexdigest(), 'webdav')]
            assert direct_relative_keys(fake_webdav) == []
            assert digest_relative_keys(fake_webdav) == [relative]

    @pytest.mark.trio
    async def test_results_report_the_channel_that_proved_them(self, fake_webdav):
        """A read-back result says cdn, a digest result says webdav."""
        store = fake_webdav.store(
            prefix=PREFIX, readback_max_bytes=10, cdn_concurrency=1,
            concurrency={'get': 1})
        small = 'wheel/a/1.0/a.whl'
        small_data = b'12345'
        big = 'wheel/b/1.0/b.whl'
        big_data = b'x' * 20
        fake_webdav.store_file(full(small), small_data)
        fake_webdav.store_file(full(big), big_data)
        with logger.mock_capture_writer() as capture:
            try:
                results = await collect_verify(store, [
                    verify_request(small, small_data),
                    verify_request(big, big_data),
                ])
            finally:
                await store.aclose()
        assert capture.concat() == """\
INFO | readback: 1 files, 0.0 MiB; digest: 1 files
"""
        assert {result.relative: result.via for result in results} == {
            small: 'cdn',
            big: 'webdav',
        }

    @pytest.mark.trio
    async def test_a_fallback_result_reports_webdav(self, fake_webdav):
        """A direct-link failure proven by the digest reports webdav."""
        store = fake_webdav.store(
            prefix=PREFIX, readback_max_bytes=100, cdn_concurrency=1,
            concurrency={'get': 1})
        relative = 'wheel/a/1.0/a.whl'
        data = b'data'
        fake_webdav.store_file(full(relative), data)
        fake_webdav.direct_unavailable_keys.add(full(relative))
        with logger.mock_capture_writer() as capture:
            try:
                results = await collect_verify(
                    store, [verify_request(relative, data)])
            finally:
                await store.aclose()
        assert capture.concat() == """\
INFO | readback: 0 files, 0.0 MiB; digest: 1 files
"""
        assert [(result.relative, result.md5, result.via) for result in results] == [
            (relative, hashlib.md5(data).hexdigest(), 'webdav')]

    @pytest.mark.trio
    async def test_missing_key_yields_empty_digest_and_others_continue(
            self, cdn_store, fake_webdav):
        """A missing key yields '', the other proofs still finish."""
        ok_relative = 'wheel/ok/1.0/ok.whl'
        ok_data = b'ok'
        changed_relative = 'wheel/changed/1.0/changed.whl'
        changed_data = b'stored'
        missing_relative = 'wheel/missing/1.0/missing.whl'
        fake_webdav.store_file(full(ok_relative), ok_data)
        fake_webdav.store_file(full(changed_relative), changed_data)
        requests = [
            verify_request(ok_relative, ok_data),
            verify_request(changed_relative, changed_data),
            verify_request(missing_relative, b'miss'),
        ]
        with logger.mock_capture_writer() as capture:
            results = await collect_verify(cdn_store, requests)
        assert capture.concat() == """\
WARNING | Request to "http://fake-pan123.local/webdav/Author_Repo_master/wheel/missing/1.0/missing.whl" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-pan123.local/webdav/Author_Repo_master/wheel/missing/1.0/missing.whl'
INFO | readback: 0 files, 0.0 MiB; digest: 3 files
"""
        assert sorted((result.relative, result.md5) for result in results) == sorted([
            (ok_relative, hashlib.md5(ok_data).hexdigest()),
            (changed_relative, hashlib.md5(changed_data).hexdigest()),
            (missing_relative, ''),
        ])
        assert len(results) == 3
        # whichever channel proved the missing key, it yields '' and never
        # prevents the other proofs from completing

    @pytest.mark.trio
    async def test_incomplete_store_propagates_and_aborts_the_batch(
            self, fake_webdav):
        """A WebDAV proof without a digest propagates IncompleteStore."""
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
        store = fake_webdav.store(prefix=PREFIX, readback_max_bytes=3)
        requests = []
        for index in range(2):
            relative = f'packrepo/c{index}/full.pack'
            data = b'pack %d' % index
            fake_webdav.store_file(full(relative), data)
            requests.append(verify_request(relative, data))
        fake_webdav.direct_get = 'no_digest'
        try:
            with pytest.raises(IncompleteStore, match='no content digest header'):
                await collect_verify(store, requests)
        finally:
            await store.aclose()
        assert direct_relative_keys(fake_webdav) == []

    @pytest.mark.trio
    async def test_put_and_verify_never_touch_the_direct_link(
            self, fs, fake_webdav, uploader):
        """The write proof stays on the WebDAV 302, even with CDN configured."""
        store = fake_webdav.store(prefix=PREFIX)
        try:
            data = b'payload'
            relative = 'wheel/a/1.0/a.whl'
            info = await uploader.put(fs, store, relative, data)
            assert info.md5 == hashlib.md5(data).hexdigest()
            listed = (await store.list()).objects[relative]
            start = len(fake_webdav.requests)
            assert await store.verify(
                relative, hashlib.md5(data).hexdigest(), listed) is True
            assert direct_relative_keys(fake_webdav) == []
            requests = fake_webdav.requests[start:]
            assert [request[0] for request in requests] == ['GET']
            assert requests[0][2]['range'] == 'bytes=0-0'
        finally:
            await store.aclose()
