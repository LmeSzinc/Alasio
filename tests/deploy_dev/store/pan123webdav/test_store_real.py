"""
The 123pan WebDAV store against the real 123pan WebDAV service.

The tests of this module pin Pan123WebDavStore: binding the WebDAV API to a
workspace collection, walking the collections for list(), composing upload and
digest into the verified put() cycle, reading an object through the signed
redirect, idempotent delete, empty-collection removal and the translation of
API errors to the errors of ObjectStore. The raw protocol answers of the
service are pinned by test_api_real.py.

The tests of this module are skipped unless the credential is configured:
ALAS2026_123PAN_USERNAME and ALAS2026_123PAN_PASSWORD must both be in the
environment. The base URL falls back to the production WebDAV endpoint of
123pan and is overridable:

    ALAS2026_123PAN_BASE_URL  https://webdav.123pan.cn/webdav

The public direct-link root of the CDN tests is optional. It is a test setting
only: the runtime configuration of a remote sets the direct link through the
DirectBaseUrl field of the configuration file, not through an environment
variable. When it is unset, only the CDN tests are skipped and the rest of the
module runs normally:

    ALAS2026_123PAN_DIRECT_BASE_URL  https://vip.123pan.cn/{uid}/pack

The module is marked `network` as well, so it runs on CI only, see
tests/conftest.py. A local run with a credential is:

    CI=1 pytest tests/deploy_dev/store/pan123webdav/test_store_real.py

Fixed here:

- the store binds a workspace prefix and returns relative keys; a workspace
  that does not exist yet is an empty listing, not a configuration error;
- list() walks every collection with PROPFIND Depth 1 and reports size and
  mtime only: 123pan PROPFIND carries no content digest;
- put() creates the missing parent collections, uploads the file once and
  proves the stored bytes with the server MD5 read from the 302 Location; the
  returned ObjectInfo carries that MD5 and the listing carries none;
- verify() proves a listed object with one digest GET and a key with a
  reported md5 without a request; a missing key is ObjectNotFound;
- verify_cdn() reads a stored object through the public direct link,
  compares the read-back MD5 and falls back as CdnVerifyUnavailable on the
  403 code 1023 of a missing or unavailable key, on an empty 416 object and
  on a length that differs from the listing;
- get() follows the redirect and returns the bytes; delete() is idempotent;
- remove_dirs() removes only collections confirmed empty, because DELETE of a
  collection on 123pan is recursive;
- wrong credentials keep their 401, a missing BaseUrl is BucketNotFound and a
  workspace that was never published is an empty listing.

What is deliberately not tested here: the retry schedule and the body of a
retried PUT (a real service cannot be made to fail on demand, the offline
suite pins both), the visibility delay of a deleted collection (polled where a
test depends on it), and the LOCK paths, which the store does not use yet.

Every test writes under tests/ of the account, in a collection of its own: its
name plus eight random hex characters, e.g.

    tests/test_put_get_roundtrip-3f9a1c02

The collection of the test is deleted recursively when the test ends. The
tests/ collection itself is never removed: it is a shared folder of the
account, other runs and other machines write there too.
"""

import hashlib
import os
import re
import secrets
import time

# httpx2 resolves the version of its transport with importlib.metadata at
# import time, and a fake filesystem of another test cannot answer that call:
# the transport is imported at collection, before any test patches the disk
import httpcore2  # noqa: F401
import pytest
import trio

from alasio.deploy_dev.store import BucketNotFound, Capabilities, ObjectInfo, ObjectNotFound
from alasio.deploy_dev.store.pan123webdav import Pan123WebDavError, Pan123WebDavStore
from alasio.deploy_dev.store.pan123webdav.store import CdnVerifyUnavailable
from alasio.testing.filesystem import fs  # noqa: F401

ENV_PREFIX = 'ALAS2026_123PAN'

# the shared collection of the account the tests work in. Its own prefix is
# never deleted, only the collection of one test is
TESTS_ROOT = 'tests'

