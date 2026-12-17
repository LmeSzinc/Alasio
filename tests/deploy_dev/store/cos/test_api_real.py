"""
The COS API layer against the real bucket.

The tests of this module pin CosApi: the raw COS object operations and the
answers of the service, without the workspace prefix binding or the ObjectStore
semantics of CosStore (those are pinned in test_store_real.py). The external
judge of the API layer is the real service, so a change of its ETag, CRC64,
listing or error documents is noticed here, at the layer that parses them.

The tests of this module are skipped unless the credential of the bucket is
configured: ALAS2026_COS_SECRET_ID, ALAS2026_COS_SECRET_KEY and
ALAS2026_COS_BUCKET must all be in the environment. The region falls back to
the region of the project's bucket and is overridable:

    ALAS2026_COS_BUCKET    required, name of the bucket with the APPID suffix
    ALAS2026_COS_REGION    ap-shanghai
    ALAS2026_COS_ENDPOINT  derived from the bucket and the region

The module is marked `network` as well, so it runs on CI only, see
tests/conftest.py. A local run with a credential is:

    CI=1 pytest tests/deploy_dev/store/cos/test_api_real.py

Fixed here:

- ListObjectsV2 reports size, ETag (the MD5 of a single PUT) and LastModified,
  follows the continuation token and carries the Date of the server;
- HEAD reports size, ETag, Last-Modified and the CRC64 digest of the object;
- PUT enforces Content-MD5 before it writes anything, stores Content-Type and
  Cache-Control, and reports the ETag and CRC64 of the stored bytes;
- GET answers the missing key and the missing bucket with the codes of their
  XML error documents;
- DELETE answers 204, and a missing key is a success as well (the service
  deletes idempotently);
- every segment of a key is escaped, including '+' and non-ascii characters;
- a signature error names the credential check, never the credential itself.

What is deliberately not tested here: the retry schedule and the body of a
retried PUT (a real service cannot be made to fail on demand, the offline suite
pins both), the multipart limit, and the appearance of a just-written object in
a listing (the listing is eventually consistent, so that assertion would be
flaky by design; the store never relies on it).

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

from alasio.deploy_dev.store.cos import CosApi, CosError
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


def make_api(**kwargs):
    """
    Build an API client of the configured bucket.

    Args:
        **kwargs: Overrides of the constructor arguments (bucket, region,
            secret_id, secret_key, token, endpoint, client, ...)

    Returns:
        CosApi: The API client
    """
    arguments = dict(
        bucket=BUCKET,
        region=REGION,
        secret_id=SECRET_ID,
        secret_key=SECRET_KEY,
        endpoint=ENDPOINT,
    )
    arguments.update(kwargs)
    return CosApi(**arguments)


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


async def delete_folder(api, prefix, timeout=30.0):
    """
    Delete every object of a prefix, until the listing is empty.

    The prefix of the test is the only thing removed: the listing is bounded by
    its own prefix, so tests/ and the folders of other tests are out of reach.

    The listing of COS is eventually consistent: a key that was just deleted
    stays in a listing for a second or two. The deletes are repeated until a
    listing comes back empty, otherwise the next test that writes a folder of
    the same name would find half of the previous one.

    Args:
        api (CosApi): The API client of the bucket
        prefix (str): Prefix of the folder to empty
        timeout (float): Seconds to keep deleting. Defaults to 30.0

    Raises:
        AssertionError: If an object survives the deadline
    """
    deadline = time.time() + timeout
    while True:
        remaining = [entry.key for entry in (await api.list(prefix)).entries]
        if not remaining:
            return
        for key in remaining:
            try:
                await api.delete(key)
            except CosError as e:
                if e.status != 404:
                    raise
        if time.time() >= deadline:
            raise AssertionError(
                f'objects left in the test folder after {timeout}s: {sorted(remaining)}')
        await trio.sleep(0.5)


class Probe:
    """
    The API client and the unique prefix of one test.

    Attributes:
        api (CosApi): The API client bound to the bucket
        folder (str): Key prefix of the test, ending with '/'
    """

    def __init__(self, api, folder):
        """
        Args:
            api (CosApi): The API client
            folder (str): Key prefix of the test
        """
        self.api = api
        self.folder = folder

    def key(self, relative):
        """
        Args:
            relative (str): Key relative to the test prefix

        Returns:
            str: Full key in the bucket, e.g. 'tests/test_x-1a2b/v1/data.bin'
        """
        return f'{self.folder}{relative}'

    async def upload(self, make_file, relative, data, md5=None, **kwargs):
        """
        Upload a content under the prefix of the test.

        Args:
            make_file (Callable): The local file writer of the test
            relative (str): Key relative to the test prefix
            data (bytes): Content of the object
            md5 (str): MD5 to send, the MD5 of data when None
            **kwargs: Extra arguments of CosApi.put()

        Returns:
            ObjectInfo: What the server reports about the object
        """
        key = self.key(relative)
        path = make_file('upload.bin', data)
        digest = hashlib.md5(data).hexdigest() if md5 is None else md5
        return await self.api.put(key, path, len(data), digest, **kwargs)


@pytest.fixture
async def probe(request):
    """
    An API client and a prefix of its own under tests/ of the bucket.

    Yields:
        Probe: The API and its prefix; the objects of the prefix are deleted
            when the test ends
    """
    api = make_api()
    folder = folder_of(request)
    try:
        yield Probe(api, folder)
    finally:
        try:
            await delete_folder(api, folder)
        finally:
            await api.aclose()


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


class TestListReal:
    """ListObjectsV2 and the values it reports."""

    @pytest.mark.trio
    async def test_list_reports_size_etag_time_and_server_date(self, probe, make_file):
        """A listing carries the size, ETag, LastModified and Date of the service."""
        before = time.time()
        data = b'listed object'
        info = await probe.upload(make_file, 'v1/data.bin', data)
        listing = await probe.api.list(probe.folder)
        assert [entry.key for entry in listing.entries] == [probe.key('v1/data.bin')]
        entry = listing.entries[0]
        assert entry.size == len(data)
        assert entry.etag == hashlib.md5(data).hexdigest() == info.md5
        assert before - 60 <= entry.last_modified <= time.time() + 60
        # the clock of the cleaner comes from the server, not from this machine
        assert abs(listing.server_date - time.time()) < 300
        # the age of an object is the difference of two values of the one clock
        assert 0 <= listing.server_date - entry.last_modified <= 300

    @pytest.mark.trio
    async def test_list_pagination_follows_the_continuation_token(self, probe, make_file):
        """A page size of one forces a request per object and returns all of them."""
        expected = []
        for index in range(3):
            relative = 'v1/f%d.bin' % index
            await probe.upload(make_file, relative, b'x' * (index + 1))
            expected.append(probe.key(relative))
        listing = await probe.api.list(probe.folder, page_size=1)
        assert sorted(entry.key for entry in listing.entries) == expected
        assert listing.server_date > 0

    @pytest.mark.trio
    async def test_list_is_recursive_without_a_delimiter(self, probe, make_file):
        """One listing returns the root file and the deep keys at once.

        The same prefix asked with `delimiter=/` collapses the deep keys into
        CommonPrefixes and answers only the root file. The API sends no
        delimiter, which is exactly what makes its listing recursive; this test
        pins the difference against the service instead of assuming it.
        """
        for relative in ('manifest.json', 'packrepo/aaaaaaaa/full.pack'):
            await probe.upload(make_file, relative, relative.encode())
        listing = await probe.api.list(probe.folder)
        assert sorted(entry.key for entry in listing.entries) == [
            probe.key('manifest.json'), probe.key('packrepo/aaaaaaaa/full.pack')]
        response = await probe.api._request(
            'GET', '',
            params={'list-type': '2', 'prefix': probe.folder, 'delimiter': '/'},
        )
        text = response.content.decode('utf-8')
        assert '<Key>' in text and 'manifest.json' in text
        assert 'full.pack' not in text
        assert '<CommonPrefixes>' in text

    @pytest.mark.trio
    async def test_list_of_a_missing_prefix_is_empty(self, probe):
        """A prefix that does not exist is an empty answer with the server clock."""
        listing = await probe.api.list(probe.folder + 'never-published/')
        assert listing.entries == []
        assert abs(listing.server_date - time.time()) < 300

    @pytest.mark.trio
    async def test_a_prefix_needing_an_escape_lists_its_objects(self, probe, make_file):
        """A prefix with a space and non-ascii characters filters correctly.

        The prefix travels as a query parameter, where yarl writes a space as
        '+'; if the service read that '+' as a plus instead of a space, the
        signature and the filter would both disagree and the objects would look
        missing.
        """
        prefix = probe.folder + '中文 目录/'
        key = prefix + 'v1/data.bin'
        data = b'in a folder with a space'
        path = make_file('upload.bin', data)
        await probe.api.put(key, path, len(data), hashlib.md5(data).hexdigest())
        assert await probe.api.get(key) == data
        listing = await probe.api.list(prefix)
        assert [entry.key for entry in listing.entries] == [key]


class TestHeadReal:
    """HEAD Object and the metadata it carries."""

    @pytest.mark.trio
    async def test_head_reports_size_etag_time_and_checksum(self, probe, make_file):
        """HEAD carries the same size, MD5, Last-Modified and CRC64 as PUT."""
        data = b'the head of the stored object'
        info = await probe.upload(make_file, 'v1/data.bin', data)
        head = await probe.api.head(probe.key('v1/data.bin'))
        assert head.size == len(data)
        assert head.md5 == hashlib.md5(data).hexdigest() == info.md5
        assert head.checksum == info.checksum
        assert head.checksum.isdigit()
        assert abs(head.last_modified - time.time()) < 300

    @pytest.mark.trio
    async def test_the_crc64_of_known_content_is_reported(self, probe, make_file):
        """The checksum header is the decimal CRC-64/XZ of the stored content.

        'hello world' is 0x53037ecdef2352da; a change of the digest the service
        computes, or of the header it names, is noticed here and not in
        production.
        """
        info = await probe.upload(make_file, 'v1/known.bin', b'hello world')
        assert info.md5 == hashlib.md5(b'hello world').hexdigest()
        assert info.checksum == '5981764153023615706'
        head = await probe.api.head(probe.key('v1/known.bin'))
        assert head.checksum == '5981764153023615706'

    @pytest.mark.trio
    async def test_head_of_a_missing_key_is_404(self, probe):
        """A HEAD of a missing key carries the status, and no usable body code."""
        with pytest.raises(CosError) as caught:
            await probe.api.head(probe.key('v1/missing.bin'))
        assert caught.value.status == 404
        assert caught.value.code in (None, 'NoSuchKey')


class TestGetReal:
    """GET Object and the bytes it returns."""

    @pytest.mark.trio
    async def test_get_returns_the_stored_bytes_and_missing_key_is_404(self, probe, make_file):
        """A stored object reads back; a missing key is a 404 NoSuchKey."""
        data = b'hello real cos ' * 128
        info = await probe.upload(make_file, 'v1/data.bin', data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        key = probe.key('v1/data.bin')
        assert await probe.api.get(key) == data
        with pytest.raises(CosError) as caught:
            await probe.api.get(probe.key('v1/missing.bin'))
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchKey'

    @pytest.mark.trio
    async def test_get_of_an_empty_object_is_an_empty_body(self, probe, make_file):
        """A zero byte object is a valid object."""
        info = await probe.upload(make_file, 'v1/empty.bin', b'')
        assert info.size == 0
        assert info.md5 == hashlib.md5(b'').hexdigest()
        assert await probe.api.get(probe.key('v1/empty.bin')) == b''

    @pytest.mark.trio
    @pytest.mark.parametrize('segment', [
        'a#b.txt', 'a?b.txt', 'a%b.txt', 'a&b.txt', 'a=b.txt', 'a b.txt',
        'a+b.txt', '中文 目录.bin',
    ])
    async def test_a_key_needing_an_escape_roundtrips(self, probe, make_file, segment):
        """A key of reserved or non-ascii characters is stored under that very key.

        Unescaped, '#' would start a fragment, '?' a query and '%' would be
        decoded a second time; '+' would be read as a space; '&' and '=' would
        have to be read as separators of the canonical string. Each one is
        checked against the service, not only against the fake.
        """
        relative = f'v1/{segment}'
        data = ('content of ' + segment).encode('utf-8')
        info = await probe.upload(make_file, relative, data)
        key = probe.key(relative)
        assert info.md5 == hashlib.md5(data).hexdigest()
        assert await probe.api.get(key) == data
        listing = await probe.api.list(probe.folder)
        assert [entry.key for entry in listing.entries] == [key]


class TestPutReal:
    """The PUT of one object and what the bucket accepts or refuses."""

    @pytest.mark.trio
    async def test_put_overwrite_reports_the_md5_and_checksum_of_the_new_content(
            self, probe, make_file):
        """A single PUT reports the ETag MD5 and CRC64 of the stored bytes."""
        first = await probe.upload(make_file, 'v1/data.bin', b'first')
        second = await probe.upload(make_file, 'v1/data.bin', b'second')
        assert first.md5 == hashlib.md5(b'first').hexdigest()
        assert second.md5 == hashlib.md5(b'second').hexdigest()
        assert first.md5 != second.md5
        assert first.checksum != second.checksum
        assert await probe.api.get(probe.key('v1/data.bin')) == b'second'

    @pytest.mark.trio
    async def test_content_md5_is_enforced_and_nothing_is_stored(self, probe, make_file):
        """A wrong Content-MD5 answers 400 BadDigest and the object is not stored."""
        data = b'payload that is uploaded with a wrong digest'
        path = make_file('data.bin', data)
        key = probe.key('v1/bad.bin')
        with pytest.raises(CosError) as caught:
            await probe.api.put(key, path, len(data), '0' * 32)
        assert caught.value.status == 400
        assert caught.value.code == 'BadDigest'
        with pytest.raises(CosError) as caught:
            await probe.api.get(key)
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchKey'

    @pytest.mark.trio
    async def test_put_of_a_large_object_reports_the_whole_object(self, probe, make_file):
        """An object larger than a megabyte is uploaded and reported whole.

        The content is not read back: the downlink of the bucket is billed, and
        the ETag plus the size of the object already prove what was written.
        """
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        info = await probe.upload(make_file, 'v1/large.pack', data)
        assert info.size == len(data)
        assert info.md5 == hashlib.md5(data).hexdigest()
        head = await probe.api.head(probe.key('v1/large.pack'))
        assert head.size == len(data)
        assert head.md5 == info.md5

    @pytest.mark.trio
    async def test_a_large_upload_never_reads_the_object_back(
            self, probe, make_file, monkeypatch):
        """An upload costs one PUT and no GET at all.

        The downlink of the bucket is billed: a verification that read the
        object back would download every compiled wheel of every run, which is
        the cost the plan exists to avoid. The API rests on Content-MD5 and the
        ETag instead, and this test is what fails the day a read-back is added.
        """
        calls = []
        original = probe.api._client.request

        async def record(method, url, **kwargs):
            calls.append((method, url))
            return await original(method, url, **kwargs)

        monkeypatch.setattr(probe.api._client, 'request', record)
        data = b'no read back ' * (1 << 17)
        assert len(data) > (1 << 20)
        await probe.upload(make_file, 'v1/large.pack', data)
        assert [method for method, _url in calls] == ['PUT']

    @pytest.mark.trio
    async def test_object_headers_reach_the_bucket(self, probe, make_file):
        """Content-Type and Cache-Control are stored on the object."""
        await probe.upload(
            make_file, 'manifest.json', b'{}',
            content_type='application/json; charset=utf-8', cache_control='no-cache')
        response = await probe.api._request('HEAD', probe.key('manifest.json'))
        assert response.headers['Content-Type'] == 'application/json; charset=utf-8'
        assert response.headers['Cache-Control'] == 'no-cache'


class TestDeleteReal:
    """DELETE Object and the missing key answer."""

    @pytest.mark.trio
    async def test_delete_answers_204_and_a_missing_key_is_a_success(
            self, probe, make_file):
        """A successful delete answers 204; a missing key is deleted idempotently."""
        data = b'delete me'
        await probe.upload(make_file, 'v1/data.bin', data)
        key = probe.key('v1/data.bin')
        assert await probe.api.delete(key) == 204
        with pytest.raises(CosError) as caught:
            await probe.api.get(key)
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchKey'
        assert await probe.api.delete(probe.key('v1/never.bin')) in (200, 204)


class TestErrorsReal:
    """The refusals of the service and the errors the API raises."""

    @pytest.mark.trio
    @pytest.mark.parametrize('override', [
        {'secret_key': 'wrong-secret-of-the-test'},
        {'secret_id': 'AKIDwrongSecretIdOfTheTest'},
    ])
    async def test_a_wrong_credential_is_refused(self, override):
        """A wrong SecretKey or SecretId is refused with a signature error.

        The two halves fail with different codes (SignatureDoesNotMatch and
        InvalidAccessKeyId, measured) and the message must name the policy or
        the clock of the machine, never the credential it was given.
        """
        api = make_api(**override)
        try:
            with pytest.raises(CosError) as caught:
                await api.list(f'{TESTS_ROOT}/')
        finally:
            await api.aclose()
        assert caught.value.status == 403
        assert caught.value.code in (
            'SignatureDoesNotMatch', 'InvalidAccessKeyId', 'AccessDenied')
        for value in override.values():
            assert value not in str(caught.value)

    @pytest.mark.trio
    async def test_a_missing_bucket_is_404_no_such_bucket(self):
        """A Bucket that does not exist is refused with NoSuchBucket, not NoSuchKey."""
        api = make_api(
            bucket=f'alasio-missing-{secrets.token_hex(4)}',
            endpoint=None,
        )
        try:
            with pytest.raises(CosError) as caught:
                await api.list(f'{TESTS_ROOT}/')
        finally:
            await api.aclose()
        assert caught.value.status == 404
        assert caught.value.code == 'NoSuchBucket'
