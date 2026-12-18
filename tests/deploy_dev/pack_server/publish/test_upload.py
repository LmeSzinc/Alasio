"""
The uploader, against the fake COS service.

The plan functions are tested on their own (they are pure), the channel on a
workspace of the fake filesystem and a real store over the in-process service,
and the run on a config that names one remote.

The service is the judge of what the uploader wrote: the tests assert the keys
it holds, the bytes of the objects and the order of the requests, not the calls
the uploader made.
"""

import hashlib
import re

import pytest
import trio
import trio.testing

from alasio.base.pretty import pretty_size
from alasio.deploy_dev.pack_server.model import ConfigError, PackRepoConfig, WebDavRemote
from alasio.deploy_dev.pack_server.progress import SIZE_COLUMN
from alasio.deploy_dev.pack_server.publish.channel import (
    COMPARE_SAME, COMPARE_UPLOAD, STATUS_DRY_RUN, STATUS_FAILED, STATUS_OK, STATUS_SKIPPED, ChannelUpload, compare
)
from alasio.deploy_dev.pack_server.publish.common import (
    MANIFEST_KEY, MAX_CONCURRENCY, IncompleteStore, PublishError, PublishRunError
)
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration, UploadItem
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.store import ObjectInfo, ObjectListing, ObjectNotFound
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_write
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BARRIER_KEY, BROKEN_VALUE_CONFIG, CHANNEL, REMOTE, REMOTE_PREFIX, age_objects, make_model, make_remote, make_store,
    prewarm, write_config, write_text_config
)
from tests.deploy_dev.store.pan123webdav.fake_pan123webdav import FakePan123WebDav

# every test drives an in-process store over the fake filesystem: no port, no
# shared directory, nothing outside this process
pytestmark = [
    pytest.mark.parallel,
]

PREFIX = f'{REMOTE_PREFIX}/{CHANNEL}/'


def item(relative, data, md5=None):
    """
    An upload item of a content that is not on the disk.

    Returns:
        UploadItem: The item, its md5 computed from the data
    """
    return UploadItem(
        relative=relative,
        file=f'/never/{relative}',
        size=len(data),
        md5=md5 if md5 is not None else hashlib.md5(data).hexdigest(),
    )


def info(data, md5=None):
    """
    What a mirror reports about an object.

    Returns:
        ObjectInfo: The info, its md5 the md5 of the data by default
    """
    return ObjectInfo(
        size=len(data),
        last_modified=0.0,
        md5=md5 if md5 is not None else hashlib.md5(data).hexdigest(),
    )


def make_upload(generation, store, remote_name='cos-main', concurrency=1, local=None,
                grace=3600):
    """
    A ChannelUpload of the workspace of the test.

    The concurrency is 1 by default so the order of a run is the order of the
    manifest: a test can then assert the requests in the order they are logged.

    Args:
        generation (Generation): The workspace to publish
        store (ObjectStore): The store bound to it
        remote_name (str): Name of the remote. Defaults to 'cos-main'
        concurrency (int): Transfers in flight. Defaults to 1
        local (LocalGeneration): The generation to share with another mirror of
            the same channel. Defaults to None: one of its own
        grace (int): Seconds a replaced generation keeps its grace. Defaults to
            3600, the default of the config

    Returns:
        ChannelUpload: The upload, ready to run
    """
    local = local or LocalGeneration(generation.workspace, generation.latest, concurrency)
    return ChannelUpload(
        local, store, remote_name=remote_name, concurrency=concurrency, grace=grace)


def keys_of(service):
    """
    Returns:
        list[str]: The keys the service holds, sorted
    """
    return sorted(service.objects)


def data_of(service, relative):
    """
    Returns:
        bytes: The bytes the service holds for a key relative to the workspace
    """
    return service.objects[PREFIX + relative].data


def requests_of(service):
    """
    Returns:
        list[tuple]: (method, key) of every request the service served
    """
    listed = []
    for method, path, _headers, _body in service.requests:
        key = path.split('?')[0].lstrip('/')
        if key.startswith(PREFIX):
            key = key[len(PREFIX):]
        else:
            key = ''
        listed.append((method, key))
    return listed


class TestCompare:
    """The one rule that decides whether a file is uploaded."""

    def test_a_key_that_is_not_on_the_mirror_is_written(self):
        """An absent key has nothing to compare, so the file is written."""
        assert compare(item('a.pack', b'x'), None) == COMPARE_UPLOAD

    def test_a_different_size_is_written(self):
        """A different size is a different content, whatever the digest says."""
        data = b'xx'
        remote = ObjectInfo(size=3, last_modified=0.0, md5=hashlib.md5(data).hexdigest())
        assert compare(item('a.pack', data), remote) == COMPARE_UPLOAD

    def test_the_same_digest_is_skipped(self):
        """A digest that equals the MD5 of the file proves it."""
        data = b'content'
        assert compare(item('a.pack', data), info(data)) == COMPARE_SAME

    def test_another_digest_is_written(self):
        """A digest that differs means the file has to be written again."""
        data = b'content'
        remote = info(data, md5=hashlib.md5(b'other').hexdigest())
        assert compare(item('a.pack', data), remote) == COMPARE_UPLOAD

    def test_a_size_without_a_digest_decides_nothing(self):
        """A same size with no digest is not a match: the file is written."""
        data = b'content'
        remote = info(data, md5='')
        assert compare(item('a.pack', data), remote) == COMPARE_UPLOAD


class TestResolve:
    """The evidence ladder: the listing, then store.verify(), then a refusal."""

    def listing(self, monkeypatch, store, objects):
        """Fix the listing of the run, and count the requests it costs."""
        async def list_objects(on_progress=None):
            return ObjectListing(objects=dict(objects), server_date=0.0)

        monkeypatch.setattr(store, 'list', list_objects)

    @pytest.mark.trio
    async def test_a_key_of_the_listing_costs_no_request(self, workspace, credentials_env,
                                                          monkeypatch):
        """An MD5 of the listing decides the file on its own."""
        relative = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        data = workspace.files[relative]
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {relative: info(data)})
        try:
            state = await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert state.md5 == hashlib.md5(data).hexdigest()
        assert requests_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_missing_key_costs_no_request(self, workspace, credentials_env, monkeypatch):
        """The listing is the workspace, so a key it does not hold is written."""
        data = b'wheel bytes'
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {})
        try:
            state = await upload._resolve(item('wheel/a.whl', data))
        finally:
            await store.aclose()
        assert state is None
        assert compare(item('wheel/a.whl', data), state) == COMPARE_UPLOAD
        assert requests_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_different_size_of_the_listing_costs_no_request(
            self, workspace, credentials_env, monkeypatch):
        """A stored object of another size is written without asking again."""
        data = b'wheel bytes'
        relative = 'wheel/a.whl'
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {
            relative: ObjectInfo(size=1, last_modified=0.0)})
        try:
            state = await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert state.md5 == ''
        assert compare(item(relative, data), state) == COMPARE_UPLOAD
        assert requests_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_key_the_listing_cannot_prove_is_verified_by_the_store(
            self, workspace, credentials_env, monkeypatch):
        """A listing without an MD5 is proven by the store, with no HEAD of its own."""
        relative = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        data = workspace.files[relative]
        expected = hashlib.md5(data).hexdigest()
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        listed = ObjectInfo(size=len(data), last_modified=0.0)
        self.listing(monkeypatch, store, {relative: listed})
        calls = []

        async def verify(key, md5, info, on_progress=None):
            calls.append((key, md5, info))
            return True

        monkeypatch.setattr(store, 'verify', verify)
        try:
            state = await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert calls == [(relative, expected, listed)]
        assert state.md5 == expected
        assert compare(item(relative, data), state) == COMPARE_SAME

    @pytest.mark.trio
    async def test_a_key_the_store_proves_different_is_written(
            self, workspace, credentials_env, monkeypatch):
        """A false answer of verify() is a stored object that differs."""
        relative = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        data = workspace.files[relative]
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {
            relative: ObjectInfo(size=len(data), last_modified=0.0)})

        async def verify(key, md5, info, on_progress=None):
            return False

        monkeypatch.setattr(store, 'verify', verify)
        try:
            state = await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert state.md5 == ''
        assert compare(item(relative, data), state) == COMPARE_UPLOAD

    @pytest.mark.trio
    async def test_a_key_that_vanished_after_the_listing_is_written(
            self, workspace, credentials_env, monkeypatch):
        """A verify() that answers 404 is an absent key, not a failure."""
        data = b'wheel bytes'
        relative = 'wheel/a.whl'
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {
            relative: ObjectInfo(size=len(data), last_modified=0.0)})

        async def verify(key, md5, info, on_progress=None):
            raise ObjectNotFound('gone')

        monkeypatch.setattr(store, 'verify', verify)
        try:
            state = await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert state is None
        assert compare(item(relative, data), state) == COMPARE_UPLOAD

    @pytest.mark.trio
    async def test_a_mirror_that_cannot_prove_the_key_is_refused(
            self, workspace, credentials_env, monkeypatch):
        """Same size and no digest at all: the store cannot prove the object."""
        relative = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        data = workspace.files[relative]
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        self.listing(monkeypatch, store, {
            relative: ObjectInfo(size=len(data), last_modified=0.0)})
        try:
            with pytest.raises(IncompleteStore) as caught:
                await upload._resolve(item(relative, data))
        finally:
            await store.aclose()
        assert relative in str(caught.value)