USERNAME = os.environ.get(f'{ENV_PREFIX}_USERNAME', '')
PASSWORD = os.environ.get(f'{ENV_PREFIX}_PASSWORD', '')
BASE_URL = os.environ.get(f'{ENV_PREFIX}_BASE_URL', 'https://webdav.123pan.cn/webdav')
DIRECT_BASE_URL = os.environ.get(f'{ENV_PREFIX}_DIRECT_BASE_URL', '')

CONFIGURED = bool(USERNAME and PASSWORD)

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not CONFIGURED,
        reason=f'{ENV_PREFIX}_USERNAME / {ENV_PREFIX}_PASSWORD are not set',
    ),
    # every test works under a collection of its own (tests/{name}-{8 hex})
    # and removes it again, so two of these files would not meet in the
    # account; the plugin keeps the items of one file in one worker anyway
    pytest.mark.parallel,
]


def make_store(prefix, **kwargs):
    """
    Build a store bound to the configured account.

    Args:
        prefix (str): Workspace prefix of the store, relative to the base URL
        **kwargs: Overrides of the constructor arguments (base_url, username,
            password, client, timeout, concurrency)

    Returns:
        Pan123WebDavStore: The store
    """
    arguments = dict(base_url=BASE_URL, username=USERNAME, password=PASSWORD, prefix=prefix)
    arguments.update(kwargs)
    return Pan123WebDavStore(**arguments)


def folder_of(request):
    """
    The workspace collection of one test: its name and random characters.

    Args:
        request (pytest.FixtureRequest): The request of the test

    Returns:
        str: E.g. 'tests/test_put_get_roundtrip-3f9a1c02'
    """
    name = re.sub(r'[^A-Za-z0-9]+', '-', request.node.name).strip('-')
    return f'{TESTS_ROOT}/{name[:60]}-{secrets.token_hex(4)}'


class Probe:
    """
    The store and the unique collection of one test.

    Attributes:
        store (Pan123WebDavStore): The store bound to the collection of the test
        folder (str): Key of the collection of the test relative to the base URL
    """

    def __init__(self, store, folder):
        """
        Args:
            store (Pan123WebDavStore): The store bound to the collection
            folder (str): Key of the collection relative to the base URL
        """
        self.store = store
        self.folder = folder

    def key(self, relative):
        """
        Args:
            relative (str): Key relative to the collection of the test

        Returns:
            str: Full key relative to the base URL, e.g.
                'tests/test_x-1a2b/v1/data.bin'
        """
        return f'{self.folder}/{relative}'


@pytest.fixture
async def probe(request):
    """
    A store bound to a collection of its own under tests/ of the account.

    The workspace collection itself is not created here: a test that reads a
    never published workspace must see it missing, while a put() creates the
    collection chain itself. The collection is deleted recursively when the
    test ends.

    Yields:
        Probe: The store and its collection
    """
    store = make_store(folder_of(request))
    folder = store.prefix.rstrip('/')
    try:
        # the shared tests collection may not exist on a fresh account
        await store.api.mkcol(TESTS_ROOT)
        yield Probe(store, folder)
    finally:
        try:
            try:
                await store.api.delete(folder, collection=True)
            except Pan123WebDavError as e:
                if e.status != 404:
                    raise
        finally:
            await store.aclose()


@pytest.fixture
def make_file(fs):
    """
    Write a local file of the test into the in-memory filesystem.

    The local file of a PUT lives in the in-memory filesystem of the project:
    the store reads it through AtomicFile in a worker thread and the server
    receives the bytes over the socket, as the real one does.

    Returns:
        Callable[[str, bytes], str]: Write a content and return its path
    """
    count = 0

    def write(name, data):
        """
        Args:
            name (str): File name
            data (bytes): Content of the file

        Returns:
            str: Path of the file
        """
        nonlocal count
        count += 1
        path = '/upload-%d-%s' % (count, name)
        fs.create_file(path, contents=data)
        return path

    return write


