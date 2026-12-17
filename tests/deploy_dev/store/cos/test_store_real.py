"""
The COS store against the real COS bucket.

The tests of this module pin CosStore: binding the COS API to a workspace
prefix, the relative keys of a listing, the content proof of verify(), the
idempotent delete and the translation of a missing key or bucket to the errors
of ObjectStore. The raw protocol answers of the service are pinned by
test_api_real.py.

The tests of this module are skipped unless the credential of the bucket is
configured: ALAS2026_COS_SECRET_ID, ALAS2026_COS_SECRET_KEY and
ALAS2026_COS_BUCKET must all be in the environment. The region falls back to
the region of the project's bucket and is overridable:

    ALAS2026_COS_BUCKET    required, name of the bucket with the APPID suffix
    ALAS2026_COS_REGION    ap-shanghai
    ALAS2026_COS_ENDPOINT  derived from the bucket and the region

The module is marked `network` as well, so it runs on CI only, see
tests/conftest.py. A local run with a credential is:

    CI=1 pytest tests/deploy_dev/store/cos/test_store_real.py

Fixed here:

- list() returns the keys of the workspace relative to its prefix, at every
  depth, with the MD5 of each ETag and the clock of the server; a workspace
  that was never published is an empty listing;
- verify() decides an object with an MD5 in its ObjectInfo without a request,
  and proves an object whose answer carries only the CRC64 of a HEAD with one
  HEAD; an object with no usable proof raises IncompleteStore;
- put() writes the whole local file once, reports the stored MD5 and keeps the
  object readable; a large object costs one PUT and no GET;
- delete() is idempotent and never touches another key;
- a missing key is ObjectNotFound, a missing bucket is BucketNotFound and a
  wrong credential is CosError naming no secret;
- remove_dirs() is a no-op: COS keys are flat and have no collections.

What is deliberately not tested here: the retry schedule and the body of a
retried PUT (a real service cannot be made to fail on demand, the offline suite
pins both), the multipart limit, and the appearance of a just-written object in
a listing (the listing is eventually consistent, so that assertion would be
flaky by design; the cleaner never relies on it).

Every test writes under tests/ of the bucket, in a prefix of its own: its name
plus eight random hex characters, e.g.

    tests/test_put_get_roundtrip-3f9a1c02/

The objects of the prefix are deleted when the test ends. The tests/ prefix
itself is never removed: it is a shared folder of the bucket, other runs and
other machines write there too.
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
from alasio.deploy_dev.store.cos import CosError, CosStore
from alasio.testing.filesystem import fs  # noqa: F401

ENV_PREFIX = 'ALAS2026_COS'

# the shared folder of the bucket the tests write in. Its own prefix is never
# deleted, only the folder of one test is
TESTS_ROOT = 'tests'

SECRET_ID = os.environ.get(f'{ENV_PREFIX}_SECRET_ID', '')
SECRET_KEY = os.environ.get(f'{ENV_PREFIX}_SECRET_KEY', '')
BUCKET = os.environ.get(f'{ENV_PREFIX}_BUCKET', '')
REGION = os.environ.get(f'{ENV_PREFIX}_REGION', 'ap-shanghai')
ENDPOINT = os.environ.get(f'{ENV_PREFIX}_ENDPOINT') or None

CONFIGURED = bool(SECRET_ID and SECRET_KEY and BUCKET)

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not CONFIGURED,
        reason=(f'{ENV_PREFIX}_SECRET_ID / {ENV_PREFIX}_SECRET_KEY / '
                f'{ENV_PREFIX}_BUCKET are not set'),
    ),
    # every test writes under a prefix of its own (tests/{name}-{8 hex}/) and
    # removes it again, so two of these files would not meet in the bucket; the
    # plugin keeps the items of one file in one worker anyway, i.e. serial
    # within the file, and only lets it run beside another marked file
    pytest.mark.parallel,
]


def make_store(prefix, **kwargs):
    """
    Build a store of the configured bucket.

    Args:
        prefix (str): Key prefix of the store
        **kwargs: Overrides of the constructor arguments (secret_id, secret_key,
            token, endpoint, client, ...)

    Returns:
        CosStore: The store
    """
    arguments = dict(
        bucket=BUCKET,
        region=REGION,
        secret_id=SECRET_ID,
        secret_key=SECRET_KEY,
        endpoint=ENDPOINT,
        prefix=prefix,
    )
    arguments.update(kwargs)
    return CosStore(**arguments)


def folder_of(request):
    """
    The prefix of one test: its name and random characters.

    Args:
        request (pytest.FixtureRequest): The request of the test

    Returns:
        str: E.g. 'tests/test_put_get_roundtrip-3f9a1c02/'
    """
    name = re.sub(r'[^A-Za-z0-9]+', '-', request.node.name).strip('-')
    return f'{TESTS_ROOT}/{name}-{secrets.token_hex(4)}/'


async def delete_folder(store, timeout=30.0):
    """
    Delete every object of the prefix of a store, until the listing is empty.

    The prefix of the test is the only thing removed: the listing of the store
    is bounded by its own prefix, so tests/ and the folders of other tests are
    out of reach.

    The listing of COS is eventually consistent: a key that was just deleted
    stays in a listing for a second or two (measured: still listed at 1.2 s,
    gone at 2.4 s). The deletes are repeated until a listing comes back empty,
    otherwise the next test that writes a folder of the same name would find
    half of the previous one.

    Args:
        store (CosStore): The store bound to the folder of the test
        timeout (float): Seconds to keep deleting. Defaults to 30.0

    Raises:
        AssertionError: If an object survives the deadline
    """
    deadline = time.time() + timeout
    while True:
        remaining = (await store.list()).objects
        if not remaining:
            return
        for relative in remaining:
            await store.delete(relative)
        if time.time() >= deadline:
            raise AssertionError(
                f'objects left in the test folder after {timeout}s: {sorted(remaining)}')
        await trio.sleep(0.5)


@pytest.fixture
async def probe(request):
    """
    A store bound to a folder of its own under tests/ of the bucket.

    Yields:
        CosStore: The store, its folder is emptied when the test ends
    """
    store = make_store(folder_of(request))
    try:
        yield store
    finally:
        try:
            await delete_folder(store)
        finally:
            await store.aclose()


@pytest.fixture
def make_file(fs):
    """
    Write a local file of the test into the in-memory filesystem.

    The local file of a PUT lives in the in-memory filesystem of the project:
    the store reads it through AtomicFile in a worker thread and the bucket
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


