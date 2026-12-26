"""COS specific upload tests."""
import re

import pytest

from alasio.deploy_dev.pack_server.model import ConfigError
from alasio.deploy_dev.pack_server.publish.channel import STATUS_DRY_RUN, STATUS_OK
from alasio.deploy_dev.pack_server.publish.common import MAX_CONCURRENCY, IncompleteStore, PublishError
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.store import ObjectInfo, ObjectListing
from alasio.logger import logger
from tests.deploy_dev.pack_server.publish.conftest import CHANNEL, make_remote, make_store, prewarm
from tests.deploy_dev.pack_server.publish.helpers import data_of, make_upload, requests_of

pytestmark = [
    pytest.mark.parallel,
]


def normalize_log(text):
    """Normalize the progress numbers and order of a concurrent log."""
    pattern = r'(\b(?:WOULD PUT|WOULD DEL|PUT|SAME|DEL|VARI))\s+\d+/'
    return sorted(re.sub(pattern, r'\1 #/', line) for line in text.splitlines())


def assert_log_complete(capture, expected):
    """Assert the complete log, allowing concurrent ordering and numbering."""
    assert normalize_log(capture.concat()) == normalize_log(expected)


def first_upload_log(warmed=True):
    """Complete log of the first upload of the fixture generation."""
    lines = [
        'INFO | Update publish',
        'INFO |   LIST    1/1              LmeSzinc_Repo_master',
        'INFO | Update listing done',
        'INFO | Update sync',
        'INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack',
        'INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack',
        'INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        'INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)',
        'INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier',
        'INFO |   PUT     5/5      353.00B manifest.json  manifest',
    ]
    if warmed:
        lines.append('INFO | Update warmup done')
    return '\n'.join(lines) + '\n'


def same_upload_log():
    """Complete log of a run that skips every file."""
    return '\n'.join([
        'INFO | Update publish',
        'INFO |   LIST    1/1              LmeSzinc_Repo_master',
        'INFO | Update listing done',
        'INFO | Update warmup done',
        'INFO | Update sync',
        'INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack',
        'INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack',
        'INFO |   SAME    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        'INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)',
        'INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier',
        'INFO |   SAME    5/5      353.00B manifest.json  manifest',
    ]) + '\n'


def changed_upload_log():
    """Complete log of a run that uploads the changed wheel only."""
    return '\n'.join([
        'INFO | Update publish',
        'INFO |   LIST    1/1              LmeSzinc_Repo_master',
        'INFO | Update listing done',
        'INFO | Update warmup done',
        'INFO | Update sync',
        'INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack',
        'INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack',
        'INFO |   PUT     3/5       13.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        'INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 1 to upload (13.00B), 4 unchanged, 0 to retire (0.00B)',
        'INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier',
        'INFO |   SAME    5/5      353.00B manifest.json  manifest',
    ]) + '\n'