class TestGrace:
    """A channel refuses a retire window that protects nobody."""

    @pytest.mark.parametrize('grace', [0, -1])
    @pytest.mark.trio
    async def test_a_channel_needs_a_positive_grace(self, workspace, credentials_env, grace):
        """A window of zero seconds is not a window: the constructor refuses it.

        The config refuses the value too; this is the same refusal for a caller
        that builds the channel by hand.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            with pytest.raises(ValueError, match='grace must be > 0'):
                ChannelUpload(
                    LocalGeneration(workspace.workspace, workspace.latest), store,
                    remote_name='cos-main', grace=grace)
        finally:
            await store.aclose()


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
        await make_upload(workspace, inner).run()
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
            with pytest.raises(IncompleteStore):
                await make_upload(workspace, inner).run()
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
            result = await make_upload(workspace, inner).run()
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
            with pytest.raises(PublishError, match='was written but the mirror reports'):
                await make_upload(workspace, inner).run()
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
            with pytest.raises(ConfigError) as caught:
                await make_upload(workspace, store).run()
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
        with pytest.raises(ConfigError) as caught:
            await UploadRun(config, client=credentials_env.client()).run()
        assert 'does not exist' in str(caught.value)


class TestGuards:
    """A workspace whose record does not name one complete generation is skipped."""

    @pytest.mark.trio
    async def test_missing_manifest(self, workspace, credentials_env):
        """Without the contract there is nothing to publish."""
        workspace.remove(MANIFEST_KEY)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'manifest.json' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_missing_barrier(self, workspace, credentials_env):
        """Without the barrier the generation is not switched to."""
        workspace.remove(BARRIER_KEY)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'latest.pack' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_version_mismatch(self, workspace, credentials_env):
        """A contract of another generation than the barrier is refused."""
        workspace.write(workspace.version, workspace.files)
        # the contract names the version, the barrier keeps the one on the disk
        stale = workspace.version.encode() + bytes.fromhex(workspace.checksum)
        workspace._write(BARRIER_KEY, b'bbbbbbbb' + stale[8:])
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'latest.pack' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_channel_mismatch(self, workspace, credentials_env):
        """A contract that names another channel is refused."""
        from alasio.deploy_dev.pack_server.manifest import Manifest
        Manifest.build(
            channel='Someone_Else_master',
            version=workspace.version,
            checksum=workspace.checksum,
            files=sorted(workspace.files) + [BARRIER_KEY],
        ).write(workspace.path(MANIFEST_KEY))
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'channel' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_barrier_not_published(self, workspace, credentials_env):
        """A contract that does not name the barrier is refused."""
        from alasio.deploy_dev.pack_server.manifest import Manifest
        Manifest.build(
            channel=CHANNEL,
            version=workspace.version,
            checksum=workspace.checksum,
            files=[relative for relative in workspace.files if relative != BARRIER_KEY],
        ).write(workspace.path(MANIFEST_KEY))
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'not one of the published files' in result.reason

    @pytest.mark.trio
    async def test_manifest_is_not_a_manifest(self, workspace, credentials_env):
        """A contract of another schema, or a broken file, is not a generation."""
        workspace._write(MANIFEST_KEY, b'{"not": "a manifest"}')
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'is not a manifest' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_barrier_is_not_readable(self, workspace, credentials_env):
        """A barrier that is not a version record cannot name a generation."""
        workspace._write(BARRIER_KEY, b'x')
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        # the record cannot read the copy, so the two records are not one
        # generation: the message names both keys
        assert 'are not one generation' in result.reason
        assert BARRIER_KEY in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_manifest_lists_a_file_twice(self, workspace, credentials_env):
        """A contract that names the same key twice is not a keep set."""
        from alasio.deploy_dev.pack_server.manifest import Manifest
        files = sorted(workspace.files) + [BARRIER_KEY]
        Manifest.build(
            channel=CHANNEL,
            version=workspace.version,
            checksum=workspace.checksum,
            files=files + [files[0]],
        ).write(workspace.path(MANIFEST_KEY))
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'twice' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_manifest_lists_itself(self, workspace, credentials_env):
        """The contract is not one of the files it mirrors."""
        from alasio.deploy_dev.pack_server.manifest import Manifest
        Manifest.build(
            channel=CHANNEL,
            version=workspace.version,
            checksum=workspace.checksum,
            files=sorted(workspace.files) + [BARRIER_KEY, MANIFEST_KEY],
        ).write(workspace.path(MANIFEST_KEY))
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'lists itself' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_manifest_lists_an_unusable_path(self, workspace, credentials_env):
        """A key that would leave the workspace stops the whole channel."""
        from alasio.deploy_dev.pack_server.manifest import Manifest
        Manifest.build(
            channel=CHANNEL,
            version=workspace.version,
            checksum=workspace.checksum,
            files=sorted(workspace.files) + [BARRIER_KEY, '../escape.pack'],
        ).write(workspace.path(MANIFEST_KEY))
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'unusable path' in result.reason
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_local_file_missing(self, workspace, credentials_env):
        """A published file that is not on the disk stops the whole channel."""
        workspace.remove('wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl')
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert 'missing on the disk' in result.reason
        # a file that cannot be read stops the run before the barrier switches
        # the version: the mirror keeps serving the generation it already had,
        # and a content file that arrived before the failure is retired later
        assert f'{PREFIX}{BARRIER_KEY}' not in credentials_env.objects
        assert f'{PREFIX}{MANIFEST_KEY}' not in credentials_env.objects

    @pytest.mark.trio
    async def test_a_folder_where_a_file_belongs(self, workspace, credentials_env):
        """A published path that is a folder cannot be read, and is a skip."""
        relative = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        workspace.remove(relative)
        workspace.path(relative).makedirs(exist_ok=True)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert relative in result.reason
        assert f'{PREFIX}{MANIFEST_KEY}' not in credentials_env.objects

    @pytest.mark.trio
    async def test_files_the_manifest_does_not_list_are_not_read(self, workspace,
                                                                 credentials_env):
        """A leftover of the generator is not the concern of the uploader.

        The plan comes from manifest.json, so a stranger is neither uploaded nor
        even opened: the generator owns the folder and removes what it no longer
        serves (repo.py), and a mirror never decides what a workspace holds.
        """
        workspace._write('wheel/leftover-0.1-py3-none-any.whl', b'leftover')
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert not [key for key in keys_of(credentials_env) if 'leftover' in key]


class TestUpload:
    """A generation reaches the mirror whole, in the order of the contract."""

    @pytest.mark.trio
    async def test_first_upload(self, workspace, credentials_env):
        """Every published file and the contract are on the mirror."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        expected = {f'{PREFIX}{relative}' for relative in workspace.files}
        expected.add(f'{PREFIX}{BARRIER_KEY}')
        expected.add(f'{PREFIX}{MANIFEST_KEY}')
        assert set(keys_of(credentials_env)) == expected
        assert data_of(credentials_env, 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl') == (
            b'wheel bytes')
        assert result.uploaded == len(workspace.files) + 2

    @pytest.mark.trio
    async def test_the_contract_reaches_the_mirror_byte_for_byte(self, workspace, credentials_env):
        """manifest.json is mirrored as it is, not re-encoded on the way.

        The contract of the mirror is the file a client reads, so the bytes
        matter: a store that normalized, reordered or reserialized it would
        serve a document that is not the one the generator wrote.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert data_of(credentials_env, MANIFEST_KEY) == (
            workspace.path(MANIFEST_KEY).atomic_read_bytes())
        assert data_of(credentials_env, BARRIER_KEY) == (
            workspace.latest.file.atomic_read_bytes())

    @pytest.mark.trio
    async def test_second_upload_writes_nothing(self, workspace, credentials_env):
        """A generation that is entirely on the mirror costs no PUT at all."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == 0
        assert [request for request in credentials_env.requests[before:] if request[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_changed_file_is_the_only_put(self, workspace, credentials_env):
        """Editing one file of the generation uploads that file only."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write(workspace.version, {
                **workspace.files,
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'other wheel',
            })
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        puts = [key for method, key in requests_of(credentials_env)[before:] if method == 'PUT']
        assert result.uploaded == 1
        assert puts == ['wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl']
        assert data_of(credentials_env, 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl') == (
            b'other wheel')

    @pytest.mark.trio
    async def test_the_order_content_barrier_manifest(self, workspace, credentials_env):
        """The barrier is written after the content, the contract after the barrier."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        keys = [key for method, key in requests_of(credentials_env) if method == 'PUT']
        assert keys[-2:] == [BARRIER_KEY, MANIFEST_KEY]
        assert set(keys[:-2]) == set(workspace.files) - {BARRIER_KEY}

    @pytest.mark.trio
    async def test_new_generation(self, workspace, credentials_env):
        """The content of the new version, its barrier and its contract are written."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert data_of(credentials_env, 'packrepo/bbbbbbbb/full.pack') == b'full pack of bbbbbbbb'
        # the previous generation is still on the mirror: it is retired once its
        # barrier has been live for the grace
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in keys_of(credentials_env)

    @pytest.mark.trio
    async def test_headers_per_path(self, workspace, credentials_env):
        """The content type is decided per suffix, and no cache policy is set."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        manifest = credentials_env.objects[f'{PREFIX}{MANIFEST_KEY}']
        assert manifest.content_type == 'application/json; charset=utf-8'
        barrier = credentials_env.objects[f'{PREFIX}{BARRIER_KEY}']
        assert barrier.content_type == 'application/octet-stream'
        pack = credentials_env.objects[f'{PREFIX}packrepo/aaaaaaaa/full.pack']
        assert pack.content_type == 'application/octet-stream'
        # the uploader stores the object as it is: what a CDN caches is the
        # concern of the mirror, and the flow never reads a cache header back
        assert manifest.cache_control is None
        assert barrier.cache_control is None
        assert pack.cache_control is None


class TestDryRun:
    """A dry run computes the plan and writes nothing."""

    @pytest.mark.trio
    async def test_nothing_is_written(self, workspace, credentials_env):
        """The mirror is still empty and nothing is written locally."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run(dry_run=True)
        finally:
            await store.aclose()
        assert result.status == STATUS_DRY_RUN
        assert result.uploaded == len(workspace.files) + 2
        assert keys_of(credentials_env) == []
        assert [method for method, _key in requests_of(credentials_env) if method == 'PUT'] == []


class TestNoLocalState:
    """The mirror is the only record of what was uploaded."""

    @pytest.mark.trio
    async def test_nothing_is_written_to_the_run_directory(self, workspace, credentials_env,
                                                          run_dir):
        """A successful run leaves no file of its own behind."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert not PathStr.new(run_dir).joinpath('publish').exists()

    @pytest.mark.trio
    async def test_a_second_run_needs_no_record(self, workspace, credentials_env):
        """A run directory that never published the generation still skips everything.

        This is the machine that did not do the previous upload: the decision is
        taken from the mirror alone.
        """
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.uploaded == 0
        assert [r for r in credentials_env.requests[before:] if r[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_the_snapshot_is_one_listing(self, workspace, credentials_env):
        """The state of the whole workspace is one LIST, not one HEAD per key."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            before = len(credentials_env.requests)
            await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        requests = credentials_env.requests[before:]
        listing = [r for r in requests if r[0] == 'GET' and 'list-type=2' in r[1]]
        assert len(listing) == 1, requests
        assert [r for r in requests if r[0] == 'HEAD'] == []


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
            result = await make_upload(workspace, store).run()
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


class TestProgress:
    """A run logs one numbered line per entry, so it reads as a progress bar.

    The upload of these tests runs one entry at a time, so the log of a run is
    compared whole: the content follows the order of the manifest, the summary
    lands once every content file settled, and the barrier and the contract
    close the report. A line that changes, moves or disappears fails the test.
    """

    @pytest.mark.trio
    async def test_the_log_of_a_first_upload(self, workspace, credentials_env):
        """Every entry, in the order of the manifest, numbered to the total."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        try:
            await prewarm(upload.local)
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        manifest_size = len(workspace.path(MANIFEST_KEY).atomic_read_bytes())
        assert result.uploaded == 5
        assert upload.total == 5
        assert capture.concat() == f"""\
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   PUT     5/5    {pretty_size(manifest_size).rjust(SIZE_COLUMN)} manifest.json  manifest
"""

    @pytest.mark.trio
    async def test_the_log_of_a_second_upload(self, workspace, credentials_env):
        """A generation that is already there is one line per entry, no request."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        try:
            await prewarm(upload.local)
            await upload.run()
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        manifest_size = len(workspace.path(MANIFEST_KEY).atomic_read_bytes())
        assert result.uploaded == 0
        assert upload.total == 5
        assert capture.concat() == f"""\
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   SAME    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)
INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier
INFO |   SAME    5/5    {pretty_size(manifest_size).rjust(SIZE_COLUMN)} manifest.json  manifest
"""

    @pytest.mark.trio
    async def test_the_log_of_a_dry_run(self, workspace, credentials_env):
        """The decisions of an empty mirror, one line per entry, no request."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = make_upload(workspace, store)
        try:
            await prewarm(upload.local)
            with logger.mock_capture_writer() as capture:
                result = await upload.run(dry_run=True)
        finally:
            await store.aclose()
        manifest_size = len(workspace.path(MANIFEST_KEY).atomic_read_bytes())
        assert result.status == STATUS_DRY_RUN
        assert upload.total == 5
        assert capture.concat() == f"""\
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   WOULD PUT    1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   WOULD PUT    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   WOULD PUT    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   WOULD PUT    4/5       28.00B packrepo/latest.pack  barrier
INFO |   WOULD PUT    5/5    {pretty_size(manifest_size).rjust(SIZE_COLUMN)} manifest.json  manifest
"""
        assert [r for r in credentials_env.requests if r[0] == 'PUT'] == []


class TestRetire:
    """The generations the mirror no longer serves go, once their window is over."""

    @pytest.mark.trio
    async def test_the_old_generation_is_retired(self, workspace, credentials_env):
        """A run whose barrier is already in place retires the files it replaced."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            # the run that switches the version leaves the retirement to the next one
            switched = await make_upload(workspace, store).run()
            assert switched.deleted == 0
            age_objects(credentials_env, 3600 + 1)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 2
        # the deletes are a section of the log of their own, after the upload
        lines = capture.concat().splitlines()
        headers = [index for index, line in enumerate(lines)
                   if 'CLEANUP LMESZINC_REPO_MASTER' in line]
        deletes = [index for index, line in enumerate(lines) if ' DEL ' in line]
        assert headers and headers[0] < deletes[0]
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_the_switch_leaves_the_generation_it_replaced_alone(
            self, workspace, credentials_env):
        """A run that switches the version retires nothing: its grace starts now.

        The keys of the replaced generation stopped being current when this run
        wrote the barrier, so a client that read the previous barrier still has
        the grace to finish its update. The next run, which finds the barrier in
        place for the grace, retires them.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            age_objects(credentials_env, 3600 + 1)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            switched = await make_upload(workspace, store).run()
            assert switched.deleted == 0
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects

            # the barrier this run wrote has been in place for the grace: the
            # next run retires what it replaced
            age_objects(credentials_env, 3600 + 1)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 3
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' in credentials_env.objects
        # the wheel is not served by the new generation either: it goes too
        assert f'{PREFIX}wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl' \
            not in credentials_env.objects

    @pytest.mark.trio
    async def test_a_young_contract_retires_nothing(self, workspace, credentials_env):
        """A generation that stopped being current less than the grace ago stays.

        The run that switches the version replaces a generation that is still
        inside the window of the clients that read it, and the run after it finds
        a contract younger than the grace: neither may retire anything.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            await make_upload(workspace, store).run()
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.deleted == 0
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_the_generation_being_replaced_is_kept_however_old_it_is(
            self, workspace, credentials_env):
        """A generation that served for a week still belongs to the clients reading it.

        The packs of a generation are written before the barrier that makes them
        current, so a channel that publishes once a week hands the switching run
        objects older than any window the tool could pick. Their generation stops
        being served with this run, not a week ago: the contract of the mirror is
        the clock, and the files it names stay whatever their own age says.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            # every object of the mirror is far older than the grace
            age_objects(credentials_env, 86400 * 7)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            switched = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert switched.status == STATUS_OK
        assert switched.deleted == 0
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_a_switching_run_retires_what_both_contracts_dropped(
            self, workspace, credentials_env):
        """The generation the mirror served stays, the ones before it go.

        A channel that publishes slower than the grace runs this way only: the
        contract of the listing is older than the grace, so every generation it
        does not name is out of its window, while the one it does name is only
        now being replaced and keeps the grace of this run.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            age_objects(credentials_env, 3600 + 1)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            assert (await make_upload(workspace, store).run()).deleted == 0

            age_objects(credentials_env, 3600 + 1)
            workspace.write('cccccccc', {
                'packrepo/cccccccc/full.pack': b'full pack of cccccccc',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 2
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' not in credentials_env.objects
        # the generation the contract of the mirror named is kept
        assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' in credentials_env.objects
        assert f'{PREFIX}packrepo/cccccccc/full.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_the_generations_of_a_burst_accumulate_and_drain(
            self, workspace, credentials_env):
        """Releases faster than the grace pile up, and one round retires them all.

        Every run replaces a generation that is still inside the window of the
        one before it, so none of them may go yet. The run that finds a contract
        older than the grace retires all of them at once, which is what keeps a
        channel that published in a burst from growing for good.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            for version in ('bbbbbbbb', 'cccccccc'):
                workspace.write(version, {
                    f'packrepo/{version}/full.pack': f'full pack of {version}'.encode(),
                    'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
                })
                assert (await make_upload(workspace, store).run()).deleted == 0

            # the three generations are on the mirror, and the contract of the
            # last one has been in place for the grace
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
            assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' in credentials_env.objects
            age_objects(credentials_env, 3600 + 1)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 3
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' not in credentials_env.objects
        assert f'{PREFIX}packrepo/cccccccc/full.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_a_mirror_mid_switch_is_left_alone(self, workspace, credentials_env):
        """A barrier no contract names serves a generation nobody can list.

        A run that switched the barrier and failed before it wrote the contract
        leaves the mirror serving a generation whose file list is not on it. The
        next run publishes both records again, but its listing is still that
        state: nothing may be deleted from a generation whose files are unknown.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            # a newer barrier than the contract beside it: the switch of a run
            # that never published its contract
            credentials_env.objects[f'{PREFIX}{BARRIER_KEY}'].last_modified = 1.0
            credentials_env.objects[f'{PREFIX}{MANIFEST_KEY}'].last_modified = 0.0
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 0
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects

    @pytest.mark.trio
    async def test_a_steady_run_reads_no_contract(self, workspace, credentials_env):
        """A run that publishes nothing costs no request for the previous one.

        The listing already proves the contract of the mirror is the contract of
        this run: same ETag, so the same files, and the generation before it is
        the only one to retire.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            age_objects(credentials_env, 3600 + 1)
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert [request for request in requests_of(credentials_env)[before:]
                if request == ('GET', MANIFEST_KEY)] == []

    @pytest.mark.trio
    async def test_a_new_generation_reads_the_contract_once(
            self, workspace, credentials_env):
        """The previous generation is read once, before anything is written.

        The read has to come before the first PUT: the contract that names the
        generation being replaced is the one the mirror holds now, and this run
        overwrites it at the end.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        requests = requests_of(credentials_env)[before:]
        reads = [index for index, request in enumerate(requests)
                 if request == ('GET', MANIFEST_KEY)]
        puts = [index for index, request in enumerate(requests) if request[0] == 'PUT']
        assert len(reads) == 1
        assert reads[0] < puts[0]

    @pytest.mark.trio
    async def test_a_first_publication_reads_no_contract(self, workspace, credentials_env):
        """An empty mirror has no previous generation to read or to keep."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 0
        assert [request for request in requests_of(credentials_env)
                if request == ('GET', MANIFEST_KEY)] == []

    @pytest.mark.trio
    async def test_a_failed_delete_is_not_counted_as_freed(self, workspace, credentials_env):
        """One key of the plan fails, the other goes: the result is the survivor.

        The two leftovers differ in size, so a result that counts the plan
        instead of the deletes is visible in both the count and the bytes.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            await make_upload(workspace, store).run()
            age_objects(credentials_env, 3600 + 1)
            credentials_env.fail_delete_keys = {f'{PREFIX}packrepo/aaaaaaaa/full.pack'}
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.deleted == 1
        assert result.deleted_size == len(b'update pack')
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
        assert f'{PREFIX}packrepo/aaaaaaaa/update_00000001.pack' not in credentials_env.objects

    @pytest.mark.trio
    async def test_a_dry_run_reports_the_retire(self, workspace, credentials_env):
        """A dry run prints the keys it would delete and deletes nothing."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, store).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            await make_upload(workspace, store).run()
            age_objects(credentials_env, 3600 + 1)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, store).run(dry_run=True)
        finally:
            await store.aclose()
        assert result.status == STATUS_DRY_RUN
        assert result.deleted == 2
        text = capture.concat()
        # the deletes are a section of their own, under the channel they are of
        header = ' CLEANUP LMESZINC_REPO_MASTER '.center(100, '-')
        assert header in text
        assert 'WOULD DEL    5/6       21.00B packrepo/aaaaaaaa/full.pack' in text
        assert 'WOULD DEL    6/6       11.00B packrepo/aaaaaaaa/update_00000001.pack' in text
        assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects


class TestStoreFailure:
    """A store that cannot serve a request fails the pair instead of raising."""

    @pytest.mark.trio
    async def test_a_failed_put_fails_the_pair(self, workspace, credentials_env):
        """A 500 on a content PUT is a result the caller collects, not an exception.

        The run is serial, so the failure reaches the channel as the CosError
        itself: no nursery wraps it on the way.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        # the listing of the workspace succeeds, the first content file does not
        credentials_env.fail_put_keys = {f'{PREFIX}packrepo/aaaaaaaa/full.pack'}
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_FAILED
        assert 'CosError' in result.reason
        assert '500' in result.reason

    @pytest.mark.trio
    async def test_a_failed_put_of_a_concurrent_run(self, workspace, credentials_env):
        """A nursery wraps the failure of a concurrent PUT, and the pair still fails."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        credentials_env.fail_put_keys = {f'{PREFIX}packrepo/aaaaaaaa/full.pack'}
        try:
            result = await make_upload(workspace, store, concurrency=4).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_FAILED
        assert 'CosError' in result.reason

    @pytest.mark.trio
    async def test_a_failed_run_writes_neither_the_barrier_nor_the_contract(
            self, workspace, credentials_env):
        """A mirror that failed halfway keeps serving the previous generation."""
        store = make_store(make_remote(), CHANNEL, credentials_env)
        credentials_env.fail_put_keys = {f'{PREFIX}packrepo/aaaaaaaa/full.pack'}
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_FAILED
        assert f'{PREFIX}{BARRIER_KEY}' not in credentials_env.objects
        assert f'{PREFIX}{MANIFEST_KEY}' not in credentials_env.objects


class TestVerify:
    """A write that does not land as it was sent is a failure, not a warning."""

    @pytest.mark.trio
    async def test_a_wrong_md5_fails_the_run(self, workspace, credentials_env, monkeypatch):
        """The mirror reports an object that is not the bytes that were sent."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        original = store.put

        async def lying_put(relative, file, size, md5, **kwargs):
            await original(relative, file, size, md5, **kwargs)
            return ObjectInfo(size=size, last_modified=0.0, md5='0' * 32)

        monkeypatch.setattr(store, 'put', lying_put)
        try:
            with pytest.raises(PublishError) as caught:
                await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert 'was written but the mirror reports' in str(caught.value)


class TestResume:
    """A run that failed halfway is completed by the next one."""

    @pytest.mark.trio
    async def test_the_files_that_landed_are_not_written_again(self, workspace, credentials_env):
        """The next run writes only what the failed one did not.

        The first run fails on the second content file: the first one is on
        the mirror with its digest, the barrier and the contract are not. The
        second run finds the first file by its ETag and writes the rest, so a
        failure costs one transfer, not a whole generation.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        second = 'packrepo/aaaaaaaa/update_00000001.pack'
        credentials_env.fail_put_keys = {f'{PREFIX}{second}'}
        try:
            failed = await make_upload(workspace, store).run()
            assert failed.status == STATUS_FAILED
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
            assert f'{PREFIX}{BARRIER_KEY}' not in credentials_env.objects
            assert f'{PREFIX}{MANIFEST_KEY}' not in credentials_env.objects
            credentials_env.fail_put_keys = set()
            before = len(credentials_env.requests)
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        puts = [key for method, key in requests_of(credentials_env)[before:] if method == 'PUT']
        assert result.status == STATUS_OK
        assert 'packrepo/aaaaaaaa/full.pack' not in puts
        assert second in puts
        assert f'{PREFIX}{BARRIER_KEY}' in credentials_env.objects
        assert f'{PREFIX}{MANIFEST_KEY}' in credentials_env.objects


class TestRecord:
    """The record of a generation is read once, and a failure is not a value."""

    @pytest.mark.trio
    async def test_a_failed_record_is_read_again(self, workspace, credentials_env):
        """A skipped run does not pin the failure to the generation object.

        The record is cached for every mirror of a channel; a failure is not
        cached with it, or a workspace that was still being written at the
        first attempt would be refused by every later mirror sharing the same
        `LocalGeneration`.
        """
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        workspace.remove(MANIFEST_KEY)
        try:
            first = await make_upload(workspace, store, local=local).run()
            assert first.status == STATUS_SKIPPED
            workspace.write(workspace.version, workspace.files)
            second = await make_upload(workspace, store, local=local).run()
        finally:
            await store.aclose()
        assert second.status == STATUS_OK
        assert f'{PREFIX}{MANIFEST_KEY}' in credentials_env.objects


class TestRun:
    """The run of a repo config, against the fake service."""

    @pytest.mark.trio
    async def test_one_repo_one_remote(self, workspace, credentials_env, config):
        """The workspace of the config is published to the remote it names."""
        run = UploadRun(config, client=credentials_env.client())
        results = await run.run()
        assert [result.status for result in results] == [STATUS_OK]
        assert results[0].channel == CHANNEL
        assert results[0].remote == REMOTE

    @pytest.mark.trio
    async def test_a_failing_remote_does_not_stop_the_other(self, workspace, credentials_env,
                                                            run_dir):
        """One remote that fails at a request is reported, the other is published.

        A failure of a request is not a configuration error: a later run may not
        see it, so the run continues with the next remote and reports the pair
        at the end.
        """
        remote = make_remote()
        config = write_config(
            run_dir, make_model(remotes={REMOTE: remote, 'backup': make_remote()}))
        # the first remote the run reaches answers one request with a 500
        credentials_env.fail_next_requests = 1
        run = UploadRun(config, client=credentials_env.client())
        with pytest.raises(PublishRunError) as caught:
            await run.run()
        assert [pair[1] for pair in caught.value.failed] == [REMOTE]
        # the other remote was published before the run reported the failure
        assert keys_of(credentials_env)

    @pytest.mark.trio
    async def test_a_bad_prefix_stops_the_run(self, run_dir, credentials_env):
        """A remote with a prefix the store cannot use is a config error.

        It is not a failed pair: the operator has to edit the value, so the run
        stops at once and the next remote is not touched.
        """
        config = write_config(
            run_dir, make_model({REMOTE: make_remote(Prefix='pack//x')}))
        with pytest.raises(ConfigError, match='Prefix'):
            await UploadRun(config, client=credentials_env.client()).run()
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_an_empty_remote_list_means_every_remote(self, workspace, credentials_env, run_dir):
        """`remotes=[]` is not "no remote": the run publishes to all of them.

        The filter follows the convention of the rest of the tool: an empty
        selection is an unset one. A run that meant "nothing" would report
        success after publishing nowhere.
        """
        config = write_config(
            run_dir, make_model(remotes={REMOTE: make_remote(), 'backup': make_remote()}))
        results = await UploadRun(config, client=credentials_env.client()).run(remotes=[])
        assert [result.remote for result in results] == [REMOTE, 'backup']
        assert [result.status for result in results] == [STATUS_OK, STATUS_OK]

    @pytest.mark.trio
    async def test_remotes_are_published_in_the_config_order(
            self, workspace, credentials_env, run_dir):
        """The remotes are published in the order the Publish map names them, not sorted."""
        config = write_config(
            run_dir, make_model(remotes={'zeta': make_remote(), 'alpha': make_remote()}))
        assert list(config.data.Publish) == ['zeta', 'alpha']
        results = await UploadRun(config, client=credentials_env.client()).run()
        assert [result.remote for result in results] == ['zeta', 'alpha']
        assert [result.status for result in results] == [STATUS_OK, STATUS_OK]

    @pytest.mark.trio
    async def test_a_subset_of_the_remotes(self, workspace, credentials_env, run_dir):
        """A non-empty selection publishes to exactly those remotes."""
        config = write_config(
            run_dir, make_model(remotes={REMOTE: make_remote(), 'backup': make_remote()}))
        results = await UploadRun(config, client=credentials_env.client()).run(remotes=['backup'])
        assert [result.remote for result in results] == ['backup']
        assert results[0].status == STATUS_OK

    @pytest.mark.trio
    async def test_a_remote_filter(self, workspace, credentials_env, config):
        """A remote the run is asked for and the config does not name is an error."""
        run = UploadRun(config, client=credentials_env.client())
        with pytest.raises(ConfigError):
            await run.run(remotes=['no-such-remote'])

    @pytest.mark.trio
    async def test_a_repo_that_publishes_nowhere(self, workspace, credentials_env, run_dir):
        """An empty Remotes map is a run that does nothing, not a failure."""
        config = write_config(run_dir, make_model(remotes={}))
        results = await UploadRun(config, client=credentials_env.client()).run()
        assert results == []
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_config_with_a_bad_value_is_refused(self, workspace, credentials_env, run_dir):
        """A value the reader refused stops the run instead of publishing elsewhere.

        YamlConfig falls back to the default of a value that fails validation,
        so a run that trusted the result would publish with a value nobody
        wrote: the file is refused before any request.
        """
        config = write_text_config(run_dir, BROKEN_VALUE_CONFIG)
        config = PackRepoConfig(config.name)
        with pytest.raises(ConfigError, match='Concurrency'):
            await UploadRun(config, client=credentials_env.client()).run()
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_grace_of_zero_stops_the_run(self, workspace, credentials_env, run_dir):
        """The bound of a remote field is enforced by the model, before any request.

        The reader falls back to the default and records why; the run refuses
        the file instead of publishing with a grace nobody wrote.
        """
        config = write_config(run_dir, make_model({REMOTE: make_remote(GraceSeconds=0)}))
        with pytest.raises(ConfigError, match='GraceSeconds'):
            await UploadRun(config, client=credentials_env.client()).run()
        assert keys_of(credentials_env) == []


class TestRemotePrefix:
    """Where a workspace lands in the bucket.

    The uploader never builds a physical path: it names the files of the
    workspace, and the store joins its prefix to them (see _object_key). The
    prefix is built once, from the Prefix of the remote and the workspace name,
    which is why a change of the default does not touch the flow and why these
    tests check the keys the service actually holds instead of the store field.
    """

    @pytest.mark.trio
    async def test_the_prefix_keeps_the_layout_of_the_run_directory(
            self, workspace, credentials_env):
        """Under pack/, a key of the mirror is the path the local server serves.

        The run directory serves {run}/pack as /pack, so a bucket that mirrors
        the layout lets the same path name the file on both sides.
        """
        store = make_store(make_remote(Prefix='pack'), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert keys_of(credentials_env) == [
            f'pack/{CHANNEL}/{MANIFEST_KEY}',
            f'pack/{CHANNEL}/packrepo/aaaaaaaa/full.pack',
            f'pack/{CHANNEL}/packrepo/aaaaaaaa/update_00000001.pack',
            f'pack/{CHANNEL}/{BARRIER_KEY}',
            f'pack/{CHANNEL}/wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]

    @pytest.mark.trio
    async def test_an_empty_prefix_puts_the_workspace_at_the_root(
            self, workspace, credentials_env):
        """An empty Prefix makes the workspace the first segment of the key."""
        store = make_store(make_remote(Prefix=''), CHANNEL, credentials_env)
        try:
            result = await make_upload(workspace, store).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert keys_of(credentials_env) == [
            f'{CHANNEL}/{MANIFEST_KEY}',
            f'{CHANNEL}/packrepo/aaaaaaaa/full.pack',
            f'{CHANNEL}/packrepo/aaaaaaaa/update_00000001.pack',
            f'{CHANNEL}/{BARRIER_KEY}',
            f'{CHANNEL}/wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]
        assert not [key for key in credentials_env.objects if key.startswith('pack/')]


@pytest.fixture
async def fake_pan123():
    """
    A fake 123pan service for the business tests of this module.

    Yields:
        FakePan123WebDav: The service, its clients are closed when the test ends
    """
    service = FakePan123WebDav()
    try:
        yield service
    finally:
        await service.aclose()


def pan123_direct_keys(fake_pan123):
    """
    Relative keys of the direct-link requests of a fake 123pan service.

    Args:
        fake_pan123 (FakePan123WebDav): The service

    Returns:
        list[str]: Workspace-relative keys, in request order
    """
    keys = []
    prefix = CHANNEL + '/'
    for _method, path, _headers, _body in fake_pan123.requests:
        if not path.startswith(fake_pan123.direct_base_path + '/'):
            continue
        relative = path[len(fake_pan123.direct_base_path) + 1:].split('?')[0]
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
        keys.append(relative)
    return keys


def spy_verify_many(store):
    """
    Record the candidate keys passed to store.verify_many().

    Args:
        store (Pan123WebDavStore): The store to wrap

    Returns:
        list: One list of relative keys per verify_many() call
    """
    calls = []
    original = store.verify_many

    async def spy(requests, on_progress=None):
        calls.append([request.relative for request in requests])
        inner = original(requests, on_progress=on_progress)
        try:
            async for result in inner:
                yield result
        finally:
            await inner.aclose()

    store.verify_many = spy
    return calls


class TestPan123ListProgress:
    """The listing walk of 123pan logs a line as each collection is requested."""

    @pytest.mark.trio
    async def test_every_collection_is_logged_before_its_request(
            self, workspace, fake_pan123):
        """The listing lines are static: sorted collections with consecutive numbers."""
        store = fake_pan123.store(prefix=CHANNEL, concurrency=1)
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        try:
            await prewarm(local)
            await make_upload(
                workspace, store, remote_name='pan123', concurrency=1, local=local).run()
            with logger.mock_capture_writer() as capture:
                result = await make_upload(
                    workspace, store, remote_name='pan123', concurrency=1, local=local).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert capture.concat() == f"""\
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO |   LIST    2/3              packrepo
INFO |   LIST    3/4              wheel
INFO |   LIST    4/5              packrepo/aaaaaaaa
INFO |   LIST    5/5              wheel/msgspec
INFO |   LIST    6/6              wheel/msgspec/0.22.0
INFO | Update listing done
INFO |   VARI                     packrepo/latest.pack  the stored object
INFO |   VARI                     manifest.json  the stored object
INFO | Update sync
INFO |   VARI    1/5              packrepo/aaaaaaaa/full.pack  the stored object
INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   VARI    2/5              packrepo/aaaaaaaa/update_00000001.pack  the stored object
INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   VARI    3/5              wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  the stored object
INFO |   SAME    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [pan123] {CHANNEL}: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)
INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier
INFO |   SAME    5/5      353.00B manifest.json  manifest
"""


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
            await make_upload(
                workspace, store, remote_name='cos-main', concurrency=1, local=local).run()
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


class TestConcurrentSync:
    """The concurrent _sync() path: one verify_many() batch and immediate writes."""

    @pytest.mark.trio
    async def test_candidates_are_submitted_once(self, workspace, fake_pan123):
        """Concurrent mode groups all listing-only candidates into one batch."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            first = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
            assert first.status == STATUS_OK
            assert first.uploaded == len(workspace.files) + 2
            assert pan123_direct_keys(fake_pan123) == []

            calls = spy_verify_many(store)
            before = len(fake_pan123.requests)
            second = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
        finally:
            await store.aclose()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert calls == [[
            'packrepo/aaaaaaaa/full.pack',
            'packrepo/aaaaaaaa/update_00000001.pack',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]]
        # all five WebDAV slots are free for the three candidates: the whole
        # batch is proven through the 302 digest, the direct link is never asked
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])
        second_requests = fake_pan123.requests[before:]
        assert not [request for request in second_requests if request[0] == 'PUT']

    @pytest.mark.trio
    async def test_write_proof_never_uses_the_direct_link(self, workspace, fake_pan123):
        """A full publish proves its writes through the WebDAV 302 only."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            result = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == len(workspace.files) + 2
        assert pan123_direct_keys(fake_pan123) == []
        assert set(fake_pan123.files) == {
            f'{CHANNEL}/{relative}'
            for relative in list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY]
        }

    @pytest.mark.trio
    async def test_absent_and_resized_keys_use_the_listing_driven_path(
            self, workspace, fake_pan123):
        """An absent key uploads; a resized key is written without a proof."""
        wheel = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        resized = 'packrepo/aaaaaaaa/full.pack'
        missing = 'packrepo/aaaaaaaa/update_00000001.pack'
        fake_pan123.store_file(f'{CHANNEL}/{wheel}', workspace.files[wheel])
        fake_pan123.store_file(f'{CHANNEL}/{resized}', b'stale size differs')
        store = fake_pan123.store(prefix=CHANNEL)
        calls = spy_verify_many(store)
        try:
            result = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        # the resized key is decided on the local side: its local size differs
        # from the listing, compare() writes it whatever a proof answers, so
        # only the wheel is passed to verify_many()
        assert calls == [[wheel]]
        assert result.uploaded == 4
        assert result.skipped == 1
        assert fake_pan123.file(f'{CHANNEL}/{missing}').data == workspace.files[missing]
        assert fake_pan123.file(f'{CHANNEL}/{resized}').data == workspace.files[resized]
        assert fake_pan123.file(f'{CHANNEL}/{wheel}').data == workspace.files[wheel]
        # the wheel proof and every write proof go through the 302 digest, the
        # resized key has no proof request at all, the direct link is never asked
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123)) == sorted([
            resized, wheel, missing, BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_same_entries_follow_the_log_order_when_proofs_finish_out_of_order(
            self, workspace, fake_pan123):
        """Proof results claim entries when their SAME lines are written."""
        store = fake_pan123.store(
            prefix=CHANNEL, concurrency={'get': 1, 'default': 8})
        try:
            first = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
            assert first.status == STATUS_OK
            assert first.uploaded == len(workspace.files) + 2
            full = 'packrepo/aaaaaaaa/full.pack'
            gate = trio.Event()
            fake_pan123.get_gate = gate
            fake_pan123.get_gate_keys = {f'{CHANNEL}/{full}'}
            runs = []

            async def run():
                runs.append(await make_upload(
                    workspace, store, remote_name='pan123',
                    concurrency=MAX_CONCURRENCY).run())

            with logger.mock_capture_writer() as capture:
                with trio.fail_after(5):
                    async with trio.open_nursery() as nursery:
                        nursery.start_soon(run)
                        while len(re.findall(
                                r'\bSAME\s+\d+/5\b', capture.concat())) < 2:
                            await trio.sleep(0)
                        early = re.findall(
                            r'SAME\s+(\d+)/5\s+\S+\s+(\S+)', capture.concat())
                        assert [number for number, _key in early] == ['1', '2']
                        assert full not in [key for _number, key in early]
                        gate.set()
        finally:
            await store.aclose()
        assert runs[0].status == STATUS_OK
        assert runs[0].uploaded == 0
        assert runs[0].skipped == len(workspace.files) + 2
        text = capture.concat()
        assert 'VARI    1/5' not in text
        assert f'VARI                     {full}' in text
        same = re.findall(r'SAME\s+(\d+)/5\s+\S+\s+(\S+)', text)
        assert [number for number, _key in same] == ['1', '2', '3', '4', '5']
        assert same[2][1] == full

    @pytest.mark.trio
    async def test_vari_lines_follow_the_proofs_in_flight(self, workspace, fake_pan123):
        """Candidate VARI lines print when their proof starts, not for the batch."""
        store = fake_pan123.store(
            prefix=CHANNEL, readback_max_bytes=0, concurrency={'get': 1})
        try:
            first = await make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
            assert first.status == STATUS_OK
            full = 'packrepo/aaaaaaaa/full.pack'
            gate = trio.Event()
            fake_pan123.get_gate = gate
            fake_pan123.get_gate_keys = {f'{CHANNEL}/{full}'}
            runs = []

            async def run():
                runs.append(await make_upload(
                    workspace, store, remote_name='pan123',
                    concurrency=MAX_CONCURRENCY).run())

            with logger.mock_capture_writer() as capture:
                with trio.fail_after(5):
                    async with trio.open_nursery() as nursery:
                        nursery.start_soon(run)
                        while f'VARI                     {full}' not in capture.concat():
                            await trio.sleep(0)
                        await trio.testing.wait_all_tasks_blocked()
                        candidates = [
                            line for line in capture.concat().splitlines()
                            if '|   VARI ' in line
                            and ('packrepo/aaaaaaaa/' in line or 'wheel/' in line)]
                        assert len(candidates) == 1, capture.concat()
                        assert full in candidates[0]
                        gate.set()
        finally:
            await store.aclose()
        assert runs[0].status == STATUS_OK
        assert runs[0].uploaded == 0
        assert runs[0].skipped == len(workspace.files) + 2
        text = capture.concat()
        vari_candidates = [
            line for line in text.splitlines()
            if '|   VARI ' in line
            and ('packrepo/aaaaaaaa/' in line or 'wheel/' in line)]
        assert len(vari_candidates) == 3, text
        assert re.findall(r'\bSAME\s+(\d+)/5\b', text) == ['1', '2', '3', '4', '5']

    @pytest.mark.trio
    async def test_put_lines_wait_for_the_upload_request(
            self, workspace, fake_pan123, monkeypatch):
        """A queued upload prints its PUT line only when the request is sent."""
        store = fake_pan123.store(
            prefix=CHANNEL, concurrency={'default': 8, 'upload': 1})
        original_request = store.api._client.request
        started = trio.Event()
        release = trio.Event()

        async def gated_request(method, url, **kwargs):
            if method == 'PUT' and not release.is_set():
                started.set()
                await release.wait()
            return await original_request(method, url, **kwargs)

        monkeypatch.setattr(store.api._client, 'request', gated_request)
        upload = make_upload(
            workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY)
        results = []
        try:
            with logger.mock_capture_writer() as capture:
                with trio.fail_after(5):
                    async with trio.open_nursery() as nursery:
                        async def run():
                            results.append(await upload.run())

                        nursery.start_soon(run)
                        await started.wait()
                        await trio.testing.wait_all_tasks_blocked()
                        lines = [
                            line for line in capture.concat().splitlines()
                            if '|   PUT ' in line]
                        assert len(lines) == 1, capture.concat()
                        release.set()
        finally:
            await store.aclose()
        assert results[0].status == STATUS_OK
        assert results[0].uploaded == len(workspace.files) + 2
        entries = [
            int(number) for number in re.findall(r'\bPUT\s+(\d+)/5\b', capture.concat())]
        assert entries == [1, 2, 3, 4, 5]

    @pytest.mark.trio
    async def test_local_warmup_runs_beside_network_work(self, workspace, fake_pan123):
        """A pending local read holds its content batch; the network work goes on."""
        store = fake_pan123.store(prefix=CHANNEL)
        first = await make_upload(
            workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY).run()
        assert first.status == STATUS_OK
        blocked = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        gate = trio.Event()
        local = LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY)
        original_item = local.item

        async def blocked_item(relative):
            if relative == blocked:
                await gate.wait()
            return await original_item(relative)

        local.item = blocked_item
        upload = make_upload(
            workspace, store, remote_name='pan123',
            concurrency=MAX_CONCURRENCY, local=local)
        runs = []
        all_done = trio.Event()

        async def run():
            try:
                runs.append(await upload.run())
            finally:
                all_done.set()

        before = len(fake_pan123.requests)
        try:
            with logger.mock_capture_writer() as capture:
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(run)
                    with trio.fail_after(5):
                        # while the wheel read is pending, the network work that
                        # does not depend on that file has already gone out: the
                        # listing and the barrier and manifest proofs
                        while len(pan123_digest_keys(fake_pan123, before)) < 2:
                            await trio.sleep(0)
                    assert not all_done.is_set()
                    await trio.testing.wait_all_tasks_blocked()
                    lines = capture.concat().splitlines()
                    assert not [
                        line for line in lines
                        if blocked in line and ('SAME' in line or 'PUT' in line)
                    ]
                    # the content batch waits for the pending local read too
                    assert 'readback:' not in capture.concat(), capture.concat()
                    gate.set()
                    with trio.fail_after(5):
                        await all_done.wait()
            assert runs[0].status == STATUS_OK
            assert runs[0].uploaded == 0
            assert runs[0].skipped == len(workspace.files) + 2
            assert pan123_direct_keys(fake_pan123) == []
            assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
                list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])
            lines = capture.concat().splitlines()
            blocked_same = [
                index for index, line in enumerate(lines)
                if ' SAME ' in line and blocked in line]
            summary = [
                index for index, line in enumerate(lines) if 'readback:' in line]
            assert len(blocked_same) == 1 and len(summary) == 1, capture.concat()
            assert blocked_same[0] < summary[0]
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_dry_run_verifies_without_writing(self, workspace, fake_pan123):
        """A concurrent dry run proves the existing mirror and writes nothing."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            await make_upload(
                workspace, store, remote_name='pan123', concurrency=1).run()
            before = len(fake_pan123.requests)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(
                    workspace, store, remote_name='pan123',
                    concurrency=MAX_CONCURRENCY).run(dry_run=True)
        finally:
            await store.aclose()
        assert result.status == STATUS_DRY_RUN
        assert result.uploaded == 0
        assert result.skipped == len(workspace.files) + 2
        requests = fake_pan123.requests[before:]
        assert not [request for request in requests if request[0] == 'PUT']
        lines = capture.concat().splitlines()
        entries = sorted(
            int(number) for line in lines
            for number, _total in re.findall(r'\bSAME\s+(\d+)/(\d+)\b', line))
        assert entries == list(range(1, len(workspace.files) + 3))

    @pytest.mark.trio
    async def test_a_concurrent_dry_run_reports_would_put_lines(
            self, workspace, fake_pan123):
        """A dry run that would write prints WOULD PUT for both paths."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            await make_upload(
                workspace, store, remote_name='pan123', concurrency=1).run()
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'other wheel bytes',
            })
            before = len(fake_pan123.requests)
            upload = make_upload(
                workspace, store, remote_name='pan123', concurrency=MAX_CONCURRENCY)
            with logger.mock_capture_writer() as capture:
                result = await upload.run(dry_run=True)
        finally:
            await store.aclose()
        assert result.status == STATUS_DRY_RUN
        assert result.uploaded == len(workspace.files) + 2
        requests = fake_pan123.requests[before:]
        assert not [request for request in requests if request[0] == 'PUT']
        text = capture.concat()
        assert '|   PUT ' not in text
        would_puts = re.findall(
            r'\|   WOULD PUT\s+(\d+)/(\d+)\s+\S+\s+(\S+)', text)
        assert len(would_puts) == upload.total == len(workspace.files) + 2
        assert [int(number) for number, _total, _key in would_puts] == list(
            range(1, upload.total + 1))
        keys = [key for _number, _total, key in would_puts]
        for relative in list(workspace.files) + ['packrepo/latest.pack', 'manifest.json']:
            assert relative in keys, text

    @pytest.mark.trio
    async def test_progress_entries_stay_continuous_with_same_and_put(
            self, workspace, fake_pan123):
        """Every content, barrier and contract entry is numbered once, 1..N."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            await make_upload(
                workspace, store, remote_name='pan123', concurrency=1).run()
            workspace.write('aaaaaaaa', {
                **workspace.files,
                'packrepo/aaaaaaaa/full.pack': b'changed full pack',
                'packrepo/aaaaaaaa/extra.pack': b'extra pack',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'other bytes',
            })
            before = len(fake_pan123.requests)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(
                    workspace, store, remote_name='pan123',
                    concurrency=MAX_CONCURRENCY).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == 4
        assert result.skipped == 2
        lines = capture.concat().splitlines()
        result_entries = sorted(
            int(number) for line in lines
            for number in re.findall(r'\b(?:SAME|PUT)\s+(\d+)/6\b', line))
        assert result_entries == list(range(1, 7))
        # the resized full.pack is decided on the local side: its local size is
        # different from the listing, so no proof is sent; the unchanged update
        # pack and the same-size changed wheel are proven by the 302 digest (the
        # wheel again for its write proof), the direct link is never asked
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted([
            BARRIER_KEY,
            MANIFEST_KEY,
            'packrepo/aaaaaaaa/full.pack',
            'packrepo/aaaaaaaa/update_00000001.pack',
            'packrepo/aaaaaaaa/extra.pack',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ])

    @pytest.mark.trio
    async def test_serial_mode_keeps_the_existing_resolve_path(
            self, workspace, fake_pan123):
        """concurrency=1 compares through listing and verify(), never verify_many()."""
        store = fake_pan123.store(prefix=CHANNEL)
        try:
            await make_upload(
                workspace, store, remote_name='pan123', concurrency=1).run()

            def forbidden(requests):
                raise AssertionError('verify_many must not run with concurrency=1')

            store.verify_many = forbidden
            before = len(fake_pan123.requests)
            result = await make_upload(
                workspace, store, remote_name='pan123', concurrency=1).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == 0
        assert result.skipped == len(workspace.files) + 2
        requests = fake_pan123.requests[before:]
        # serial mode asks every candidate through the WebDAV digest; the
        # direct link is never touched
        assert pan123_direct_keys(fake_pan123) == []
        assert [request for request in requests if request[0] == 'PUT'] == []

    @pytest.mark.trio
    async def test_listing_with_md5_decides_without_verify_many(
            self, workspace, credentials_env):
        """A COS listing proves every key with the MD5 of its ETag, zero proofs."""
        first_store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            await make_upload(workspace, first_store).run()
        finally:
            await first_store.aclose()
        store = make_store(make_remote(), CHANNEL, credentials_env)
        calls = spy_verify_many(store)
        before = len(credentials_env.requests)
        try:
            result = await make_upload(
                workspace, store, concurrency=MAX_CONCURRENCY).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == 0
        assert calls == []
        requests = credentials_env.requests[before:]
        assert not [request for request in requests if request[0] in ('PUT', 'HEAD')]
        assert not [request for request in requests
                    if request[0] == 'GET' and 'list-type=2' not in request[1]]


# the environment prefix of the webdav remote of the upload tests
WEBDAV_ENV_PREFIX = 'ALASIO_TEST_WEBDAV'


def make_webdav_remote(fake_pan123, **kwargs):
    """
    The remote of a fake 123pan service.

    Args:
        fake_pan123 (FakePan123WebDav): The service
        **kwargs: Overrides of the config fields

    Returns:
        WebDavRemote: The remote
    """
    fields = dict(
        BaseUrl=fake_pan123.base_url,
        DirectBaseUrl=fake_pan123.direct_base_url,
        EnvPrefix=WEBDAV_ENV_PREFIX,
    )
    fields.update(kwargs)
    return WebDavRemote(**fields)


def pan123_digest_keys(fake_pan123, since=0):
    """
    Relative keys of the WebDAV 302 digest requests of a fake 123pan service.

    Args:
        fake_pan123 (FakePan123WebDav): The service
        since (int): Only requests from this index of the request log onwards.
            Defaults to 0

    Returns:
        list[str]: Workspace-relative keys, in request order
    """
    keys = []
    prefix = CHANNEL + '/'
    for method, path, headers, _body in fake_pan123.requests[since:]:
        if method != 'GET' or headers.get('range') != 'bytes=0-0':
            continue
        if not path.startswith(fake_pan123.base_path + '/'):
            continue
        relative = path[len(fake_pan123.base_path) + 1:].split('?')[0]
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
        keys.append(relative)
    return keys


def age_pan123(fake_pan123, seconds):
    """
    Move every file of a fake 123pan service into the past.

    Args:
        fake_pan123 (FakePan123WebDav): The service
        seconds (int): Seconds to subtract from every last_modified
    """
    for obj in fake_pan123.files.values():
        obj.last_modified -= int(seconds)


@pytest.fixture
def webdav_credentials(fake_pan123, monkeypatch):
    """
    The webdav credentials of a fake 123pan service in the environment.

    Args:
        fake_pan123 (FakePan123WebDav): The service
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
    """
    monkeypatch.setenv(f'{WEBDAV_ENV_PREFIX}_USERNAME', fake_pan123.username)
    monkeypatch.setenv(f'{WEBDAV_ENV_PREFIX}_PASSWORD', fake_pan123.password)


class TestWebDavUpload:
    """A 123pan remote published from the config through WebDavDriver."""

    @pytest.mark.trio
    async def test_a_full_publish_goes_through_the_configured_remote(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """The config names a webdav remote; UploadRun builds it and uploads all."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        [result] = await UploadRun(config, client=fake_pan123.client()).run()
        assert result.status == STATUS_OK
        assert result.channel == CHANNEL
        assert result.remote == 'pan123'
        assert result.uploaded == len(workspace.files) + 2
        assert result.skipped == 0
        expected = sorted(
            f'{CHANNEL}/{relative}'
            for relative in list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])
        assert fake_pan123.keys() == expected
        for relative, data in workspace.files.items():
            assert fake_pan123.file(f'{CHANNEL}/{relative}').data == data
        # every write is proven through the 302 digest; no direct-link request
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_a_second_run_proves_through_the_webdav_digest(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """An unchanged workspace fits the WebDAV slots and writes nothing."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        assert pan123_direct_keys(fake_pan123) == []
        before = len(fake_pan123.requests)
        [second] = await UploadRun(config, client=client).run()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        requests = fake_pan123.requests[before:]
        assert [request for request in requests if request[0] == 'PUT'] == []
        # the default remote concurrency is 10: the three candidates fit the
        # free WebDAV slots, so every proof stays on the free 302 digest
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_a_changed_file_of_the_same_size_is_uploaded_again(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """The read-back MD5 of another content decides the upload."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        wheel = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
        changed = b'other wheel'
        assert len(changed) == len(workspace.files[wheel])
        atomic_write(workspace.path(wheel), changed)
        before = len(fake_pan123.requests)
        [result] = await UploadRun(config, client=client).run()
        assert result.status == STATUS_OK
        assert result.uploaded == 1
        assert result.skipped == len(workspace.files) + 1
        assert fake_pan123.file(f'{CHANNEL}/{wheel}').data == changed
        # the three candidates fit the free WebDAV slots: the changed wheel is
        # proven through the 302 digest, uploaded, and proved again through it
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            [BARRIER_KEY, MANIFEST_KEY,
             'packrepo/aaaaaaaa/full.pack',
             'packrepo/aaaaaaaa/update_00000001.pack',
             wheel, wheel])

    @pytest.mark.trio
    @pytest.mark.parametrize('kwargs', [
        {'DirectBaseUrl': ''},
        {'ReadbackMaxBytes': 0},
    ])
    async def test_readback_can_be_disabled_from_the_config(
            self, workspace, fake_pan123, webdav_credentials, run_dir, kwargs):
        """An empty DirectBaseUrl or a zero bound proves everything via 302."""
        remote = make_webdav_remote(fake_pan123, **kwargs)
        config = write_config(run_dir, make_model({'pan123': remote}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        before = len(fake_pan123.requests)
        [second] = await UploadRun(config, client=client).run()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_a_config_without_direct_base_url_still_publishes(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """DirectBaseUrl is optional: without it every proof uses the WebDAV digest."""
        remote = WebDavRemote(
            BaseUrl=fake_pan123.base_url, EnvPrefix=WEBDAV_ENV_PREFIX)
        assert remote.DirectBaseUrl == ''
        config = write_config(run_dir, make_model({'pan123': remote}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        assert first.uploaded == len(workspace.files) + 2
        before = len(fake_pan123.requests)
        [second] = await UploadRun(config, client=client).run()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_a_broken_direct_link_falls_back_to_the_digest(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """A direct link answering 403 code 1023 still proves every key by 302."""
        # two WebDAV slots hold the two largest candidates; the smallest one
        # overflows to the direct link, which fails and falls back to the 302
        remote = make_webdav_remote(fake_pan123, Concurrency=2)
        config = write_config(run_dir, make_model({'pan123': remote}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        fake_pan123.direct_unavailable = True
        before = len(fake_pan123.requests)
        with logger.mock_capture_writer() as capture:
            [second] = await UploadRun(config, client=client).run()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert sorted(pan123_direct_keys(fake_pan123)) == sorted(
            ['packrepo/aaaaaaaa/update_00000001.pack'])
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])
        # one fallback is below the breaker threshold of three
        assert 'CDN readback disabled for this batch' not in capture.concat()
        assert 'via cdn' not in capture.concat()

    @pytest.mark.trio
    async def test_serial_concurrency_publishes_and_skips_through_the_driver(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """concurrency=1 runs the serial resolve path on the configured remote."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client, concurrency=1).run()
        assert first.status == STATUS_OK
        assert first.uploaded == len(workspace.files) + 2
        before = len(fake_pan123.requests)
        [second] = await UploadRun(config, client=client, concurrency=1).run()
        assert second.status == STATUS_OK
        assert second.uploaded == 0
        assert second.skipped == len(workspace.files) + 2
        assert pan123_direct_keys(fake_pan123) == []
        assert sorted(pan123_digest_keys(fake_pan123, before)) == sorted(
            list(workspace.files) + [BARRIER_KEY, MANIFEST_KEY])

    @pytest.mark.trio
    async def test_the_configured_readback_concurrency_bounds_the_readbacks(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """ReadbackConcurrency caps the direct-link readbacks in flight."""
        files = {
            f'packrepo/aaaaaaaa/w{index:02d}.pack': f'content {index}'.encode()
            for index in range(8)
        }
        workspace.write('aaaaaaaa', files)
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        # two WebDAV slots and two CDN slots prove the eight unchanged files:
        # the direct link holds two reads and admits no third while they wait
        remote = make_webdav_remote(
            fake_pan123, Concurrency=2, ReadbackConcurrency=2)
        config = write_config(run_dir, make_model({'pan123': remote}))
        fake_pan123.get_gate = trio.Event()
        fake_pan123.get_gate_keys = {f'{CHANNEL}/{relative}' for relative in files}
        fake_pan123.direct_gate = trio.Event()
        request_before = len(fake_pan123.requests)
        direct_before = len(pan123_direct_keys(fake_pan123))
        results = []

        async def run():
            results.extend(await UploadRun(config, client=client).run())

        with logger.mock_capture_writer():
            async with trio.open_nursery() as nursery:
                nursery.start_soon(run)
                with trio.fail_after(5):
                    while (
                            len(pan123_digest_keys(fake_pan123, request_before)) < 2
                            or len(pan123_direct_keys(fake_pan123)) - direct_before < 2):
                        await trio.sleep(0)
                for _ in range(10):
                    await trio.sleep(0)
                assert len(pan123_direct_keys(fake_pan123)) - direct_before == 2
                fake_pan123.get_gate.set()
                fake_pan123.direct_gate.set()
        assert [result.status for result in results] == [STATUS_OK]

    @pytest.mark.trio
    async def test_the_old_generation_is_retired_with_its_collections(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """A generation switched long ago is deleted and its empty folders go."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        workspace.write('bbbbbbbb', {
            'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
        })
        [switched] = await UploadRun(config, client=client).run()
        assert switched.status == STATUS_OK
        assert switched.deleted == 0
        assert fake_pan123.file(f'{CHANNEL}/packrepo/aaaaaaaa/full.pack') is not None
        age_pan123(fake_pan123, 3600 + 1)
        with logger.mock_capture_writer() as capture:
            [result] = await UploadRun(config, client=client).run()
        assert result.status == STATUS_OK
        assert result.deleted == 2
        assert fake_pan123.file(f'{CHANNEL}/packrepo/aaaaaaaa/full.pack') is None
        assert fake_pan123.file(
            f'{CHANNEL}/packrepo/aaaaaaaa/update_00000001.pack') is None
        assert fake_pan123.file(
            f'{CHANNEL}/packrepo/bbbbbbbb/full.pack').data == b'full pack of bbbbbbbb'
        assert f'{CHANNEL}/packrepo/aaaaaaaa' not in fake_pan123.dirs
        assert f'{CHANNEL}/packrepo/bbbbbbbb' in fake_pan123.dirs
        lines = capture.concat().splitlines()
        deletes = [line for line in lines if '|   DEL ' in line]
        rmdirs = [line for line in lines if '|   RMDIR ' in line]
        assert len(deletes) == 2, capture.concat()
        assert len(rmdirs) == 1, capture.concat()
        assert 'RMDIR    7/7              packrepo/aaaaaaaa' in rmdirs[0]
        assert lines.index(deletes[-1]) < lines.index(rmdirs[0])

    @pytest.mark.trio
    async def test_an_empty_collection_left_by_a_failed_removal_is_retried(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """The next listing rebuilds the leftover collection; no state crosses runs."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        workspace.write('bbbbbbbb', {
            'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
        })
        [switched] = await UploadRun(config, client=client).run()
        assert switched.status == STATUS_OK
        age_pan123(fake_pan123, 3600 + 1)
        old_folder = f'{CHANNEL}/packrepo/aaaaaaaa'
        fake_pan123.fail_delete_keys.add(old_folder)
        with logger.mock_capture_writer():
            [failed] = await UploadRun(config, client=client).run()
        assert failed.status == STATUS_OK
        assert failed.deleted == 2
        assert old_folder in fake_pan123.dirs
        assert fake_pan123.file(f'{old_folder}/full.pack') is None
        fake_pan123.fail_delete_keys.clear()
        with logger.mock_capture_writer() as capture:
            [retried] = await UploadRun(config, client=client).run()
        assert retried.status == STATUS_OK
        assert retried.deleted == 0
        assert old_folder not in fake_pan123.dirs
        assert re.search(
            r'\|   RMDIR\s+5/5\s+packrepo/aaaaaaaa', capture.concat())

    @pytest.mark.trio
    async def test_a_dry_run_reports_folders_without_removing_them(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """A dry run prints WOULD RMDIR and sends no DELETE or PROPFIND for it."""
        config = write_config(
            run_dir, make_model({'pan123': make_webdav_remote(fake_pan123)}))
        client = fake_pan123.client()
        [first] = await UploadRun(config, client=client).run()
        assert first.status == STATUS_OK
        workspace.write('bbbbbbbb', {
            'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
        })
        [switched] = await UploadRun(config, client=client).run()
        assert switched.status == STATUS_OK
        age_pan123(fake_pan123, 3600 + 1)
        before = len(fake_pan123.requests)
        with logger.mock_capture_writer() as capture:
            [result] = await UploadRun(config, client=client).run(dry_run=True)
        assert result.status == STATUS_DRY_RUN
        assert result.deleted == 2
        text = capture.concat()
        deleted = re.findall(
            r'\|   WOULD DEL\s+(\d+)/7\s+\S+\s+(\S+)', text)
        assert [number for number, _key in deleted] == ['5', '6']
        assert sorted(key for _number, key in deleted) == [
            'packrepo/aaaaaaaa/full.pack',
            'packrepo/aaaaaaaa/update_00000001.pack',
        ]
        assert 'WOULD RMDIR    7/7              packrepo/aaaaaaaa' in text
        assert f'{CHANNEL}/packrepo/aaaaaaaa/full.pack' in fake_pan123.files
        assert f'{CHANNEL}/packrepo/aaaaaaaa' in fake_pan123.dirs
        assert not [
            request for request in fake_pan123.requests[before:]
            if request[0] in ('DELETE', 'PUT')]

    @pytest.mark.trio
    async def test_an_unusable_remote_field_stops_the_run(
            self, workspace, fake_pan123, webdav_credentials, run_dir):
        """A broken DirectBaseUrl is a ConfigError before any request."""
        remote = make_webdav_remote(
            fake_pan123, DirectBaseUrl='ftp://vip.example/pack')
        config = write_config(run_dir, make_model({'pan123': remote}))
        with pytest.raises(ConfigError, match='DirectBaseUrl'):
            await UploadRun(config, client=fake_pan123.client()).run()
        assert fake_pan123.requests == []
