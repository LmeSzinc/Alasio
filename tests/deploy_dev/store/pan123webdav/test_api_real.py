"""
The 123pan WebDAV API layer against the real 123pan WebDAV service.

The real service is the external judge of Pan123WebDavApi: these tests pin the
protocol behavior the API layer (api.py) relies on and exposes. The store layer
(Pan123WebDavStore) is pinned by test_store_real.py against the same service,
and the offline suite pins both layers against the fake service.

The tests of this module are skipped unless the credential is configured:
ALAS2026_123PAN_USERNAME and ALAS2026_123PAN_PASSWORD must both be in the
environment. The base URL falls back to the production WebDAV endpoint of
123pan and is overridable:

    ALAS2026_123PAN_BASE_URL  https://webdav.123pan.cn/webdav

The public direct-link root used by the CDN API tests is optional. It is a test
setting only: the runtime configuration of a remote sets the direct link
through the DirectBaseUrl field of the configuration file, not through an
environment variable. When it is unset, only the CDN tests are skipped and the
rest of the module runs normally:

    ALAS2026_123PAN_DIRECT_BASE_URL  https://vip.123pan.cn/{uid}/pack

The module is marked `network` as well, so it runs on CI only, see
tests/conftest.py. A local run with a credential is:

    CI=1 pytest tests/deploy_dev/store/pan123webdav/test_api_real.py

Fixed here:

- Basic auth refuses wrong credentials with 401;
- PROPFIND Depth 0 / 1 / infinity returns size, ETag (not a content digest),
  mtime and the Date header; a missing path answers 404;
- HEAD answers 200 for a file and for a collection, reports no Last-Modified
  and a fixed text/plain Content-Type, so the API does not use HEAD;
- MKCOL creates a collection, an existing collection answers 201 and a
  missing parent answers 409;
- PUT answers 201 and ignores Content-MD5 (a wrong header still stores the
  bytes); the digest read from the 302 Location is the MD5 of the stored bytes;
- GET of a file follows the signed redirect and returns the bytes; a missing
  key answers 404 and a collection answers 405;
- DELETE of a file answers 204, a missing key answers 404, a collection delete
  is recursive; a delete becomes visible to PROPFIND and the digest after a
  moment;
- the public direct link of the same account returns the MD5 of the uploaded
  bytes without a credential or digest header; a missing key answers 403 with
  code 1023, a zero-byte object answers 416 on the stable CDN host, and a body
  over the readback bound fails before it is hashed.

What is deliberately not tested here: the retry schedule and the body of a
retried PUT (a real service cannot be made to fail on demand, the offline suite
pins both), the visibility delay assertion on the shared collection, and the
Content-Type property of a collection (not a dependency of the API).

Every test works under tests/ of the account, in a collection of its own: its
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
import httpx2
import pytest
import trio

from alasio.deploy_dev.store.pan123webdav import (
    Pan123CdnApi, Pan123CdnError, Pan123CdnUnavailable, Pan123WebDavApi, Pan123WebDavError
)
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


def make_api(**kwargs):
    """
    Build an API client of the configured account.

    Args:
        **kwargs: Overrides of the constructor arguments (base_url, username,
            password, client, timeout)

    Returns:
        Pan123WebDavApi: The API client
    """
    arguments = dict(base_url=BASE_URL, username=USERNAME, password=PASSWORD)
    arguments.update(kwargs)
    return Pan123WebDavApi(**arguments)


def make_cdn_api(**kwargs):
    """
    Build a direct-link API client of the configured account.

    Args:
        **kwargs: Overrides of the constructor arguments (base_url, client,
            timeout)

    Returns:
        Pan123CdnApi: The direct-link API client
    """
    arguments = dict(base_url=DIRECT_BASE_URL)
    arguments.update(kwargs)
    return Pan123CdnApi(**arguments)


def folder_of(request):
    """
    The collection key of one test: its name and random characters.

    Args:
        request (pytest.FixtureRequest): The request of the test

    Returns:
        str: E.g. 'tests/test_put_get_roundtrip-3f9a1c02'
    """
    name = re.sub(r'[^A-Za-z0-9]+', '-', request.node.name).strip('-')
    return f'{TESTS_ROOT}/{name[:60]}-{secrets.token_hex(4)}'


class Probe:
    """
    The API client and the unique collection of one test.

    Attributes:
        api (Pan123WebDavApi): The API client bound to the account
        folder (str): Key of the collection of this test relative to the base
        created (set): Sub-collections already created by ensure_dir()
    """

    def __init__(self, api, folder):
        """
        Args:
            api (Pan123WebDavApi): The API client
            folder (str): Key of the collection of this test
        """
        self.api = api
        self.folder = folder
        self.created = set()

    def key(self, relative):
        """
        Args:
            relative (str): Key relative to the collection of the test

        Returns:
            str: Full key relative to the base URL, e.g.
                'tests/test_x-1a2b/v1/data.bin'
        """
        return f'{self.folder}/{relative}'

    async def ensure_dir(self, relative):
        """
        Create a sub-collection of the test and its parents.

        Args:
            relative (str): Collection key relative to the test collection,
                e.g. 'v1/deep'
        """
        current = self.folder
        for part in relative.split('/') if relative else ():
            current = f'{current}/{part}'
            if current in self.created:
                continue
            await self.api.mkcol(current)
            self.created.add(current)


@pytest.fixture
async def probe(request):
    """
    An API client bound to a collection of its own under tests/ of the account.

    Yields:
        Probe: The API and its collection; the collection is deleted when the
            test ends
    """
    api = make_api()
    folder = folder_of(request)
    try:
        # the shared tests collection may not exist on a fresh account
        await api.mkcol(TESTS_ROOT)
        await api.mkcol(folder)
        yield Probe(api, folder)
    finally:
        try:
            try:
                await api.delete(folder, collection=True)
            except Pan123WebDavError as e:
                if e.status != 404:
                    raise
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


async def upload(probe, make_file, relative, data, md5=None, **kwargs):
    """
    Upload a content into the collection of the test, creating its parents.

    Args:
        probe (Probe): The test probe
        make_file (Callable): The file writer of the test
        relative (str): Key relative to the collection of the test
        data (bytes): Content of the object
        md5 (str): MD5 to send, the MD5 of data when None
        **kwargs: Extra arguments of Pan123WebDavApi.upload()

    Returns:
        int: The status of the PUT (201)
    """
    parent = relative.rpartition('/')[0]
    if parent:
        await probe.ensure_dir(parent)
    path = make_file('upload.bin', data)
    digest = hashlib.md5(data).hexdigest() if md5 is None else md5
    return await probe.api.upload(probe.key(relative), path, len(data), digest, **kwargs)


async def head_request(probe, key, collection=False):
    """
    Send one HEAD request to the WebDAV origin without retry or logging.

    The API layer does not expose HEAD: the service answers a file and a
    collection with the same 200 and lacks Last-Modified, which is why the API
    reads metadata with PROPFIND instead. The raw answer is requested here to
    pin that property against the service.

    Args:
        probe (Probe): The test probe
        key (str): Key relative to the base URL
        collection (bool): Send the trailing slash of a collection path.
            Defaults to False

    Returns:
        httpx2.Response: The answer of the service

    Raises:
        httpx2.HTTPStatusError: If the answer is not a success status
    """
    return await probe.api._client.request_once(
        'HEAD',
        probe.api.url_for_key(key, collection=collection),
        headers=probe.api._headers(),
        timeout=probe.api._request_timeout(),
    )


class TestPan123WebDavApiReal:
    """The WebDAV operations of Pan123WebDavApi against the real account."""

    @pytest.mark.trio
    async def test_mkcol_creates_existing_returns_201_and_missing_parent_409(self, probe):
        """MKCOL answers 201 for a new and an existing collection, 409 without parent."""
        first = await probe.api.mkcol(probe.key('v1'))
        assert first == 201
        again = await probe.api.mkcol(probe.key('v1'))
        assert again == 201
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.mkcol(probe.key('missing/child'))
        assert caught.value.status == 409

    @pytest.mark.trio
    async def test_propfind_depth_0_and_depth_1(self, probe, make_file):
        """PROPFIND reports size, ETag, time and Date; a missing path answers 404."""
        before = time.time()
        await upload(probe, make_file, 'v1/data.bin', b'payload')
        await upload(probe, make_file, 'v1/deep/b.bin', b'bb')
        result = await probe.api.propfind(probe.key('v1'), 1, collection=True)
        by_href = {entry.href: entry for entry in result.entries}
        expected_dir = probe.api.decoded_path(probe.key('v1'), collection=True).rstrip('/')
        expected_file = probe.api.decoded_path(probe.key('v1/data.bin'))
        assert by_href[expected_dir].collection is True
        assert by_href[expected_dir].size == 0
        assert by_href[expected_dir].etag == ''
        assert probe.api.decoded_path(probe.key('v1/deep'), collection=True).rstrip('/') in by_href
        file_entry = by_href[expected_file]
        assert file_entry.collection is False
        assert file_entry.size == 7
        assert file_entry.etag
        assert file_entry.etag != hashlib.md5(b'payload').hexdigest()
        assert before - 60 <= file_entry.last_modified <= time.time() + 60
        # the clock of the listing comes from the server Date header
        assert abs(result.server_date - time.time()) < 300
        assert 0 <= result.server_date - file_entry.last_modified <= 300
        single = await probe.api.propfind(probe.key('v1/data.bin'), 0)
        assert len(single.entries) == 1
        assert single.entries[0].href == expected_file
        assert single.entries[0].size == 7
        assert single.entries[0].etag == file_entry.etag
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.propfind(probe.key('v1/missing.bin'), 0)
        assert caught.value.status == 404

    @pytest.mark.trio
    async def test_propfind_depth_infinity_reaches_descendants(self, probe, make_file):
        """PROPFIND Depth: infinity returns the deep files of the collection."""
        await upload(probe, make_file, 'v1/deep/more/c.bin', b'deep')
        result = await probe.api.propfind(probe.key('v1'), 'infinity', collection=True)
        hrefs = {entry.href for entry in result.entries}
        assert probe.api.decoded_path(probe.key('v1/deep/more/c.bin')) in hrefs
        assert probe.api.decoded_path(
            probe.key('v1/deep/more'), collection=True).rstrip('/') in hrefs
        assert abs(result.server_date - time.time()) < 300

    @pytest.mark.trio
    async def test_head_is_not_usable_for_file_metadata(self, probe, make_file):
        """HEAD answers a file and a collection with 200 and lacks Last-Modified.

        The API reads metadata with PROPFIND instead: a file HEAD has no
        Last-Modified, its Content-Type is the fixed text/plain of the service,
        and a collection answers 200 as well, so the status cannot tell the two
        apart. A missing key is the only 404.
        """
        data = b'head payload'
        await upload(probe, make_file, 'v1/data.bin', data)
        file_response = await head_request(probe, probe.key('v1/data.bin'))
        assert file_response.status_code == 200
        assert file_response.headers['content-length'] == str(len(data))
        assert file_response.headers.get('etag')
        assert 'last-modified' not in file_response.headers
        assert file_response.headers.get('content-type', '').startswith('text/plain')
        collection_response = await head_request(
            probe, probe.key('v1'), collection=True)
        assert collection_response.status_code == 200
        assert collection_response.headers.get('content-length') == '0'
        with pytest.raises(httpx2.HTTPStatusError) as caught:
            await head_request(probe, probe.key('v1/missing.bin'))
        assert caught.value.response.status_code == 404

    @pytest.mark.trio
    async def test_upload_returns_201_and_digest_is_content_md5(self, probe, make_file):
        """The PUT answers 201; the digest is the MD5 of the stored bytes."""
        data = b'hello real 123pan ' * 128
        status = await upload(probe, make_file, 'v1/data.bin', data)
        assert status == 201
        digest = await probe.api.digest(probe.key('v1/data.bin'))
        assert digest == hashlib.md5(data).hexdigest()
        assert await probe.api.get(probe.key('v1/data.bin')) == data
        entry = (await probe.api.propfind(probe.key('v1/data.bin'), 0)).entries[0]
        assert entry.size == len(data)
        assert entry.etag != digest

    @pytest.mark.trio
    async def test_upload_with_a_wrong_content_md5_is_stored_and_digest_reports_the_actual(
            self, probe, make_file):
        """123pan ignores Content-MD5; the digest of the stored bytes tells the truth."""
        data = b'payload that is uploaded with a wrong digest'
        actual_md5 = hashlib.md5(data).hexdigest()
        status = await upload(probe, make_file, 'v1/bad.bin', data, md5='0' * 32)
        assert status == 201
        assert await probe.api.digest(probe.key('v1/bad.bin')) == actual_md5
        assert actual_md5 != '0' * 32
        assert await probe.api.get(probe.key('v1/bad.bin')) == data

    @pytest.mark.trio
    async def test_upload_empty_and_large_object(self, probe, make_file):
        """A zero byte object and an object over a megabyte are uploaded and digested."""
        assert await upload(probe, make_file, 'empty.bin', b'') == 201
        assert await probe.api.digest(probe.key('empty.bin')) == hashlib.md5(b'').hexdigest()
        assert await probe.api.get(probe.key('empty.bin')) == b''
        data = b'large object ' * (1 << 17)
        assert len(data) > (1 << 20)
        assert await upload(probe, make_file, 'v1/large.pack', data) == 201
        assert await probe.api.digest(probe.key('v1/large.pack')) == hashlib.md5(data).hexdigest()
        entry = (await probe.api.propfind(probe.key('v1/large.pack'), 0)).entries[0]
        assert entry.size == len(data)

    @pytest.mark.trio
    async def test_unicode_space_and_plus_key_and_href_decoding(self, probe, make_file):
        """A key with space, '+' and non-ascii is stored and its href keeps '+'."""
        data = b'unicode key'
        relative = 'v1/中文 目录/a+b.txt'
        await upload(probe, make_file, relative, data)
        assert await probe.api.get(probe.key(relative)) == data
        assert await probe.api.digest(probe.key(relative)) == hashlib.md5(data).hexdigest()
        expected_file = probe.api.decoded_path(probe.key(relative))
        result = await probe.api.propfind(probe.key('v1/中文 目录'), 1, collection=True)
        assert expected_file in {entry.href for entry in result.entries}
        assert '+' in expected_file and ' ' in expected_file

    @pytest.mark.trio
    async def test_overwrite_updates_the_stored_bytes_and_digest(self, probe, make_file):
        """A second PUT over the same key replaces the bytes and the digest."""
        first = await upload(probe, make_file, 'v1/data.bin', b'first')
        second = await upload(probe, make_file, 'v1/data.bin', b'second')
        assert first == second == 201
        assert await probe.api.digest(probe.key('v1/data.bin')) == hashlib.md5(b'second').hexdigest()
        assert await probe.api.get(probe.key('v1/data.bin')) == b'second'

    @pytest.mark.trio
    async def test_missing_key_answers_404_on_digest_and_get(self, probe):
        """A missing object answers 404 to both the digest GET and the body GET."""
        missing = probe.key('v1/missing.bin')
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.digest(missing)
        assert caught.value.status == 404
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.get(missing)
        assert caught.value.status == 404

    @pytest.mark.trio
    async def test_get_of_a_collection_answers_405(self, probe):
        """A collection is not an object: GET answers 405."""
        await probe.ensure_dir('v1')
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.get(probe.key('v1'))
        assert caught.value.status == 405

    @pytest.mark.trio
    async def test_delete_answers_204_missing_answers_404_and_visibility_settles(
            self, probe, make_file):
        """DELETE answers 204; a missing key 404; the removed key settles to 404."""
        await upload(probe, make_file, 'v1/data.bin', b'data')
        status = await probe.api.delete(probe.key('v1/data.bin'))
        assert status == 204
        with pytest.raises(Pan123WebDavError) as caught:
            await probe.api.delete(probe.key('never.bin'))
        assert caught.value.status == 404
        # right after the delete, GET/PROPFIND can still report the key for a
        # moment (measured); wait until both report 404
        deadline = time.time() + 15.0
        while True:
            try:
                await probe.api.digest(probe.key('v1/data.bin'))
                still_digest = True
            except Pan123WebDavError as e:
                still_digest = e.status != 404
            try:
                await probe.api.propfind(probe.key('v1/data.bin'), 0)
                still_listed = True
            except Pan123WebDavError as e:
                still_listed = e.status != 404
            if not still_digest and not still_listed:
                break
            if time.time() >= deadline:
                raise AssertionError(
                    f'deleted key still visible: digest={still_digest} propfind={still_listed}')
            await trio.sleep(0.5)

    @pytest.mark.trio
    async def test_delete_of_a_collection_is_recursive(self, probe, make_file):
        """DELETE of a collection removes every child and leaves the parent."""
        await upload(probe, make_file, 'v1/deep/b.bin', b'b')
        status = await probe.api.delete(probe.key('v1'), collection=True)
        assert status == 204
        deadline = time.time() + 15.0
        while True:
            try:
                await probe.api.propfind(probe.key('v1'), 0, collection=True)
                visible = True
            except Pan123WebDavError as e:
                if e.status != 404:
                    raise
                visible = False
            if not visible:
                break
            if time.time() >= deadline:
                raise AssertionError('the deleted collection is still visible')
            await trio.sleep(0.5)
        # the parent collection of the test is still there
        assert (await probe.api.propfind(probe.folder, 0, collection=True)).entries

    @pytest.mark.trio
    async def test_concurrent_uploads(self, probe, make_file):
        """Four transfers run at once over one client, and all of them arrive."""
        await probe.ensure_dir('v1')
        contents = {index: b'concurrent %d' % index for index in range(4)}
        paths = {
            index: make_file('concurrent-%d.bin' % index, data)
            for index, data in contents.items()
        }

        async def send(index):
            data = contents[index]
            await probe.api.upload(
                probe.key('v1/c%d.bin' % index), paths[index], len(data),
                hashlib.md5(data).hexdigest())

        async with trio.open_nursery() as nursery:
            for index in contents:
                nursery.start_soon(send, index)
        result = await probe.api.propfind(probe.key('v1'), 1, collection=True)
        hrefs = {entry.href for entry in result.entries}
        for index in contents:
            assert probe.api.decoded_path(probe.key('v1/c%d.bin' % index)) in hrefs

    @pytest.mark.trio
    @pytest.mark.parametrize('override', [
        {'password': 'wrong-password-of-the-test'},
        {'username': 'wrong-username-of-the-test'},
    ])
    async def test_a_wrong_credential_is_refused_with_401(self, override):
        """A wrong username or password is refused with 401, naming no credential."""
        api = make_api(**override)
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.propfind('', 0, collection=True)
        finally:
            await api.aclose()
        assert caught.value.status == 401
        for value in override.values():
            assert value not in str(caught.value)

    @pytest.mark.trio
    async def test_a_missing_base_url_is_status_404(self):
        """A BaseUrl that does not exist answers 404."""
        missing = f'{BASE_URL.rstrip("/")}-missing-{secrets.token_hex(4)}'
        api = make_api(base_url=missing)
        try:
            with pytest.raises(Pan123WebDavError) as caught:
                await api.propfind('', 0, collection=True)
        finally:
            await api.aclose()
        assert caught.value.status == 404


async def wait_until_direct(cdn_api, key, data, timeout=30.0):
    """
    Wait until the direct link serves the uploaded bytes.

    A newly written key becomes readable through the direct link after a short
    delay (measured 0.33-0.38 s), while the cache of a key that does not exist
    yet answers 403 with code 1023. Poll until the MD5 matches or fail.

    Args:
        cdn_api (Pan123CdnApi): The direct-link API client
        key (str): Key relative to the direct-link root
        data (bytes): Expected content
        timeout (float): Seconds to keep polling. Defaults to 30.0

    Raises:
        AssertionError: If the direct link never serves the bytes
    """
    expected = hashlib.md5(data).hexdigest()
    max_bytes = max(len(data) + 1, 1)
    deadline = time.time() + timeout
    last = ''
    while True:
        try:
            got = await cdn_api.md5(key, max_bytes)
        except Pan123CdnError as e:
            last = f'{type(e).__name__}: {e}'
        else:
            if got == expected:
                return
            last = f'unexpected digest {got}'
        if time.time() >= deadline:
            raise AssertionError(f'"{key}" is not readable through the direct link: {last}')
        await trio.sleep(0.5)


@pytest.mark.skipif(
    not DIRECT_BASE_URL,
    reason=f'{ENV_PREFIX}_DIRECT_BASE_URL is not set',
)
class TestPan123CdnApiReal:
    """The public direct-link API against the real account."""

    @pytest.mark.trio
    async def test_md5_returns_the_uploaded_digest(self, probe, make_file):
        """The direct link returns the MD5 of the bytes stored through WebDAV."""
        data = b'direct link bytes' * 10
        relative = 'v1/data.bin'
        await upload(probe, make_file, relative, data)
        cdn = make_cdn_api()
        try:
            await wait_until_direct(cdn, probe.key(relative), data)
            digest = await cdn.md5(probe.key(relative), len(data))
            assert digest == hashlib.md5(data).hexdigest()
        finally:
            await cdn.aclose()

    @pytest.mark.trio
    async def test_md5_empty_object_answers_416(self, probe, make_file):
        """A zero-byte object is uploaded but the stable CDN answers 416 for it."""
        relative = 'v1/empty.bin'
        await upload(probe, make_file, relative, b'')
        cdn = make_cdn_api()
        try:
            # a new key is invisible for a moment (403 code 1023); the stable
            # CDN then answers 416 Requested Range Not Satisfiable for zero bytes
            deadline = time.time() + 15.0
            while True:
                try:
                    await cdn.md5(probe.key(relative), 1)
                except Pan123CdnUnavailable as e:
                    if time.time() >= deadline:
                        raise AssertionError(
                            f'the empty object stayed unavailable: {e}') from None
                    await trio.sleep(0.5)
                    continue
                except Pan123CdnError as e:
                    assert e.status == 416
                    assert '416' in str(e)
                    break
                raise AssertionError('the direct link served the zero-byte object')
        finally:
            await cdn.aclose()

    @pytest.mark.trio
    async def test_md5_unicode_space_and_plus_key(self, probe, make_file):
        """A key with space, '+' and non-ascii is hashed through the direct link."""
        data = b'unicode direct link'
        relative = 'v1/中文 目录/a+b.txt'
        await upload(probe, make_file, relative, data)
        cdn = make_cdn_api()
        try:
            await wait_until_direct(cdn, probe.key(relative), data)
            assert await cdn.md5(probe.key(relative), len(data)) == hashlib.md5(data).hexdigest()
        finally:
            await cdn.aclose()

    @pytest.mark.trio
    async def test_missing_key_is_403_with_code_1023(self, probe):
        """A missing key answers 403 code 1023, never a missing-object error."""
        key = probe.key('v1/never-' + secrets.token_hex(4) + '.bin')
        cdn = make_cdn_api()
        try:
            with pytest.raises(Pan123CdnUnavailable) as caught:
                await cdn.md5(key, 1024)
        finally:
            await cdn.aclose()
        assert caught.value.status == 403
        assert caught.value.code == 1023

    @pytest.mark.trio
    async def test_md5_over_max_bytes_is_refused(self, probe, make_file):
        """An object larger than max_bytes fails without hashing its body."""
        data = b'x' * 4096
        relative = 'v1/large.bin'
        await upload(probe, make_file, relative, data)
        cdn = make_cdn_api()
        try:
            await wait_until_direct(cdn, probe.key(relative), data)
            with pytest.raises(Pan123CdnError, match='exceeds the readback limit'):
                await cdn.md5(probe.key(relative), 1024)
        finally:
            await cdn.aclose()