async def put(probe, make_file, relative, data, md5=None, **kwargs):
    """
    Upload a content through the store and return what the server reports.

    Args:
        probe (Probe): The test probe
        make_file (Callable): The file writer of the test
        relative (str): Key relative to the collection of the test
        data (bytes): Content of the object
        md5 (str): MD5 to send, the MD5 of data when None
        **kwargs: Extra arguments of Pan123WebDavStore.put()

    Returns:
        ObjectInfo: What the server reports about the written object
    """
    path = make_file('upload.bin', data)
    digest = hashlib.md5(data).hexdigest() if md5 is None else md5
    return await probe.store.put(relative, path, len(data), digest, **kwargs)


async def wait_until_propfind_404(api, key, collection=False, timeout=15.0):
    """
    Wait until a deleted key or collection is no longer visible to PROPFIND.

    123pan keeps a deleted key visible to PROPFIND and GET for about a second
    (measured) and a deleted collection in the listing of its parent for one to
    two seconds. A test that checks the absence of a key or removes its parent
    must wait for the service to settle first.

    Args:
        api (Pan123WebDavApi): The API client of the account
        key (str): Key relative to the base URL
        collection (bool): Send the trailing slash of a collection path.
            Defaults to False
        timeout (float): Seconds to keep polling. Defaults to 15.0

    Raises:
        AssertionError: If the key is still visible at the deadline
    """
    deadline = time.time() + timeout
    while True:
        try:
            await api.propfind(key, 0, collection=collection)
        except Pan123WebDavError as e:
            if e.status == 404:
                return
            raise
        if time.time() >= deadline:
            raise AssertionError(f'"{key}" is still visible after {timeout}s')
        await trio.sleep(0.5)


async def wait_until_get_404(store, relative, timeout=15.0):
    """
    Wait until a deleted object is no longer readable through the store.

    Args:
        store (Pan123WebDavStore): The store of the workspace
        relative (str): Key relative to the workspace
        timeout (float): Seconds to keep polling. Defaults to 15.0

    Raises:
        AssertionError: If the object is still readable at the deadline
    """
    deadline = time.time() + timeout
    while True:
        try:
            await store.get(relative)
        except ObjectNotFound:
            return
        if time.time() >= deadline:
            raise AssertionError(f'"{relative}" is still readable after {timeout}s')
        await trio.sleep(0.5)


class TestStoreBasicsReal:
    """The capabilities and constants of the store."""

    @pytest.mark.trio
    async def test_capabilities(self):
        """The store has collections and reports no content digest in its listing."""
        assert Pan123WebDavStore.CAPABILITIES == Capabilities(dirs=True)
        assert Pan123WebDavStore.VERIFY_ATTEMPTS == 3