async def put(store, make_file, relative, data, **kwargs):
    """
    Upload a content to the bucket through the store.

    Args:
        store (CosStore): The store to upload to
        make_file (Callable): The file writer of the test
        relative (str): Relative key of the object
        data (bytes): Content of the object
        **kwargs: Extra arguments of CosStore.put()

    Returns:
        ObjectInfo: What the server reports about the object
    """
    path = make_file('upload.bin', data)
    return await store.put(relative, path, len(data), hashlib.md5(data).hexdigest(), **kwargs)


class TestStoreBasicsReal:
    """The capabilities and the flat key space of the store."""

    @pytest.mark.trio
    async def test_capabilities(self):
        """COS has no collections and promises no dirs capability."""
        assert CosStore.CAPABILITIES == Capabilities(dirs=False)

    @pytest.mark.trio
    async def test_remove_dirs_is_a_noop(self, probe, make_file):
        """remove_dirs() does nothing: the keys of COS are flat."""
        data = b'keep me'
        await put(probe, make_file, 'v1/data.bin', data)
        assert await probe.remove_dirs(['v1', 'v1/deep']) is None
        assert await probe.get('v1/data.bin') == data
        assert sorted((await probe.list()).objects) == ['v1/data.bin']


class TestListReal:
    """The listing of the workspace prefix."""

    @pytest.mark.trio
    async def test_list_returns_every_depth_with_relative_keys(self, probe, make_file):
        """One listing returns the whole workspace relative to its prefix."""
        keys = [
            'manifest.json',
            'packrepo/latest.pack',
            'packrepo/aaaaaaaa/full.pack',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]
        for relative in keys:
            await put(probe, make_file, relative, relative.encode())
        # the default page of the store, not the one of the pagination test: the
        # baseline is "one request", which only holds while a generation of a
        # channel is smaller than a page
        assert probe.PAGE_SIZE == 1000
        listing = await probe.list()
        assert sorted(listing.objects) == sorted(keys)
        for relative in keys:
            info = listing.objects[relative]
            assert info.size == len(relative.encode())
            assert info.md5 == hashlib.md5(relative.encode()).hexdigest()
            assert info.checksum == ''
        assert abs(listing.server_date - time.time()) < 300
        for relative in keys:
            info = listing.objects[relative]
            assert 0 <= listing.server_date - info.last_modified <= 300

    @pytest.mark.trio
    async def test_list_pagination(self, probe, make_file):
        """The listing follows the continuation token of a page."""
        probe.PAGE_SIZE = 1
        expected = ['v1/f0.bin', 'v1/f1.bin', 'v1/f2.bin']
        for index, relative in enumerate(expected):
            await put(probe, make_file, relative, b'x' * (index + 1))
        assert sorted((await probe.list()).objects) == expected

    @pytest.mark.trio
    async def test_a_workspace_never_published_lists_nothing(self, probe):
        """A workspace that was never published is an empty listing, not an error."""
        listing = await probe.list()
        assert listing.objects == {}
        assert abs(listing.server_date - time.time()) < 300

    @pytest.mark.trio
    async def test_prefix_isolation(self, probe, make_file):
        """The store never lists the objects of a sibling prefix.

        The sibling is named after the folder of this test plus a suffix, so
        the two prefixes share their text up to the last character but one.
        Without the trailing '/' of the prefix, the listing of the test folder
        would include the sibling.
        """
        sibling = make_store(probe.prefix.rstrip('/') + '-sibling/')
        try:
            await put(probe, make_file, 'v1/mine.bin', b'mine')
            await put(sibling, make_file, 'v1/theirs.bin', b'theirs')
            assert sorted((await probe.list()).objects) == ['v1/mine.bin']
            assert sorted((await sibling.list()).objects) == ['v1/theirs.bin']
        finally:
            try:
                await delete_folder(sibling)
            finally:
                await sibling.aclose()

    @pytest.mark.trio
    async def test_a_prefix_needing_an_escape(self, request, make_file):
        """A workspace whose name has a space or a non-ascii character lists its objects.

        The prefix travels as a query parameter, and the query is the one place
        the store hands the encoding to yarl, which writes a space as '+'. If
        the service read that '+' as a plus instead of a space, the signature
        and the filter would both disagree and every object of the workspace
        would look missing (the uploader would resend everything, the cleaner
        would want to delete nothing or everything).
        """
        prefix = folder_of(request) + '中文 目录/'
        store = make_store(prefix)
        try:
            data = b'in a folder with a space'
            await put(store, make_file, 'v1/data.bin', data)
            assert await store.get('v1/data.bin') == data
            assert sorted((await store.list()).objects) == ['v1/data.bin']
        finally:
            try:
                await delete_folder(store)
            finally:
                await store.aclose()