class TestCapabilities:
    """A store that cannot prove an object is refused at the object, not guessed."""

    @pytest.mark.trio
    async def test_an_object_of_an_unknown_digest_is_refused(self, workspace, credentials_env,
                                                             monkeypatch):
        """A mirror that cannot prove a stored object fails the run.

        The listing reports the size of the local file and no MD5, and the
        store cannot prove the object: the run fails at the first file instead
        of sending it again on every run.
        """
        inner = make_store(make_remote(), CHANNEL, credentials_env)
        with logger.mock_capture_writer() as capture:
            await make_upload(workspace, inner).run()
        assert_log_complete(capture, first_upload_log())
        original_list = inner.list

        async def list_objects(on_progress=None):
            listing = await original_list()
            objects = {
                key: ObjectInfo(size=info.size, last_modified=info.last_modified)
                for key, info in listing.objects.items()
            }
            return ObjectListing(objects=objects, server_date=listing.server_date)

        monkeypatch.setattr(inner, 'list', list_objects)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(IncompleteStore):
                    await make_upload(workspace, inner).run()
            assert_log_complete(capture, """\
INFO | Update publish
INFO | Update listing done
""")
        finally:
            await inner.aclose()

    @pytest.mark.trio
    async def test_a_write_is_proven_by_a_head_checksum_when_the_etag_is_not_a_digest(
            self, workspace, credentials_env, monkeypatch):
        """A store whose ETag stops being an MD5 has a second kind of proof.

        The answer of the PUT carries no MD5 and the CRC64 of the stored
        object; the store reads one HEAD per written object and compares the
        value with the one the PUT reported — no object is downloaded.
        """
        inner = make_store(make_remote(), CHANNEL, credentials_env)
        original = inner.put

        async def put(relative, file, size, md5, **kwargs):
            found = await original(relative, file, size, md5, **kwargs)
            return ObjectInfo(
                size=found.size, last_modified=found.last_modified,
                checksum=found.checksum)

        monkeypatch.setattr(inner, 'put', put)
        try:
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, inner).run()
            assert_log_complete(capture, """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update warmup done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   VARI    1/5              packrepo/aaaaaaaa/full.pack  the checksum of the stored object
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   VARI    2/5              packrepo/aaaaaaaa/update_00000001.pack  the checksum of the stored object
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO |   VARI    3/5              wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  the checksum of the stored object
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   VARI    4/5              packrepo/latest.pack  the checksum of the stored object
INFO |   PUT     5/5      353.00B manifest.json  manifest
INFO |   VARI    5/5              manifest.json  the checksum of the stored object
""")
        finally:
            await inner.aclose()
        assert result.status == STATUS_OK
        requests = requests_of(credentials_env)
        # one HEAD per written object, the barrier and the contract included
        assert len([key for method, key in requests if method == 'HEAD']) == result.uploaded
        assert data_of(credentials_env, 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl') == (
            b'wheel bytes')

    @pytest.mark.trio
    async def test_a_checksum_that_changed_fails_the_run(self, workspace, credentials_env,
                                                         monkeypatch):
        """The object behind the key is not the one the PUT wrote."""
        inner = make_store(make_remote(), CHANNEL, credentials_env)
        original = inner.put

        async def put(relative, file, size, md5, **kwargs):
            found = await original(relative, file, size, md5, **kwargs)
            return ObjectInfo(
                size=found.size, last_modified=found.last_modified,
                checksum=found.checksum)

        async def head(key, on_progress=None):
            return ObjectInfo(size=1, last_modified=0.0, checksum='0000')

        monkeypatch.setattr(inner, 'put', put)
        monkeypatch.setattr(inner.api, 'head', head)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(PublishError, match='was written but the mirror reports'):
                    await make_upload(workspace, inner).run()
            assert_log_complete(capture, """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update warmup done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
""")
        finally:
            await inner.aclose()