class TestListReal:
    """The listing of the workspace prefix."""

    @pytest.mark.trio
    async def test_a_workspace_never_published_lists_nothing(self, probe):
        """First publication: the workspace collection does not exist yet."""
        listing = await probe.store.list()
        assert listing.objects == {}
        assert abs(listing.server_date - time.time()) < 300

    @pytest.mark.trio
    async def test_an_empty_workspace_lists_nothing(self, probe):
        """A workspace collection that exists but holds nothing is an empty listing."""
        await probe.store.api.mkcol(probe.folder)
        listing = await probe.store.list()
        assert listing.objects == {}
        assert abs(listing.server_date - time.time()) < 300

    @pytest.mark.trio
    async def test_objects_of_all_depths_are_listed_without_digests(
            self, probe, make_file):
        """Every file of every collection is listed with size and mtime only.

        PROPFIND has no content digest: the store returns the size and the
        server modification time of each file, with md5 and checksum empty, and
        the clock of the cleaner comes from the Date header of the answer.
        """
        before = time.time()
        contents = {
            'manifest.json': b'{}',
            'v1/a.bin': b'aaa',
            'v1/deep/b.bin': b'bb',
        }
        for relative, data in contents.items():
            await put(probe, make_file, relative, data)
        listing = await probe.store.list()
        assert sorted(listing.objects) == sorted(contents)
        for relative, data in contents.items():
            info = listing.objects[relative]
            assert info.size == len(data)
            assert info.md5 == ''
            assert info.checksum == ''
            assert before - 60 <= info.last_modified <= time.time() + 60
        # the clock of the listing comes from the server Date header
        assert abs(listing.server_date - time.time()) < 300
        assert 0 <= listing.server_date - listing.objects['v1/a.bin'].last_modified <= 300

    @pytest.mark.trio
    async def test_prefix_isolation(self, probe, make_file):
        """The store never sees the files of a sibling workspace."""
        sibling_store = make_store(probe.folder + '-sibling')
        sibling = Probe(sibling_store, sibling_store.prefix.rstrip('/'))
        try:
            await put(probe, make_file, 'v1/mine.bin', b'mine')
            await put(sibling, make_file, 'v1/theirs.bin', b'theirs')
            assert sorted((await probe.store.list()).objects) == ['v1/mine.bin']
            assert sorted((await sibling.store.list()).objects) == ['v1/theirs.bin']
        finally:
            try:
                try:
                    await sibling_store.api.delete(
                        sibling_store.prefix.rstrip('/'), collection=True)
                except Pan123WebDavError as e:
                    if e.status != 404:
                        raise
            finally:
                await sibling_store.aclose()

    @pytest.mark.trio
    async def test_a_workspace_prefix_needing_an_escape(self, request, make_file):
        """A workspace whose collection name has a space and non-ascii characters works."""
        store = make_store(folder_of(request) + '中文 目录')
        folder = store.prefix.rstrip('/')
        try:
            data = b'in a workspace with a space'
            path = make_file('upload.bin', data)
            info = await store.put(
                'v1/data.bin', path, len(data), hashlib.md5(data).hexdigest())
            assert info.md5 == hashlib.md5(data).hexdigest()
            assert await store.get('v1/data.bin') == data
            assert sorted((await store.list()).objects) == ['v1/data.bin']
        finally:
            try:
                try:
                    await store.api.delete(folder, collection=True)
                except Pan123WebDavError as e:
                    if e.status != 404:
                        raise
            finally:
                await store.aclose()