class TestPutGetReal:
    """The bytes, metadata and keys of a written object."""

    @pytest.mark.trio
    async def test_put_get_roundtrip_reports_the_stored_md5(self, probe, make_file):
        """The bytes, the ETag MD5 and the CRC64 of the object come back."""
        data = b'\x00\x01hello world' * 100
        info = await put(probe, make_file, 'v1/data.bin', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert info.checksum.isdigit()
        assert await probe.get('v1/data.bin') == data
        listing = await probe.list()
        listed = listing.objects['v1/data.bin']
        head = await probe.api.head(probe.prefix + 'v1/data.bin')
        assert listed.size == len(data)
        assert listed.md5 == info.md5
        assert listed.checksum == ''
        # the listing and HEAD report the moment of the write; the PUT answer
        # is the Date of the response, which can be a second later
        assert listed.last_modified == head.last_modified

    @pytest.mark.trio
    async def test_nested_and_unicode_key(self, probe, make_file):
        """A key of several segments and non-ascii characters survives the wire.

        The key carries a '+' and a space, which the store escapes segment by
        segment itself; this is the test that says so against the real service.
        """
        data = b'unicode key'
        relative = 'v1/中文 目录/a+b.txt'
        info = await put(probe, make_file, relative, data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await probe.get(relative) == data
        assert sorted((await probe.list()).objects) == [relative]

    @pytest.mark.trio
    async def test_key_at_the_workspace_root(self, probe, make_file):
        """A key without a folder is the layout of the published contract.

        manifest.json sits at the root of the workspace
        ({Prefix}/{workspace}/manifest.json, see manifest.MANIFEST_FILE), not
        under a folder, and every other key of this module writes below v1/.
        A store that joined prefix and key with a '/' of its own would put it
        under a folder of an empty name.
        """
        data = b'{"schema": 1}'
        info = await put(probe, make_file, 'manifest.json', data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await probe.get('manifest.json') == data
        assert sorted((await probe.list()).objects) == ['manifest.json']
        head = await probe.api.head(probe.prefix + 'manifest.json')
        assert head.size == len(data)

    @pytest.mark.trio
    async def test_empty_object(self, probe, make_file):
        """A zero byte object is a valid object."""
        info = await put(probe, make_file, 'v1/empty.bin', b'')
        assert info.size == 0
        assert info.md5 == hashlib.md5(b'').hexdigest()
        assert await probe.get('v1/empty.bin') == b''

    @pytest.mark.trio
    async def test_overwrite_replaces_content_and_md5(self, probe, make_file):
        """A key written twice holds the second content and its MD5."""
        first = await put(probe, make_file, 'v1/data.bin', b'first')
        second = await put(probe, make_file, 'v1/data.bin', b'second')
        assert first.md5 != second.md5
        assert second.md5 == hashlib.md5(b'second').hexdigest()
        assert await probe.get('v1/data.bin') == b'second'
        head = await probe.api.head(probe.prefix + 'v1/data.bin')
        assert head.md5 == second.md5
        assert await probe.verify('v1/data.bin', second.md5, second) is True
        assert await probe.verify('v1/data.bin', first.md5, second) is False

    @pytest.mark.trio
    async def test_a_large_upload_never_reads_the_object_back(
            self, probe, make_file, monkeypatch):
        """An upload costs one PUT and no GET at all.

        The downlink of the bucket is billed: a verification that read the
        object back would download every compiled wheel of every run, which is
        the cost the plan exists to avoid. The store rests on Content-MD5 and
        the ETag instead, and this test is what fails the day a read-back is
        added.
        """
        calls = []
        original = probe.api._client.request

        async def record(method, url, **kwargs):
            calls.append((method, url))
            return await original(method, url, **kwargs)

        monkeypatch.setattr(probe.api._client, 'request', record)
        data = b'no read back ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await put(probe, make_file, 'v1/large.pack', data)
        assert [method for method, _url in calls] == ['PUT']
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        head = await probe.api.head(probe.prefix + 'v1/large.pack')
        assert head.size == len(data)
        assert head.md5 == info.md5

    @pytest.mark.trio
    async def test_object_headers_reach_the_bucket(self, probe, make_file):
        """Content-Type and Cache-Control are stored on the object.

        The uploader sets them per path (manifest.json is json and no-cache, a
        pack is an immutable octet stream). A header the store forgets to send
        is a cache that serves a stale manifest for a year, so it is checked
        against the service and not only against the fake.
        """
        await put(
            probe, make_file, 'manifest.json', b'{}',
            content_type='application/json; charset=utf-8', cache_control='no-cache')
        # the metadata of the object is on the HEAD answer, ObjectInfo does not
        # carry it: the core flow never reads a Content-Type back
        response = await probe.api._request(
            'HEAD', probe.prefix + 'manifest.json')
        assert response.headers['Content-Type'] == 'application/json; charset=utf-8'
        assert response.headers['Cache-Control'] == 'no-cache'


class TestVerifyReal:
    """Proving one stored object against a local MD5."""

    @pytest.mark.trio
    async def test_a_listing_md5_is_compared_without_a_request(
            self, probe, make_file, monkeypatch):
        """An ObjectInfo that carries the md5 decides the key without a request."""
        data = b'verify me'
        info = await put(probe, make_file, 'v1/data.bin', data)
        listed = (await probe.list()).objects['v1/data.bin']
        calls = []
        original = probe.api._client.request_once

        async def record(method, url, **kwargs):
            calls.append((method, url))
            return await original(method, url, **kwargs)

        monkeypatch.setattr(probe.api._client, 'request_once', record)
        assert listed.md5 == info.md5 == hashlib.md5(data).hexdigest()
        assert await probe.verify('v1/data.bin', info.md5, listed) is True
        assert await probe.verify(
            'v1/data.bin', hashlib.md5(b'other').hexdigest(), listed) is False
        assert calls == []

    @pytest.mark.trio
    async def test_a_put_answer_without_md5_is_proven_by_one_head(
            self, probe, make_file, monkeypatch):
        """A PUT whose ETag is not an MD5 carries the CRC64 a HEAD repeats."""
        data = b'checksum me'
        info = await put(probe, make_file, 'v1/data.bin', data)
        assert info.checksum.isdigit()
        fallback = ObjectInfo(
            size=info.size, last_modified=info.last_modified, checksum=info.checksum)
        calls = []
        original = probe.api._client.request_once

        async def record(method, url, **kwargs):
            calls.append((method, url))
            return await original(method, url, **kwargs)

        monkeypatch.setattr(probe.api._client, 'request_once', record)
        assert await probe.verify('v1/data.bin', info.md5, fallback) is True
        assert [method for method, _url in calls] == ['HEAD']
        changed = ObjectInfo(
            size=info.size, last_modified=info.last_modified,
            checksum='0' if info.checksum != '0' else '1')
        assert await probe.verify('v1/data.bin', info.md5, changed) is False
        assert [method for method, _url in calls] == ['HEAD', 'HEAD']

    @pytest.mark.trio
    async def test_a_listing_without_md5_cannot_prove_an_object(self, probe, make_file):
        """An answer with neither an MD5 nor a checksum is incomplete."""
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
        data = b'no digest at all'
        await put(probe, make_file, 'v1/data.bin', data)
        listed = ObjectInfo(size=len(data), last_modified=0.0)
        with pytest.raises(IncompleteStore, match='no MD5 or checksum'):
            await probe.verify('v1/data.bin', hashlib.md5(data).hexdigest(), listed)

    @pytest.mark.trio
    async def test_verify_missing_key_is_object_not_found(self, probe):
        """A missing object raises ObjectNotFound."""
        info = ObjectInfo(size=0, last_modified=0.0, checksum='42')
        with pytest.raises(ObjectNotFound):
            await probe.verify('v1/missing.bin', hashlib.md5(b'').hexdigest(), info)


class TestDeleteReal:
    """Deleting an object, twice or not at all."""

    @pytest.mark.trio
    async def test_delete_is_idempotent_and_leaves_the_other_keys(self, probe, make_file):
        """A key deleted twice, a missing key, and the sibling key are handled."""
        await put(probe, make_file, 'v1/a.bin', b'a')
        await put(probe, make_file, 'v1/b.bin', b'b')
        await probe.delete('v1/a.bin')
        await probe.delete('v1/a.bin')
        await probe.delete('v1/never.bin')
        with pytest.raises(ObjectNotFound):
            await probe.get('v1/a.bin')
        assert await probe.get('v1/b.bin') == b'b'
        # the listing of COS is eventually consistent after a delete
        deadline = time.time() + 15.0
        while True:
            remaining = sorted((await probe.list()).objects)
            if remaining == ['v1/b.bin']:
                break
            if time.time() >= deadline:
                raise AssertionError(f'deleted key still listed: {remaining}')
            await trio.sleep(0.5)


class TestErrorsReal:
    """The failures of the bucket become the errors of the store."""

    @pytest.mark.trio
    async def test_missing_key_is_object_not_found(self, probe):
        """A missing key on a read is ObjectNotFound."""
        with pytest.raises(ObjectNotFound):
            await probe.get('v1/missing.bin')

    @pytest.mark.trio
    async def test_a_missing_bucket_is_bucket_not_found(self, request):
        """A missing bucket is BucketNotFound on list and on delete.

        A cleanup that read a missing bucket as an unpublished workspace would
        report success on a remote that has to be configured again, and a
        delete must never swallow it as it swallows a missing key.
        """
        store = make_store(
            folder_of(request),
            bucket=f'alasio-missing-{secrets.token_hex(4)}',
            endpoint=None,
        )
        try:
            with pytest.raises(BucketNotFound) as caught:
                await store.list()
            assert 'does not exist' in str(caught.value)
            assert 'Bucket' in str(caught.value)
            assert not isinstance(caught.value, ObjectNotFound)
            with pytest.raises(BucketNotFound):
                await store.delete('v1/data.bin')
        finally:
            await store.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('override', [
        {'secret_key': 'wrong-secret-of-the-test'},
        {'secret_id': 'AKIDwrongSecretIdOfTheTest'},
    ])
    async def test_a_wrong_credential_is_refused(self, request, override):
        """A wrong SecretKey or SecretId is refused with a signature error."""
        store = make_store(folder_of(request), **override)
        try:
            with pytest.raises(CosError) as caught:
                await store.list()
        finally:
            await store.aclose()
        assert caught.value.status == 403
        assert caught.value.code in (
            'SignatureDoesNotMatch', 'InvalidAccessKeyId', 'AccessDenied')
        for value in override.values():
            assert value not in str(caught.value)

    @pytest.mark.trio
    async def test_overwrite_moves_last_modified_forward(self, probe, make_file):
        """A rewrite of the same content keeps the MD5 and moves the time.

        The cleaner takes the age of an object from LastModified: a rewritten
        object must look young again, or a generation that was just published
        would be deleted on the next run.

        The two answers are not the same clock reading: the LastModified of a
        PUT answer is the Date of the response, which can be a second after the
        object was written (measured). So the mtime of the object is compared
        with HEAD and with the listing, not with the answer of the PUT.
        """
        data = b'same bytes'
        first = await put(probe, make_file, 'v1/data.bin', data)
        await trio.sleep(1.2)
        second = await put(probe, make_file, 'v1/data.bin', data)
        assert second.md5 == first.md5
        assert second.last_modified > first.last_modified
        head = await probe.api.head(probe.prefix + 'v1/data.bin')
        listed = (await probe.list()).objects['v1/data.bin']
        # HEAD and the listing report the moment of the write, and they agree
        assert head.last_modified == listed.last_modified
        # the write happened between the two responses
        assert first.last_modified <= head.last_modified <= second.last_modified

    @pytest.mark.trio
    async def test_concurrent_uploads(self, probe, make_file):
        """Four transfers run at once over one client, and all of them arrive.

        The uploader runs its transfers as trio tasks over one connection pool.
        The in-process fake of the offline tests cannot say whether the pool of
        a real TLS connection serves four requests at once; this can.
        """
        contents = {index: b'concurrent %d' % index for index in range(4)}
        paths = {
            index: make_file('concurrent-%d.bin' % index, data)
            for index, data in contents.items()
        }

        async def upload(index):
            data = contents[index]
            await probe.put(
                'v1/c%d.bin' % index, paths[index], len(data), hashlib.md5(data).hexdigest())

        async with trio.open_nursery() as nursery:
            for index in contents:
                nursery.start_soon(upload, index)
        assert sorted((await probe.list()).objects) == [
            'v1/c%d.bin' % index for index in contents]
