from alasio.logger import logger

"""
The COS store against the fake COS server of the tests.

Every request of these tests goes over the in-process ASGI transport to
fake_cos.FakeCos, which verifies the signature with its own implementation,
checks Content-MD5 before it writes an object and answers the xml documents of
COS. The two sides share the protocol, not the code: a signature the client
gets wrong is refused here, and a value the server reports wrong (size, ETag)
is caught by the assertions.

The file of a PUT lives in the in-memory filesystem of the project, the server
never touches a file: it receives the bytes through the ASGI transport, as the
real one does over the wire.

Every test is async (pytest-trio): the store sends its requests through
AsyncHttpClient and reads the body of an upload through
AtomicFile.read_chunks(), so the tests drive it the way the uploader will. The
backoff of a retry runs on the autojump clock where a test asserts it, so no
test waits the seconds of the real schedule.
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

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store import BucketNotFound, Capabilities, ListProgress, ObjectInfo, ObjectNotFound
from alasio.deploy_dev.store.cos import CosError, CosStore
from alasio.deploy_dev.store.cos.utils import CONNECT_TIMEOUT
from alasio.ext.path.atomic_trio import AtomicFile
from alasio.testing.filesystem import fs  # noqa: F401

# the file drives an in-process starlette app over ASGITransport and keeps its
# files in the fake filesystem of the process: no port, no shared directory, no
# state outside this process, so it is safe beside any other marked file (the
# group of the plugin keeps its own items in one worker, i.e. serial within it)
pytestmark = [
    pytest.mark.parallel,
]

BUCKET = 'alasio-test-1250000000'
REGION = 'ap-shanghai'
PREFIX = 'pack/Author_Repo_master/'

# the endpoint of the fake service: no socket is bound, the host is only what
# the request url and the Host header say. The port is not the default one of
# the scheme, so the authority of the store keeps its port (see TestUrl)
ENDPOINT = 'http://fake-cos.local:9000'


@pytest.fixture
async def store(fake_cos):
    """
    A store bound to the prefix of the test workspace.

    Yields:
        CosStore: The store, closed when the test ends
    """
    store = make_store(fake_cos)
    try:
        yield store
    finally:
        await store.aclose()


def make_store(fake_cos, prefix=PREFIX, **kwargs):
    """
    Build a store of the fake service.

    Args:
        fake_cos (FakeCos): The service the store talks to
        prefix (str): Prefix of the store. Defaults to PREFIX
        **kwargs: Overrides of the constructor arguments (client, secret_key, ...)

    Returns:
        CosStore: The store
    """
    arguments = dict(
        bucket=BUCKET,
        region=REGION,
        secret_id=fake_cos.secret_id,
        secret_key=fake_cos.secret_key,
        endpoint=ENDPOINT,
        prefix=prefix,
        client=AsyncHttpClient(fake_cos.client()),
    )
    arguments.update(kwargs)
    return CosStore(**arguments)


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
            store (CosStore): The store to upload to
            relative (str): Relative key
            data (bytes): Content of the object
            **kwargs: Extra arguments of CosStore.put() (content_type, ...)

        Returns:
            ObjectInfo: What the server reports about the object
        """
        path = self.file(fs, data)
        return await store.put(relative, path, len(data), hashlib.md5(data).hexdigest(), **kwargs)


@pytest.fixture
def uploader():
    """
    Returns:
        Uploader: The helper that writes and uploads a content
    """
    return Uploader()


class TestStoreBasics:
    """The capabilities and the flat key space of the store."""

    @pytest.mark.trio
    async def test_capabilities(self):
        """COS has no collections and promises no dirs capability."""
        assert CosStore.CAPABILITIES == Capabilities(dirs=False)

    @pytest.mark.trio
    async def test_no_direct_link_verb(self, store):
        """The direct-link readback is a 123pan channel, absent from COS."""
        assert not hasattr(store, 'verify_cdn')
        assert not hasattr(store, 'cdn_api')

    @pytest.mark.trio
    async def test_remove_dirs_is_a_noop(self, fs, store, uploader):
        """remove_dirs() does nothing: the keys of COS are flat."""
        data = b'keep me'
        await uploader.put(fs, store, 'v1/data.bin', data)
        assert await store.remove_dirs(['v1', 'v1/deep']) is None
        assert await store.get('v1/data.bin') == data
        assert sorted((await store.list()).objects) == ['v1/data.bin']

    @pytest.mark.trio
    async def test_timeout_is_delegated_to_the_api(self, fake_cos):
        """The timeout of the store reaches the API and defaults to 120 seconds."""
        default = make_store(fake_cos)
        try:
            assert default.timeout == 120.0
            assert default.api.timeout == 120.0
        finally:
            await default.aclose()
        store = make_store(fake_cos, timeout=321)
        try:
            assert store.timeout == 321.0
            assert store.api.timeout == 321.0
            timeout = store.api._request_timeout()
            assert timeout.connect == CONNECT_TIMEOUT
            assert timeout.read == 321.0
            assert timeout.write == 321.0
            assert timeout.pool == CONNECT_TIMEOUT
        finally:
            await store.aclose()