class TestPutGetReal:
    """The bytes, metadata and keys of a written object."""

    @pytest.mark.trio
    async def test_put_get_roundtrip_reports_the_server_digest(self, probe, make_file):
        """The stored bytes, the server MD5 and the listing metadata come back."""
        data = b'\x00\x01hello world' * 100
        info = await put(probe, make_file, 'v1/data.bin', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum == ''
        assert abs(info.last_modified - time.time()) < 60
        assert await probe.store.get('v1/data.bin') == data
        listed = (await probe.store.list()).objects['v1/data.bin']
        assert listed.size == len(data)
        assert listed.md5 == ''
        assert listed.checksum == ''
        assert listed.last_modified == info.last_modified
        assert await probe.store.verify('v1/data.bin', info.md5, listed) is True

    @pytest.mark.trio
    async def test_nested_unicode_space_and_plus_key(self, probe, make_file):
        """A nested key with space, '+' and non-ascii is created, read and listed."""
        data = b'unicode key'
        relative = 'v1/中文 目录/a+b.txt'
        info = await put(probe, make_file, relative, data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await probe.store.get(relative) == data
        assert sorted((await probe.store.list()).objects) == [relative]
        # the store created the collection chain below the workspace
        collection = await probe.store.api.propfind(
            probe.key('v1/中文 目录'), 0, collection=True)
        assert collection.entries

    @pytest.mark.trio
    async def test_empty_object(self, probe, make_file):
        """A zero byte object is a valid object."""
        info = await put(probe, make_file, 'v1/empty.bin', b'')
        assert info.size == 0
        assert info.md5 == hashlib.md5(b'').hexdigest()
        assert await probe.store.get('v1/empty.bin') == b''
        listed = (await probe.store.list()).objects['v1/empty.bin']
        assert listed.size == 0
        assert await probe.store.verify(
            'v1/empty.bin', hashlib.md5(b'').hexdigest(), listed) is True

    @pytest.mark.trio
    async def test_large_object_upload_reports_the_whole_object(self, probe, make_file):
        """An object larger than a megabyte is uploaded and proven by its digest."""
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await put(probe, make_file, 'v1/large.pack', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        listed = (await probe.store.list()).objects['v1/large.pack']
        assert listed.size == len(data)
        assert await probe.store.verify('v1/large.pack', info.md5, listed) is True

    @pytest.mark.trio
    async def test_overwrite_updates_the_bytes_and_digest(self, probe, make_file):
        """A second put over the same key replaces the bytes and the digest."""
        first = await put(probe, make_file, 'v1/data.bin', b'first')
        second = await put(probe, make_file, 'v1/data.bin', b'second')
        assert first.md5 != second.md5
        assert second.md5 == hashlib.md5(b'second').hexdigest()
        assert await probe.store.get('v1/data.bin') == b'second'
        listed = (await probe.store.list()).objects['v1/data.bin']
        assert await probe.store.verify('v1/data.bin', second.md5, listed) is True
        assert await probe.store.verify('v1/data.bin', first.md5, listed) is False

    @pytest.mark.trio
    @pytest.mark.parametrize('relative', [
        'v1/a%b.txt',
        'v1/a#b.txt',
        '',
        '/abs',
        'a//b',
        'a/./b',
        'a/../b',
    ])
    async def test_an_unusable_key_is_refused_before_any_request(
            self, probe, make_file, relative):
        """A reserved or malformed relative key is refused by validate_relative()."""
        data = b'data'
        path = make_file('upload.bin', data)
        with pytest.raises(ValueError):
            await probe.store.put(
                relative, path, len(data), hashlib.md5(data).hexdigest())


class TestVerifyReal:
    """Proving the stored bytes of one key against a local MD5."""

    @pytest.mark.trio
    async def test_verify_uses_the_digest_of_the_stored_bytes(self, probe, make_file):
        """verify() compares the server MD5 with the local one, true or false."""
        data = b'verify me'
        await put(probe, make_file, 'v1/data.bin', data)
        listed = (await probe.store.list()).objects['v1/data.bin']
        assert await probe.store.verify(
            'v1/data.bin', hashlib.md5(data).hexdigest(), listed) is True
        assert await probe.store.verify(
            'v1/data.bin', hashlib.md5(b'other').hexdigest(), listed) is False

    @pytest.mark.trio
    async def test_verify_decides_a_reported_md5_without_a_request(self, probe):
        """An answer that already carries the md5 is compared without a request."""
        data = b'known bytes'
        md5 = hashlib.md5(data).hexdigest()
        info = ObjectInfo(size=len(data), last_modified=0.0, md5=md5)
        assert await probe.store.verify('v1/data.bin', md5, info) is True
        assert await probe.store.verify(
            'v1/data.bin', hashlib.md5(b'other').hexdigest(), info) is False

    @pytest.mark.trio
    async def test_verify_missing_key_is_object_not_found(self, probe):
        """A missing object raises ObjectNotFound."""
        with pytest.raises(ObjectNotFound):
            await probe.store.verify(
                'v1/missing.bin', hashlib.md5(b'').hexdigest(),
                ObjectInfo(size=0, last_modified=0.0))


@pytest.mark.skipif(
    not DIRECT_BASE_URL,
    reason=f'{ENV_PREFIX}_DIRECT_BASE_URL is not set',
)
class TestVerifyCdnReal:
    """Proving one object through the public direct link of the account."""

    @pytest.mark.trio
    async def test_verify_cdn_reads_the_uploaded_digest(self, probe, make_file):
        """The direct link proves the uploaded bytes and reports their MD5."""
        data = b'direct verify bytes' * 8
        relative = 'v1/data.bin'
        await put(probe, make_file, relative, data)
        store = make_store(probe.folder, direct_base_url=DIRECT_BASE_URL)
        md5 = hashlib.md5(data).hexdigest()
        info = ObjectInfo(size=len(data), last_modified=0.0)
        try:
            await wait_until_cdn_verify(store, relative, md5, info)
            assert await store.verify_cdn(relative, info) == md5
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_verify_cdn_empty_object_falls_back(self, probe, make_file):
        """The stable CDN answers 416 for an empty object, so verify_cdn falls back."""
        relative = 'v1/empty.bin'
        await put(probe, make_file, relative, b'')
        store = make_store(probe.folder, direct_base_url=DIRECT_BASE_URL)
        try:
            message = await wait_until_cdn_unavailable(
                store, relative, ObjectInfo(size=0, last_modified=0.0), '416')
        finally:
            await store.aclose()
        assert '416' in message

    @pytest.mark.trio
    async def test_verify_cdn_missing_key_is_unavailable(self, request):
        """403 code 1023 is CdnVerifyUnavailable, never ObjectNotFound."""
        store = make_store(
            folder_of(request), direct_base_url=DIRECT_BASE_URL)
        relative = 'v1/never-' + secrets.token_hex(4) + '.bin'
        info = ObjectInfo(size=8, last_modified=0.0)
        try:
            with pytest.raises(CdnVerifyUnavailable) as caught:
                await store.verify_cdn(relative, info)
        finally:
            await store.aclose()
        assert not isinstance(caught.value, ObjectNotFound)
        assert '403' in str(caught.value)
        assert '1023' in str(caught.value)

    @pytest.mark.trio
    async def test_verify_cdn_size_mismatch_falls_back(self, probe, make_file):
        """A listing size different from the served body falls back to WebDAV."""
        data = b'size mismatch'
        relative = 'v1/data.bin'
        await put(probe, make_file, relative, data)
        store = make_store(probe.folder, direct_base_url=DIRECT_BASE_URL)
        md5 = hashlib.md5(data).hexdigest()
        try:
            await wait_until_cdn_verify(
                store, relative, md5, ObjectInfo(size=len(data), last_modified=0.0))
            message = await wait_until_cdn_unavailable(
                store, relative,
                ObjectInfo(size=len(data) + 1, last_modified=0.0), 'expected')
        finally:
            await store.aclose()
        assert 'expected' in message


class TestDeleteReal:
    """Deleting an object, twice or not at all."""

    @pytest.mark.trio
    async def test_delete_is_idempotent_and_missing_key_is_success(
            self, probe, make_file):
        """A missing key is a success; the deleted key becomes unreadable."""
        await put(probe, make_file, 'v1/data.bin', b'data')
        await probe.store.delete('v1/data.bin')
        await probe.store.delete('v1/data.bin')
        await probe.store.delete('v1/never.bin')
        await wait_until_get_404(probe.store, 'v1/data.bin')
        with pytest.raises(ObjectNotFound):
            await probe.store.get('v1/data.bin')
        assert 'v1/data.bin' not in (await probe.store.list()).objects


async def wait_until_cdn_verify(store, relative, md5, info, timeout=30.0):
    """
    Wait until verify_cdn() proves a newly uploaded object.

    Args:
        store (Pan123WebDavStore): The store with the direct link configured
        relative (str): Key relative to the workspace
        md5 (str): MD5 of the uploaded bytes
        info (ObjectInfo): Listing metadata with the uploaded size
        timeout (float): Seconds to keep polling. Defaults to 30.0

    Raises:
        AssertionError: If the direct link never proves the object
    """
    deadline = time.time() + timeout
    last = ''
    while True:
        try:
            if await store.verify_cdn(relative, info) == md5:
                return
            last = 'the direct link reported another digest'
        except CdnVerifyUnavailable as e:
            last = str(e)
        if time.time() >= deadline:
            raise AssertionError(
                f'"{relative}" is not proven through the direct link: {last}')
        await trio.sleep(0.5)


async def wait_until_cdn_unavailable(store, relative, info, needle, timeout=30.0):
    """
    Wait until verify_cdn() falls back with a message naming needle.

    Args:
        store (Pan123WebDavStore): The store with the direct link configured
        relative (str): Key relative to the workspace
        info (ObjectInfo): Listing metadata of the request
        needle (str): Text the fallback reason must contain
        timeout (float): Seconds to keep polling. Defaults to 30.0

    Returns:
        str: The message of the matching CdnVerifyUnavailable

    Raises:
        AssertionError: If the expected fallback never happens
    """
    deadline = time.time() + timeout
    last = ''
    while True:
        try:
            done = await store.verify_cdn(relative, info)
        except CdnVerifyUnavailable as e:
            last = str(e)
            if needle in last:
                return last
        else:
            last = f'verify_cdn returned {done}'
        if time.time() >= deadline:
            raise AssertionError(
                f'"{relative}" did not fall back with "{needle}": {last}')
        await trio.sleep(0.5)


class TestRemoveDirsReal:
    """Removing empty collections without recursing into a non-empty one."""

    @pytest.mark.trio
    async def test_remove_dirs_removes_only_empty_collections(self, probe, make_file):
        """A collection with a file is kept; after the file leaves both go.

        DELETE of a collection is recursive on 123pan, so the store must prove
        a collection empty before deleting it. The nested collection also pins
        that a deleted child still visible in the parent listing does not keep
        the parent alive.
        """
        await put(probe, make_file, 'v1/deep/data.bin', b'deep')
        await put(probe, make_file, 'v2/keep.bin', b'keep')
        await probe.store.remove_dirs(['v1/deep', 'v1'])
        assert await probe.store.get('v1/deep/data.bin') == b'deep'
        assert (await probe.store.api.propfind(
            probe.key('v1/deep'), 0, collection=True)).entries
        await probe.store.delete('v1/deep/data.bin')
        await wait_until_propfind_404(
            probe.store.api, probe.key('v1/deep/data.bin'))
        await probe.store.remove_dirs(['v1/deep', 'v1'])
        await wait_until_propfind_404(
            probe.store.api, probe.key('v1/deep'), collection=True)
        await wait_until_propfind_404(
            probe.store.api, probe.key('v1'), collection=True)
        # the sibling collection with a live file is untouched
        assert await probe.store.get('v2/keep.bin') == b'keep'

    @pytest.mark.trio
    async def test_remove_dirs_of_a_missing_collection_is_ignored(self, probe):
        """Removing a collection that is already gone is a success."""
        await probe.store.remove_dirs(['v1/never'])


class TestErrorsReal:
    """The failures of the API become the errors of the store layer."""

    @pytest.mark.trio
    async def test_a_wrong_password_is_refused_without_the_secret(self, request):
        """A wrong password answers 401 and the message never names it."""
        store = make_store(folder_of(request), password='the-wrong-password')
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await store.list()
        finally:
            await store.aclose()
        assert caught.value.status == 401
        assert 'the-wrong-password' not in str(caught.value)

    @pytest.mark.trio
    async def test_a_missing_base_url_is_bucket_not_found(self, request):
        """A BaseUrl the server cannot find is BucketNotFound, not an empty workspace."""
        missing = f'{BASE_URL.rstrip("/")}-missing-{secrets.token_hex(4)}'
        store = make_store(folder_of(request), base_url=missing)
        try:
            with pytest.raises(BucketNotFound) as caught:
                await store.list()
        finally:
            await store.aclose()
        assert not isinstance(caught.value, ObjectNotFound)
        assert 'BaseUrl' in str(caught.value)

    @pytest.mark.trio
    async def test_concurrent_puts(self, probe, make_file):
        """Four tasks write four keys at once through one store, all arrive."""
        contents = {index: b'concurrent %d' % index for index in range(4)}
        paths = {
            index: make_file('concurrent-%d.bin' % index, data)
            for index, data in contents.items()
        }

        async def upload(index):
            data = contents[index]
            await probe.store.put(
                'v1/c%d.bin' % index, paths[index], len(data),
                hashlib.md5(data).hexdigest())

        async with trio.open_nursery() as nursery:
            for index in contents:
                nursery.start_soon(upload, index)
        listing = await probe.store.list()
        assert sorted(listing.objects) == sorted(
            'v1/c%d.bin' % index for index in contents)
        for index, data in contents.items():
            assert listing.objects['v1/c%d.bin' % index].size == len(data)
