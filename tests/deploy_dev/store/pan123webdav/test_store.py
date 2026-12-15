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
import pytest
import trio

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store import BucketNotFound, Capabilities, ObjectInfo, ObjectNotFound
from alasio.deploy_dev.store.pan123webdav import Pan123WebDavError, Pan123WebDavStore
from alasio.deploy_dev.store.pan123webdav.api import DEFAULT_CONCURRENCY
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
        with pytest.raises(Pan123WebDavError, match='declared 10 bytes'):
            await store.put('v1/short.bin', '/short.bin', 10, hashlib.md5(data).hexdigest())
        assert [request for request in fake_webdav.requests if request[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_a_failed_proof_uploads_the_file_again(
            self, fs, store, uploader, fake_webdav):
        """Upload -> digest mismatch -> upload again; the second proof succeeds."""
        fake_webdav.wrong_digest_checks = 1
        data = b'the bytes that were sent'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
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
        with pytest.raises(Pan123WebDavError) as caught:
            await uploader.put(fs, store, 'v1/data.bin', data)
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
        with pytest.raises(Pan123WebDavError) as caught:
            await uploader.put(fs, store, 'v1/bad.bin', data, md5='0' * 32)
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
    async def test_missing_workspace_lists_nothing(self, fake_webdav):
        """First publication: the workspace collection does not exist yet."""
        fake_webdav.now = lambda: 1700000000.0
        store = make_store(fake_webdav, 'never-published')
        try:
            listing = await store.list()
        finally:
            await store.aclose()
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
        try:
            with pytest.raises(BucketNotFound) as caught:
                await store.list()
        finally:
            await store.aclose()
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
        with pytest.raises(ObjectNotFound):
            await store.verify(
                'v1/missing.bin', hashlib.md5(b'').hexdigest(),
                ObjectInfo(size=0, last_modified=0.0))

    @pytest.mark.trio
    async def test_verify_of_a_collection_is_an_error(self, fake_webdav, store):
        """A collection is not an object: the GET used for the digest answers 405."""
        fake_webdav.ensure_dirs(full('v1'))
        with pytest.raises(Pan123WebDavError) as caught:
            await store.verify(
                'v1', hashlib.md5(b'').hexdigest(),
                ObjectInfo(size=0, last_modified=0.0))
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
        with pytest.raises(ObjectNotFound):
            await store.get('v1/missing.bin')

    @pytest.mark.trio
    async def test_get_empty_object(self, fs, store, uploader):
        """An empty object returns b'', not an error."""
        await uploader.put(fs, store, 'v1/empty.bin', b'')
        assert await store.get('v1/empty.bin') == b''

    @pytest.mark.trio
    async def test_get_collection_is_an_error(self, fake_webdav, store):
        """GET of a collection answers 405 and is a store error."""
        fake_webdav.ensure_dirs(full('v1'))
        with pytest.raises(Pan123WebDavError) as caught:
            await store.get('v1')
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
    async def test_delete_is_idempotent(self, fs, store, uploader):
        """A second delete of the same key is a success."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        await store.delete('v1/data.bin')
        await store.delete('v1/data.bin')

    @pytest.mark.trio
    async def test_delete_of_a_missing_key(self, store):
        """A key that never existed is a success as well."""
        await store.delete('v1/never.bin')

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
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.delete('v1/data.bin')
        finally:
            await store.aclose()
        assert caught.value.status == 401
        assert 'wrong-password' not in str(caught.value)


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
    async def test_a_missing_collection_is_ignored(self, store):
        """Removing a collection that is already gone is a success."""
        await store.remove_dirs(['v1/never'])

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
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.list()
        finally:
            await store.aclose()
        assert caught.value.status == 401
        assert 'the-wrong-password' not in str(caught.value)
        assert len(fake_webdav.requests) == 1

    @pytest.mark.trio
    async def test_a_wrong_username_is_a_store_error_without_the_secret(self, fake_webdav):
        """A wrong username is refused the same way."""
        store = make_store(fake_webdav, username='the-wrong-user')
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.list()
        finally:
            await store.aclose()
        assert caught.value.status == 401
        assert 'the-wrong-user' not in str(caught.value)

    @pytest.mark.trio
    async def test_a_missing_base_on_put_is_bucket_not_found(self, fs, fake_webdav):
        """MKCOL of the first collection below a missing BaseUrl is BucketNotFound."""
        store = make_store(fake_webdav, 'ws', base_url='http://fake-pan123.local/missing')
        fs.create_file('/data.bin', contents=b'data')
        try:
            with pytest.raises(BucketNotFound) as caught:
                await store.put('v1/data.bin', '/data.bin', 4, hashlib.md5(b'data').hexdigest())
        finally:
            await store.aclose()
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