class TestPutGet:
    """A written object reads back with the bytes that were sent."""

    @pytest.mark.trio
    async def test_put_get_roundtrip(self, fs, store, uploader, fake_cos):
        """The bytes, the ETag of its MD5 and the size come back."""
        data = b'\x00\x01hello world' * 100
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum
        assert await store.get('v1/data.bin') == data
        assert fake_cos.get(PREFIX + 'v1/data.bin').data == data
        head = await store.api.head(PREFIX + 'v1/data.bin')
        listed = (await store.list()).objects['v1/data.bin']
        assert listed.size == len(data)
        assert listed.md5 == info.md5
        assert listed.checksum == ''
        assert listed.last_modified == head.last_modified

    @pytest.mark.trio
    async def test_put_reports_the_upload_before_the_request(
            self, fs, store, uploader, fake_cos):
        """on_progress runs once right before the PUT request is sent."""
        calls = []
        await uploader.put(
            fs, store, 'v1/data.bin', b'data',
            on_progress=lambda: calls.append(len(fake_cos.requests)))
        assert len(calls) == 1
        assert fake_cos.requests[calls[0]][0] == 'PUT'

    @pytest.mark.trio
    async def test_nested_key(self, fs, store):
        """A key may be any depth, the path is escaped segment by segment."""
        data = b'nested'
        uploader = Uploader()
        await uploader.put(fs, store, 'v1/deep/folder/data.bin', data)
        assert await store.get('v1/deep/folder/data.bin') == data

    @pytest.mark.trio
    async def test_unicode_key(self, fs, store):
        """A non-ascii key is escaped on the wire and comes back unchanged."""
        data = b'unicode'
        uploader = Uploader()
        await uploader.put(fs, store, 'v1/中文 目录/data.bin', data)
        assert await store.get('v1/中文 目录/data.bin') == data
        assert sorted((await store.list()).objects) == ['v1/中文 目录/data.bin']

    @pytest.mark.trio
    @pytest.mark.parametrize('segment', [
        'a b',        # a space: escaped as %20 in the url
        'a+b',        # a plus: escaped as %2B, not taken for a space
        'a%b',        # a percent: escaped as %25, decoded back to one
        'a#b',        # a fragment marker: escaped, never a fragment
        'a?b',        # a query marker: escaped, never a query
        'a&b',        # a separator of the canonical string itself
        '中文',        # a non-ascii value: utf-8 of the text, percent-encoded
    ])
    async def test_key_needing_an_escape(self, fs, store, fake_cos, segment):
        """A key that needs percent-encoding is written and read back.

        The url carries the escaped path, the signature covers the decoded key:
        COS decodes the path of a request before it rebuilds the canonical
        string. A client that signs the escaped path passes every ascii key and
        fails every one of these.
        """
        data = ('content of ' + segment).encode('utf-8')
        relative = 'v1/%s/data.bin' % segment
        await Uploader().put(fs, store, relative, data)
        assert await store.get(relative) == data
        assert sorted((await store.list()).objects) == [relative]
        assert fake_cos.get(PREFIX + relative) is not None

    @pytest.mark.trio
    async def test_empty_object(self, fs, store, uploader):
        """A zero byte object is a valid object."""
        info = await uploader.put(fs, store, 'v1/empty.bin', b'')
        assert info.size == 0
        assert await store.get('v1/empty.bin') == b''

    @pytest.mark.trio
    async def test_content_type_and_cache_control(self, fs, store, uploader, fake_cos):
        """The two headers of the object reach the server and the HEAD answer."""
        await uploader.put(
            fs, store, 'v1/manifest.json', b'{}',
            content_type='application/json', cache_control='no-cache')
        written = fake_cos.get(PREFIX + 'v1/manifest.json')
        assert written.content_type == 'application/json'
        assert written.cache_control == 'no-cache'
        response = await store.api._request('HEAD', PREFIX + 'v1/manifest.json')
        assert response.headers['Content-Type'] == 'application/json'
        assert response.headers['Cache-Control'] == 'no-cache'

    @pytest.mark.trio
    async def test_key_at_the_workspace_root(self, fs, store, uploader):
        """manifest.json sits at the root of the workspace, not under a folder."""
        data = b'{"schema": 1}'
        info = await uploader.put(fs, store, 'manifest.json', data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await store.get('manifest.json') == data
        assert sorted((await store.list()).objects) == ['manifest.json']
        assert (await store.api.head(PREFIX + 'manifest.json')).size == len(data)

    @pytest.mark.trio
    async def test_a_large_upload_never_reads_the_object_back(
            self, fs, store, uploader, fake_cos):
        """An upload costs one PUT and no GET at all."""
        start = len(fake_cos.requests)
        data = b'no read back ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await uploader.put(fs, store, 'v1/large.pack', data)
        assert [request[0] for request in fake_cos.requests[start:]] == ['PUT']
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        head = await store.api.head(PREFIX + 'v1/large.pack')
        assert head.size == len(data)
        assert head.md5 == info.md5

    @pytest.mark.trio
    async def test_default_content_type(self, fs, store, uploader, fake_cos):
        """An object without a declared type is an octet stream."""
        await uploader.put(fs, store, 'v1/data.pack', b'pack')
        assert fake_cos.get(PREFIX + 'v1/data.pack').content_type == 'application/octet-stream'


class TestContentMd5:
    """Content-MD5 is what proves an upload to the server."""

    @pytest.mark.trio
    async def test_mismatch_is_refused_and_nothing_is_written(self, fs, store, fake_cos):
        """A wrong MD5 answers 400 BadDigest and the object does not exist."""
        data = b'the bytes that are sent'
        path = '/wrong-md5.bin'
        fs.create_file(path, contents=data)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await store.put('v1/wrong.bin', path, len(data), '0' * 32)
            with pytest.raises(ObjectNotFound):
                await store.get('v1/wrong.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin" failed (attempt 1/1): HTTPStatusError: Client error '400 Bad Request' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin'
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin" failed (attempt 1/3): HTTPStatusError: Client error '400 Bad Request' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin'
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/wrong.bin'
"""
        assert caught.value.status == 400
        assert caught.value.code == 'BadDigest'
        assert fake_cos.get(PREFIX + 'v1/wrong.bin') is None

    @pytest.mark.trio
    async def test_md5_must_be_hex(self, fs, store, fake_cos):
        """A MD5 that is not a hex string is refused before any request.

        A store raises StoreError; the digest comes from the local read of the
        file, so a value that is not a hex string means the two sides disagree
        about the file, which is a failed transfer rather than a crash of the
        flow.
        """
        fs.create_file('/data.bin', contents=b'data')
        with pytest.raises(CosError) as caught:
            await store.put('v1/data.bin', '/data.bin', 4, 'not-a-md5')
        assert 'not a hex string' in str(caught.value)
        assert fake_cos.requests == []

    @pytest.mark.trio
    async def test_size_mismatch_is_a_failed_transfer(self, fs, store, fake_cos):
        """A declared size that is not the size of the file is refused up front.

        Left to the http stack the mismatch is a protocol error (a longer body
        than Content-Length is refused by h11, a shorter one stalls the peer),
        which reads as a network failure and is retried eight times. The check
        reads the size of the open file, so it costs no second lookup of the
        path. It is a StoreError like every other refusal of a store, so the
        caller reports the pair instead of tracing an exception out of it.
        """
        data = b'x' * 100
        path = '/short.bin'
        fs.create_file(path, contents=data)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await store.put('v1/short.bin', path, 10, hashlib.md5(data).hexdigest())
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/short.bin" failed (attempt 1/3): CosError: Size of "pack/Author_Repo_master/v1/short.bin" is declared 10 bytes, the file has 100
"""
        assert 'declared 10 bytes' in str(caught.value)
        assert fake_cos.requests == []


class TestOverwrite:
    """A key written twice holds the second content."""

    @pytest.mark.trio
    async def test_content_and_md5_change(self, fs, store, uploader):
        """The second content and the MD5 of the second content win."""
        first = await uploader.put(fs, store, 'v1/data.bin', b'first')
        second = await uploader.put(fs, store, 'v1/data.bin', b'second')
        assert first.md5 != second.md5
        assert await store.get('v1/data.bin') == b'second'
        assert second.md5 == hashlib.md5(b'second').hexdigest()

    @pytest.mark.trio
    async def test_last_modified_advances(self, fs, store):
        """A rewrite moves LastModified forward, the MD5 of the same content does not."""
        uploader = Uploader()
        path = uploader.file(fs, b'same bytes')
        md5 = hashlib.md5(b'same bytes').hexdigest()
        first = await store.put('v1/data.bin', path, 10, md5)
        # the server stamps whole seconds: the rewrite has to land in another one
        await trio.sleep(1.1)
        second = await store.put('v1/data.bin', path, 10, md5)
        assert second.md5 == first.md5
        assert second.last_modified >= first.last_modified + 1


class TestList:
    """The listing of the prefix of the store."""

    @pytest.mark.trio
    async def test_objects_of_the_prefix(self, fs, store, uploader):
        """Every key of the prefix is listed with its size and MD5."""
        await uploader.put(fs, store, 'v1/a.bin', b'aaa')
        await uploader.put(fs, store, 'v1/b.bin', b'bb')
        listing = await store.list()
        assert sorted(listing.objects) == ['v1/a.bin', 'v1/b.bin']
        assert listing.folders == []
        assert listing.objects['v1/a.bin'].size == 3
        assert listing.objects['v1/a.bin'].md5 == hashlib.md5(b'aaa').hexdigest()
        assert abs(listing.server_date - time.time()) < 60

    @pytest.mark.trio
    async def test_list_returns_every_depth_with_relative_keys(self, fs, store, uploader):
        """One listing returns the whole workspace relative to its prefix."""
        keys = [
            'manifest.json',
            'packrepo/latest.pack',
            'packrepo/aaaaaaaa/full.pack',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]
        for relative in keys:
            await uploader.put(fs, store, relative, relative.encode())
        listing = await store.list()
        assert sorted(listing.objects) == sorted(keys)
        for relative in keys:
            info = listing.objects[relative]
            assert info.size == len(relative.encode())
            assert info.md5 == hashlib.md5(relative.encode()).hexdigest()
            assert info.checksum == ''
        assert abs(listing.server_date - time.time()) < 60
        for relative in keys:
            info = listing.objects[relative]
            assert 0 <= listing.server_date - info.last_modified <= 300

    @pytest.mark.trio
    async def test_list_reports_progress_before_each_page(self, fs, store, uploader):
        """Each page request is reported before it starts."""
        store.PAGE_SIZE = 2
        for index in range(5):
            await uploader.put(fs, store, 'v1/f%d.bin' % index, b'x' * (index + 1))
        events = []
        listing = await store.list(on_progress=events.append)
        assert sorted(listing.objects) == ['v1/f%d.bin' % index for index in range(5)]
        assert events == [
            ListProgress(key='', index=1, total=1),
            ListProgress(key='', index=2, total=2),
            ListProgress(key='', index=3, total=3),
        ]

    @pytest.mark.trio
    async def test_progress_precedes_each_page_request(
            self, fs, store, uploader, monkeypatch):
        """When a page request starts, its event has already been delivered."""
        store.PAGE_SIZE = 2
        for index in range(5):
            await uploader.put(fs, store, 'v1/f%d.bin' % index, b'x' * (index + 1))
        events = []
        seen = []
        original = store.api.list_page

        async def recording(prefix='', page_size=None, continuation_token=None):
            seen.append([event.index for event in events])
            return await original(
                prefix, page_size=page_size, continuation_token=continuation_token)

        monkeypatch.setattr(store.api, 'list_page', recording)
        listing = await store.list(on_progress=events.append)
        assert sorted(listing.objects) == ['v1/f%d.bin' % index for index in range(5)]
        assert seen == [[1], [1, 2], [1, 2, 3]]

    @pytest.mark.trio
    async def test_list_reports_the_single_page_before_its_request(self, store):
        """A listing answered by one page reports that page before the request."""
        events = []
        listing = await store.list(on_progress=events.append)
        assert listing.objects == {}
        assert events == [ListProgress(key='', index=1, total=1)]

    @pytest.mark.trio
    async def test_pagination(self, fs, store, uploader, fake_cos):
        """A listing larger than a page is followed with the continuation token."""
        store.PAGE_SIZE = 2
        expected = []
        for index in range(5):
            await uploader.put(fs, store, 'v1/f%d.bin' % index, b'x' * (index + 1))
            expected.append('v1/f%d.bin' % index)
        listing = await store.list()
        assert sorted(listing.objects) == expected
        # five objects, two per page: three requests
        assert len([request for request in fake_cos.requests if request[0] == 'GET']) == 3

    @pytest.mark.trio
    async def test_a_token_that_does_not_advance_is_refused(self, fs, store, uploader, fake_cos):
        """A page that names the token it was asked with ends the walk.

        Without the guard the client sends the same request again for every
        page, adds the same objects again and never reaches the end of a
        listing it cannot finish: the result grows until the process dies, and
        so does the number of requests.
        """
        store.PAGE_SIZE = 2
        await uploader.put(fs, store, 'v1/a.bin', b'a')
        fake_cos.repeat_token = 'the-same-page'
        with pytest.raises(CosError) as caught:
            await store.list()
        assert 'continuation token' in str(caught.value)
        # the first page and the refused second one, not a loop
        assert len([request for request in fake_cos.requests if request[0] == 'GET']) == 2

    @pytest.mark.trio
    async def test_prefix_isolation(self, fs, store, fake_cos):
        """A store never sees the objects of a sibling prefix.

        The prefix 'pack/Author_Repo_master/' and a workspace whose name starts
        with the same text ('pack/Author_Repo_master2/') share their first 25
        characters: without the trailing '/' of the prefix the second would
        leak into the first.
        """
        other = make_store(fake_cos, prefix='pack/Author_Repo_master2/')
        try:
            uploader = Uploader()
            await uploader.put(fs, store, 'v1/mine.bin', b'mine')
            await uploader.put(fs, other, 'v1/theirs.bin', b'theirs')
            assert sorted((await store.list()).objects) == ['v1/mine.bin']
            assert sorted((await other.list()).objects) == ['v1/theirs.bin']
        finally:
            await other.aclose()

    @pytest.mark.trio
    async def test_folder_placeholder_is_skipped(self, fake_cos, store):
        """A key that ends with '/' is a folder placeholder, not an object."""
        fake_cos.store_object(PREFIX + 'v1/', b'', 'application/octet-stream', None)
        fake_cos.store_object(PREFIX + 'v1/data.bin', b'data', 'application/octet-stream', None)
        assert sorted((await store.list()).objects) == ['v1/data.bin']

    @pytest.mark.trio
    async def test_a_prefix_needing_an_escape(self, fs, fake_cos, uploader):
        """A workspace prefix with a space and non-ascii lists its objects."""
        prefixed = make_store(fake_cos, prefix='pack/中文 目录/')
        try:
            data = b'in a folder with a space'
            await uploader.put(fs, prefixed, 'v1/data.bin', data)
            assert await prefixed.get('v1/data.bin') == data
            assert sorted((await prefixed.list()).objects) == ['v1/data.bin']
        finally:
            await prefixed.aclose()

    @pytest.mark.trio
    async def test_empty_prefix(self, store):
        """An empty bucket lists nothing, not an error."""
        assert (await store.list()).objects == {}


class TestVerify:
    """Proving one stored object against a local MD5."""

    @pytest.mark.trio
    async def test_a_reported_md5_is_compared_without_a_request(
            self, fs, store, uploader, fake_cos):
        """An ObjectInfo that carries the md5 decides the key without a request."""
        data = b'verify me'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        before = len(fake_cos.requests)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await store.verify('v1/data.bin', info.md5, info) is True
        assert await store.verify(
            'v1/data.bin', hashlib.md5(b'other').hexdigest(), info) is False
        assert len(fake_cos.requests) == before

    @pytest.mark.trio
    async def test_a_put_answer_without_md5_is_proven_by_one_head(
            self, fs, store, uploader, fake_cos):
        """A PUT whose ETag is not an MD5 carries the CRC64 a HEAD repeats."""
        data = b'checksum me'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert info.checksum
        heads = len([request for request in fake_cos.requests if request[0] == 'HEAD'])
        fallback = ObjectInfo(
            size=info.size, last_modified=info.last_modified, checksum=info.checksum)
        assert await store.verify('v1/data.bin', info.md5, fallback) is True
        assert len([request for request in fake_cos.requests if request[0] == 'HEAD']) == heads + 1
        changed = ObjectInfo(
            size=info.size, last_modified=info.last_modified, checksum='0000')
        assert await store.verify('v1/data.bin', info.md5, changed) is False

    @pytest.mark.trio
    async def test_verify_reports_the_head_request(self, fs, store, uploader, fake_cos):
        """on_progress fires once right before the HEAD and not for an MD5 answer."""
        data = b'checksum me'
        info = await uploader.put(fs, store, 'v1/data.bin', data)
        fallback = ObjectInfo(
            size=info.size, last_modified=info.last_modified, checksum=info.checksum)
        start = len(fake_cos.requests)
        calls = []
        assert await store.verify(
            'v1/data.bin', info.md5, fallback,
            on_progress=lambda: calls.append(len(fake_cos.requests))) is True
        assert calls == [start]
        assert fake_cos.requests[start][0] == 'HEAD'
        calls = []
        assert await store.verify(
            'v1/data.bin', info.md5, info,
            on_progress=lambda: calls.append(True)) is True
        assert calls == []

    @pytest.mark.trio
    async def test_a_listing_without_md5_cannot_prove_an_object(self, fs, store, uploader):
        """A listing carries no checksum: an answer without an md5 is incomplete."""
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
        data = b'no digest at all'
        await uploader.put(fs, store, 'v1/data.bin', data)
        listed = ObjectInfo(size=len(data), last_modified=0.0)
        with pytest.raises(IncompleteStore, match='no MD5 or checksum'):
            await store.verify('v1/data.bin', hashlib.md5(data).hexdigest(), listed)

    @pytest.mark.trio
    async def test_verify_missing(self, store):
        """A missing object raises ObjectNotFound."""
        info = ObjectInfo(size=0, last_modified=0.0, checksum='42')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ObjectNotFound):
                await store.verify('v1/missing.bin', hashlib.md5(b'').hexdigest(), info)
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_a_broken_content_length_is_a_store_error(
            self, fs, store, uploader, fake_cos):
        """A HEAD that answers a length that is not a number is a failed read."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        fake_cos.bad_length_keys = {PREFIX + 'v1/data.bin'}
        info = ObjectInfo(size=4, last_modified=0.0, checksum='42')
        with pytest.raises(CosError) as caught:
            await store.verify('v1/data.bin', hashlib.md5(b'data').hexdigest(), info)
        assert 'unusable Content-Length' in str(caught.value)
        assert 'not-a-number' in str(caught.value)

    @pytest.mark.trio
    async def test_a_head_without_a_checksum_is_incomplete(
            self, fs, store, uploader, monkeypatch):
        """A PUT that reported a checksum cannot be proven when HEAD reports none."""
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
        data = b'vanished checksum'
        info = await uploader.put(fs, store, 'v1/data.bin', data)

        async def head(key, on_progress=None):
            return ObjectInfo(size=len(data), last_modified=0.0)

        monkeypatch.setattr(store.api, 'head', head)
        fallback = ObjectInfo(
            size=info.size, last_modified=info.last_modified, checksum=info.checksum)
        with pytest.raises(IncompleteStore, match='reports no checksum'):
            await store.verify('v1/data.bin', info.md5, fallback)


class TestDelete:
    """Deleting an object, twice or not at all."""

    @pytest.mark.trio
    async def test_delete(self, fs, store, uploader, fake_cos):
        """The object is gone after the delete."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        await store.delete('v1/data.bin')
        assert fake_cos.get(PREFIX + 'v1/data.bin') is None

    @pytest.mark.trio
    async def test_delete_reports_the_request(self, fs, store, uploader, fake_cos):
        """on_progress fires once right before the DELETE request."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')
        start = len(fake_cos.requests)
        calls = []
        await store.delete(
            'v1/data.bin', on_progress=lambda: calls.append(len(fake_cos.requests)))
        assert calls == [start]
        assert fake_cos.requests[start][0] == 'DELETE'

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
    async def test_a_404_from_the_api_is_swallowed(self, fs, store, uploader, monkeypatch):
        """A S3-compatible endpoint that answers 404 to DELETE stays idempotent."""
        await uploader.put(fs, store, 'v1/data.bin', b'data')

        async def delete(key, on_progress=None):
            raise CosError('Object does not exist', status=404, code='NoSuchKey')

        monkeypatch.setattr(store.api, 'delete', delete)
        await store.delete('v1/data.bin')

    @pytest.mark.trio
    async def test_delete_does_not_touch_the_others(self, fs, store, uploader):
        """Only the requested key is removed."""
        await uploader.put(fs, store, 'v1/a.bin', b'a')
        await uploader.put(fs, store, 'v1/b.bin', b'b')
        await store.delete('v1/a.bin')
        assert sorted((await store.list()).objects) == ['v1/b.bin']


class TestConcurrency:
    """The store is shared by the tasks of an upload."""

    @pytest.mark.trio
    async def test_concurrency_configures_the_channel_limiter(self, fake_cos):
        """The store delegates its single concurrency limit to the API."""
        store = make_store(fake_cos, concurrency=3)
        try:
            assert store.concurrency == 3
            assert store.api._limiter.get_default().total_tokens == 3
            assert store.api._limiter.get('default') is store.api._limiter.get_default()
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_concurrent_puts(self, fs, store):
        """Eight tasks write eight keys at once, all of them arrive.

        The uploader runs its transfers in a nursery, not in a thread pool: the
        store, its signer and its client are shared by every task, and one
        connection pool serves them all.
        """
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
        assert sorted((await store.list()).objects) == [
            'v1/c%d.bin' % index for index in range(8)]


class TestErrors:
    """The failures of the server become the errors of the store."""

    @pytest.mark.trio
    async def test_bad_secret_is_a_signature_error(self, fake_cos):
        """A wrong SecretKey answers 403 SignatureDoesNotMatch."""
        store = make_store(fake_cos, secret_key='WRONG-SECRET')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(CosError) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '403 Forbidden' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 403
        assert caught.value.code == 'SignatureDoesNotMatch'
        # the message names the check, never the credential
        assert 'WRONG-SECRET' not in str(caught.value)

    @pytest.mark.trio
    async def test_bad_secret_id_is_a_signature_error(self, fake_cos):
        """A SecretId the service does not know is refused with InvalidAccessKeyId.

        The real service answers this code, not SignatureDoesNotMatch: the fake
        mirrors it so a mapping of the store is exercised the same way offline
        and against the bucket.
        """
        store = make_store(fake_cos, secret_id='AKIDOTHER')
        with logger.mock_capture_writer() as capture:
            try:
                with pytest.raises(CosError) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '403 Forbidden' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 403
        assert caught.value.code == 'InvalidAccessKeyId'

    @pytest.mark.trio
    async def test_get_missing(self, store):
        """A missing key on a read is ObjectNotFound."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ObjectNotFound):
                await store.get('v1/missing.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/missing.bin'
"""

    @pytest.mark.trio
    async def test_a_missing_bucket_is_not_a_missing_key(self, store, fake_cos):
        """A wrong Bucket or Region is BucketNotFound, which no caller may skip.

        Both are a 404; the code of the error document is what tells them apart,
        and a cleanup that read a missing bucket as an unpublised workspace
        would report success on a remote that has to be configured again.
        """
        fake_cos.bucket_missing = True
        with logger.mock_capture_writer() as capture:
            with pytest.raises(BucketNotFound) as caught:
                await store.get('v1/data.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin'
"""
        assert 'does not exist' in str(caught.value)
        assert 'Bucket' in str(caught.value)
        assert not isinstance(caught.value, ObjectNotFound)

    @pytest.mark.trio
    async def test_a_missing_bucket_fails_the_listing(self, store, fake_cos):
        """The listing of a bucket that does not exist is not an empty listing."""
        fake_cos.bucket_missing = True
        with logger.mock_capture_writer() as capture:
            with pytest.raises(BucketNotFound):
                await store.list()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""

    @pytest.mark.trio
    async def test_a_missing_bucket_fails_the_delete(self, store, fake_cos):
        """A delete never swallows a missing bucket: only a missing key is idempotent."""
        fake_cos.bucket_missing = True
        with logger.mock_capture_writer() as capture:
            with pytest.raises(BucketNotFound):
                await store.delete('v1/data.bin')
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin'
"""

    @pytest.mark.trio
    async def test_server_error(self, store, fake_cos):
        """A 500 is a CosError with the status of the answer."""
        fake_cos.fail_next_requests = 1
        with logger.mock_capture_writer() as capture:
            with pytest.raises(CosError) as caught:
                await store.list()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Server error '500 Internal Server Error' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 500
        assert caught.value.code == 'InternalError'

    @pytest.mark.trio
    async def test_put_beyond_the_limit(self, fs, store):
        """An object larger than a single PUT is refused before the request."""
        store.MAX_PUT_SIZE = 10
        fs.create_file('/big.bin', contents=b'x' * 100)
        with pytest.raises(CosError):
            await store.put('v1/big.bin', '/big.bin', 100, '0' * 32)


class TestRetry:
    """A failed transfer is retried, with a fresh body every time."""

    @pytest.mark.trio
    async def test_put_retries_after_a_dropped_connection(self, fs, store, uploader, fake_cos):
        """The server drops the first PUT, the second one writes the full body."""
        fake_cos.fail_next_puts = 1
        data = b'retried body' * 1000
        with logger.mock_capture_writer() as capture:
            info = await uploader.put(fs, store, 'v1/data.bin', data)
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/1): ReadTimeout: the fake service dropped the connection
WARNING | Request to "http://fake-cos.local:9000/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ReadTimeout: the fake service dropped the connection
"""
        assert info.size == len(data)
        assert await store.get('v1/data.bin') == data
        assert len([request for request in fake_cos.requests if request[0] == 'PUT']) == 2

    @pytest.mark.trio
    async def test_the_client_retry_would_send_an_empty_body(self, fs, autojump_clock):
        """The retry of AsyncHttpClient reuses the body, and the second attempt is empty.

        This is the hazard the store passes attempts=1 for: the client keeps the
        request it was given, so its retry iterates a body that is already
        drained. The test states the hazard instead of trusting the comment on
        it; the test above states that the store does not have it.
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
                        'PUT', 'http://h.example/k', content=f.read_chunks(),
                        headers={'Content-Length': str(len(data))}, attempts=2)
            finally:
                await client.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://h.example/k" failed (attempt 1/2): ReadTimeout: read timed out
"""
        assert bodies == [len(data), 0]

    @pytest.mark.trio
    async def test_the_retry_sends_the_whole_file(self, fs, autojump_clock):
        """The body of every attempt is the whole file.

        A body is consumed once: a retry that reuses the same file object or the
        same async iterable sends zero bytes while it still declares the
        original Content-Length. The handler records the size of every body it
        receives, and the sizes must be equal.
        """
        data = b'x' * 5000
        fs.create_file('/retry.bin', contents=data)
        bodies = []

        def handler(request):
            bodies.append(len(request.read()))
            if len(bodies) == 1:
                raise httpx2.ReadTimeout('read timed out')
            return httpx2.Response(
                200, headers={'ETag': '"%s"' % hashlib.md5(data).hexdigest()})

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        store = CosStore(
            bucket=BUCKET, region=REGION, secret_id='AKIDEXAMPLE', secret_key='SECRETEXAMPLE',
            prefix=PREFIX, client=client)
        with logger.mock_capture_writer() as capture:
            try:
                info = await store.put(
                    'v1/data.bin', '/retry.bin', len(data), hashlib.md5(data).hexdigest())
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "https://alasio-test-1250000000.cos.ap-shanghai.myqcloud.com/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/1): ReadTimeout: read timed out
WARNING | Request to "https://alasio-test-1250000000.cos.ap-shanghai.myqcloud.com/pack/Author_Repo_master/v1/data.bin" failed (attempt 1/3): ReadTimeout: read timed out
"""
        assert bodies == [len(data), len(data)]
        assert info.size == len(data)

    @pytest.mark.trio
    async def test_a_status_error_is_not_retried(self, fake_cos):
        """A refused response is the answer of the server, not a blip to retry.

        No autojump clock here: the server is a real socket, and an autojumped
        clock expires the read timeout of the request before the thread of the
        server answers it.
        """
        store = make_store(fake_cos)
        with logger.mock_capture_writer() as capture:
            try:
                fake_cos.fail_next_requests = 2
                with pytest.raises(CosError) as caught:
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/3): HTTPStatusError: Server error '500 Internal Server Error' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/'
"""
        assert caught.value.status == 500
        assert len(fake_cos.requests) == 1

    @pytest.mark.trio
    async def test_backoff_schedule(self, autojump_clock, fake_cos):
        """The wait before every retry is RETRY_BACKOFF of AsyncHttpClient."""
        client = AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(_refuse)))
        store = make_store(fake_cos, client=client)
        with logger.mock_capture_writer() as capture:
            try:
                store.api._client.REQUEST_ATTEMPTS = 6
                start = trio.current_time()
                with pytest.raises(CosError) as caught:
                    await store.list()
                elapsed = trio.current_time() - start
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 2/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 3/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 4/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 5/6): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 6/6): ConnectError: refused
"""
        # 5 retries of RETRY_BACKOFF (0.5 s) for six attempts
        assert elapsed == pytest.approx(5 * store.api._client.RETRY_BACKOFF, abs=0.01)
        assert 'failed after 6 attempts' in str(caught.value)

    @pytest.mark.trio
    async def test_attempts_are_bounded(self, autojump_clock, fake_cos):
        """No more than REQUEST_ATTEMPTS requests of one call are sent."""
        sent = []

        def handler(request):
            sent.append(request.method)
            raise httpx2.ConnectError('refused', request=request)

        client = AsyncHttpClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
        store = make_store(fake_cos, client=client)
        with logger.mock_capture_writer() as capture:
            try:
                store.api._client.REQUEST_ATTEMPTS = 4
                with pytest.raises(CosError):
                    await store.list()
            finally:
                await store.aclose()
        assert capture.concat() == """\
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 1/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 2/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 3/4): ConnectError: refused
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/Author_Repo_master/" failed (attempt 4/4): ConnectError: refused
"""
        assert len(sent) == 4


def _refuse(request):
    """A transport handler that refuses every request."""
    raise httpx2.ConnectError('refused', request=request)