class TestMissingBucket:
    """A remote whose bucket does not exist is a config error, not an empty mirror."""

    @pytest.mark.trio
    async def test_the_run_is_a_config_error(self, workspace, credentials_env):
        """The wrong Bucket or Region stops the pair before anything is written."""
        credentials_env.bucket_missing = True
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            with logger.mock_capture_writer() as capture:
                with pytest.raises(ConfigError) as caught:
                    await make_upload(workspace, store).run()
            assert_log_complete(capture, """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/LmeSzinc_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/LmeSzinc_Repo_master/'
""")
        finally:
            await store.aclose()
        assert 'does not exist' in str(caught.value)
        assert 'Bucket' in str(caught.value)
        assert [r for r in credentials_env.requests if r[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_the_run_stops_at_the_first_config_error(self, workspace, credentials_env,
                                                          config):
        """A publication of a misconfigured remote is refused at once.

        It is not a failed pair: the reason names the bucket, and the run does
        not continue with the next remote, because a retry cannot fix a value
        the operator has to edit.
        """
        credentials_env.bucket_missing = True
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError) as caught:
                await UploadRun(config, client=credentials_env.client()).run()
        assert_log_complete(capture, """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/LmeSzinc_Repo_master/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/LmeSzinc_Repo_master/'
INFO | Update warmup done
""")
        assert 'does not exist' in str(caught.value)


class TestCosNoReadback:
    """A COS bucket with an MD5 ETag costs one PUT per file and no second request."""

    @pytest.mark.trio
    async def test_an_upload_is_one_put_and_no_head(self, workspace, credentials_env):
        """Every written file is proven by its ETag, never by a HEAD or a GET.

        The downlink of the bucket is billed and the uploader runs on one PUT
        per file: the ETag of a single PUT is the MD5, so the answer of the PUT
        is the whole verification. A fallback to a per-object request would
        show up here.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, store).run()
            assert_log_complete(capture, first_upload_log())
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        requests = requests_of(credentials_env)
        assert [key for method, key in requests if method == 'PUT']
        assert [key for method, key in requests if method == 'HEAD'] == []
        # a listing is the only GET of the run, the readback would be another
        reads = [
            key for method, key in requests
            if method == 'GET' and key and not key.startswith('?')
        ]
        assert reads == []

    @pytest.mark.parametrize('concurrency', [1, MAX_CONCURRENCY])
    @pytest.mark.trio
    async def test_publish_never_calls_verify_or_verify_many(
            self, workspace, credentials_env, concurrency):
        """COS decides every key from the listing, never through verify()."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        calls = []

        async def verify(relative, md5, info, on_progress=None):
            calls.append(('verify', relative))
            raise AssertionError(f'verify() must not be called for COS: {relative}')

        async def verify_many(requests, on_progress=None):
            calls.append(('verify_many', [request.relative for request in requests]))
            raise AssertionError('verify_many() must not be called for COS')
            yield  # pragma: no cover

        store.verify = verify
        store.verify_many = verify_many
        try:
            with logger.mock_capture_writer() as capture:
                first = await make_upload(
                    workspace, store, concurrency=concurrency).run()
                dry = await make_upload(
                    workspace, store, concurrency=concurrency).run(dry_run=True)
                second = await make_upload(
                    workspace, store, concurrency=concurrency).run()
                workspace.write('aaaaaaaa', {
                    **workspace.files,
                    'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'changed wheel',
                })
                changed = await make_upload(
                    workspace, store, concurrency=concurrency).run()
        finally:
            await store.aclose()
        assert_log_complete(
            capture,
            first_upload_log() + same_upload_log() + same_upload_log() + changed_upload_log(),
        )
        assert calls == []
        assert first.status == STATUS_OK
        assert first.uploaded == len(workspace.files) + 2
        assert dry.status == STATUS_DRY_RUN
        assert dry.uploaded == 0
        assert dry.skipped == len(workspace.files) + 2
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert changed.status == STATUS_OK
        assert changed.uploaded >= 1
        assert not hasattr(store, 'verify_cdn')
        assert not hasattr(store, 'cdn_api')
        requests = requests_of(credentials_env)
        assert [key for method, key in requests if method == 'HEAD'] == []
        assert [
            key for method, key in requests
            if method == 'GET' and key and not key.startswith('?')
        ] == []


class TestCosListProgress:
    """The COS listing logs a line before every page request."""

    @pytest.mark.trio
    async def test_every_page_is_logged_before_its_request(
            self, workspace, credentials_env):
        """A paginated listing prints LIST lines before each page request."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        store.PAGE_SIZE = 2
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        try:
            await prewarm(local)
            with logger.mock_capture_writer() as capture:
                await make_upload(
                    workspace, store, remote_name='cos-main', concurrency=1, local=local).run()
            assert_log_complete(capture, first_upload_log(warmed=False))
            with logger.mock_capture_writer() as capture:
                result = await make_upload(
                    workspace, store, remote_name='cos-main', concurrency=1, local=local).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert capture.concat() == f"""\
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO |   LIST    2/2              {CHANNEL}
INFO |   LIST    3/3              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   SAME    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)
INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier
INFO |   SAME    5/5      353.00B manifest.json  manifest
"""
