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

from alasio.base.pretty import pretty_size
from alasio.deploy_dev.pack_server.model import ConfigError, PackRepoConfig
from alasio.deploy_dev.pack_server.progress import ACTION_COLUMN, INDEX_COLUMN, NUMBER_COLUMN, SIZE_COLUMN
from alasio.deploy_dev.pack_server.publish.channel import (
    COMPARE_SAME, COMPARE_UPLOAD, STATUS_DRY_RUN, STATUS_FAILED, STATUS_OK, STATUS_SKIPPED, ChannelUpload, compare
)
from alasio.deploy_dev.pack_server.publish.common import MANIFEST_KEY, IncompleteStore, PublishError, PublishRunError
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.store import ObjectInfo, ObjectListing, ObjectNotFound
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BARRIER_KEY, BROKEN_VALUE_CONFIG, CHANNEL, REMOTE, age_objects, make_model, make_remote, make_store, prewarm,
    write_config, write_text_config
)
from tests.deploy_dev.pack_server.publish.helpers import PREFIX, data_of, info, item, keys_of, make_upload, requests_of

pytestmark = [
    pytest.mark.parallel,
]

# the files and sizes of the workspace fixture, in manifest order
FULL_PACK = 'packrepo/aaaaaaaa/full.pack'
UPDATE_PACK = 'packrepo/aaaaaaaa/update_00000001.pack'
WHEEL_PACK = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
BARRIER_PACK = 'packrepo/latest.pack'
MANIFEST_PACK = 'manifest.json'


def normalize_upload_log(text):
    """Normalize progress numbers and ordering for a complete log comparison."""
    pattern = r'(\b(?:WOULD PUT|WOULD DEL|PUT|SAME|DEL|VARI))\s+\d+/'
    return sorted(re.sub(pattern, r'\1 #/', line) for line in text.splitlines())


def assert_upload_log(capture, expected):
    """Assert the complete upload log, allowing concurrent order and numbering."""
    assert normalize_upload_log(capture.concat()) == normalize_upload_log(expected)


async def run_logged(upload, expected, dry_run=False):
    """Run an upload with its log captured, and assert the complete expected log."""
    with logger.mock_capture_writer() as capture:
        result = await upload.run(dry_run=dry_run)
    assert_upload_log(capture, expected)
    return result


def progress_line(action, relative, size=None, number=None, total=None, note=''):
    """One progress line as the uploader logs it."""
    action_column = f'{action:<{ACTION_COLUMN}}'
    if number is None:
        index_column = ' ' * INDEX_COLUMN
    else:
        index_column = f'{number:>{NUMBER_COLUMN}}/{total:<{NUMBER_COLUMN}}'
    if size is None:
        column = ' ' * SIZE_COLUMN
    else:
        column = pretty_size(size).rjust(SIZE_COLUMN)
    suffix = f'  {note}' if note else ''
    return f'INFO |   {action_column} {index_column} {column} {relative}{suffix}'


def upload_run_log(
        entries, version='aaaaaaaa', *, warmed=True, contract_read=False,
        cleanup=(), summary=True, listing=True, listing_done=True,
        sync=True, total=None, remote='cos-main', extra=()):
    """Complete log of one upload run, including its optional cleanup section."""
    lines = ['INFO | Update publish']
    if listing:
        lines.append(progress_line(
            'LIST', 'LmeSzinc_Repo_master', number=1, total=1))
    if listing_done:
        lines.append('INFO | Update listing done')
    if contract_read:
        lines.append(progress_line(
            'GET', MANIFEST_PACK, note='the contract of the mirror'))
    if warmed:
        lines.append('INFO | Update warmup done')
    if sync:
        lines.append('INFO | Update sync')
    if total is None:
        total = len(entries) + len(cleanup)
    upload_count = 0
    upload_size = 0
    unchanged = 0
    for index, entry in enumerate(entries, 1):
        action, relative, size = entry[:3]
        note = entry[3] if len(entry) > 3 else ''
        if action in ('PUT', 'WOULD PUT'):
            upload_count += 1
            upload_size += size or 0
        elif action == 'SAME':
            unchanged += 1
        lines.append(progress_line(
            action, relative, size, number=index, total=total, note=note))
    lines.extend(extra)
    if summary:
        retire_size = sum(entry[2] or 0 for entry in cleanup)
        lines.append(
            f'INFO | [{remote}] LmeSzinc_Repo_master: version={version} '
            f'{upload_count} to upload ({pretty_size(upload_size)}), '
            f'{unchanged} unchanged, {len(cleanup)} to retire ({pretty_size(retire_size)})')
    if cleanup:
        lines.append(' CLEANUP LMESZINC_REPO_MASTER '.center(100, '-'))
        lines.append('INFO | CLEANUP LMESZINC_REPO_MASTER')
        for offset, entry in enumerate(cleanup, len(entries) + 1):
            action, relative, size = entry[:3]
            note = entry[3] if len(entry) > 3 else ''
            lines.append(progress_line(
                action, relative, size, number=offset, total=total, note=note))
    return '\n'.join(lines) + '\n'


def first_upload_log(warmed=True, remote='cos-main'):
    """Complete log of the first upload of the fixture generation."""
    return upload_run_log([
        ('PUT', FULL_PACK, 21),
        ('PUT', UPDATE_PACK, 11),
        ('PUT', WHEEL_PACK, 11),
        ('PUT', BARRIER_PACK, 28, 'barrier'),
        ('PUT', MANIFEST_PACK, 353, 'manifest'),
    ], warmed=warmed, remote=remote)


def same_upload_log(warmed=True, remote='cos-main'):
    """Complete log of a run that skips every file of the fixture generation."""
    return upload_run_log([
        ('SAME', FULL_PACK, 21),
        ('SAME', UPDATE_PACK, 11),
        ('SAME', WHEEL_PACK, 11),
        ('SAME', BARRIER_PACK, 28, 'barrier'),
        ('SAME', MANIFEST_PACK, 353, 'manifest'),
    ], warmed=warmed, remote=remote)


def put_failure_lines(relative):
    """Lines the serial store failure logs for one failing PUT."""
    url = f'http://fake-cos.local:9000/pack/{CHANNEL}/{relative}'
    key = f'pack/{CHANNEL}/{relative}'
    return [
        f'WARNING | Request to "{url}" failed (attempt 1/1): '
        f"HTTPStatusError: Server error '500 Internal Server Error' for url '{url}'",
        f'WARNING | Request to "{url}" failed (attempt 1/3): '
        f"HTTPStatusError: Server error '500 Internal Server Error' for url '{url}'",
        f'ERROR | [cos-main] LmeSzinc_Repo_master: CosError: Request of "{key}" '
        'failed: 500 InternalError: injected put failure',
    ]


def dry_upload_log(warmed=True):
    """Complete log of a dry run over the fixture generation."""
    return upload_run_log([
        ('WOULD PUT', FULL_PACK, 21),
        ('WOULD PUT', UPDATE_PACK, 11),
        ('WOULD PUT', WHEEL_PACK, 11),
        ('WOULD PUT', BARRIER_PACK, 28, 'barrier'),
        ('WOULD PUT', MANIFEST_PACK, 353, 'manifest'),
    ], warmed=warmed)


def updated_upload_log(
        version='bbbbbbbb', *, with_wheel=True, manifest_size=307,
        contract_read=True, warmed=True, cleanup=(), extra=()):
    """Complete log of the switching run that publishes a new generation."""
    entries = [('PUT', f'packrepo/{version}/full.pack', 21)]
    if with_wheel:
        entries.append(('SAME', WHEEL_PACK, 11))
    entries.extend([
        ('PUT', BARRIER_PACK, 28, 'barrier'),
        ('PUT', MANIFEST_PACK, manifest_size, 'manifest'),
    ])
    return upload_run_log(
        entries, version=version, warmed=warmed,
        contract_read=contract_read, cleanup=cleanup, extra=extra)


def current_upload_log(
        version='bbbbbbbb', *, with_wheel=True, manifest_size=307,
        contract_read=False, warmed=True, cleanup=(), extra=()):
    """Complete log of a steady run that keeps the current generation."""
    entries = [('SAME', f'packrepo/{version}/full.pack', 21)]
    if with_wheel:
        entries.append(('SAME', WHEEL_PACK, 11))
    entries.extend([
        ('SAME', BARRIER_PACK, 28, 'barrier'),
        ('SAME', MANIFEST_PACK, manifest_size, 'manifest'),
    ])
    return upload_run_log(
        entries, version=version, warmed=warmed,
        contract_read=contract_read, cleanup=cleanup, extra=extra)


def upload_banner(remote):
    """Log lines of the beginning of one remote publication."""
    remote_name = remote.upper()
    return (
        f' {f"PUBLISH LMESZINC_REPO_MASTER -> {remote_name}"} '.center(100, '-') + '\n'
        f'INFO | PUBLISH LMESZINC_REPO_MASTER -> {remote_name}\n'
    )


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


class TestGuards:
    """A workspace whose record does not name one complete generation is skipped."""

    @pytest.mark.trio
    async def test_missing_manifest(self, workspace, credentials_env):
        """Without the contract there is nothing to publish."""
        workspace.remove(MANIFEST_KEY)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        try:
            result = await run_logged(
                make_upload(workspace, store),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json is not there yet\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, {BARRIER_KEY} is not there yet\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json is version '
                f'aaaaaaaa/{workspace.checksum[:12]}, {BARRIER_KEY} is '
                f'bbbbbbbb/{workspace.checksum[:12]}\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json names channel '
                '"Someone_Else_master", the folder is "LmeSzinc_Repo_master"\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, {BARRIER_KEY} '
                'is not one of the published files\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json is not a '
                'manifest: Object missing required field `schema`\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json and {BARRIER_KEY} '
                'are not one generation: the barrier is not the one the record would write\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json lists '
                f'"{FULL_PACK}" twice\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json lists itself '
                'as a published file\n')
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
            result = await run_logged(
                make_upload(workspace, store),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json lists an '
                'unusable path: Path component cannot be directory pointer: ".."\n')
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21), ('PUT', UPDATE_PACK, 11)],
                warmed=True, summary=False, total=5,
                extra=[
                    'INFO | [cos-main] LmeSzinc_Repo_master: skipped, the published file '
                    f'is missing on the disk: {WHEEL_PACK}',
                ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21), ('PUT', UPDATE_PACK, 11)],
                warmed=True, summary=False, total=5,
                extra=[
                    f'INFO | [cos-main] LmeSzinc_Repo_master: skipped, cannot read "{relative}": '
                    f"[Errno 21] Is a directory: '{workspace.path(relative)}'",
                ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            before = len(credentials_env.requests)
            result = await run_logged(make_upload(workspace, store), same_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write(workspace.version, {
                **workspace.files,
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'other wheel',
            })
            before = len(credentials_env.requests)
            expected = upload_run_log([
                ('SAME', FULL_PACK, 21),
                ('SAME', UPDATE_PACK, 11),
                ('PUT', WHEEL_PACK, len(b'other wheel')),
                ('SAME', BARRIER_PACK, 28, 'barrier'),
                ('SAME', MANIFEST_PACK, 353, 'manifest'),
            ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            expected = upload_run_log([
                ('PUT', 'packrepo/bbbbbbbb/full.pack', 21),
                ('SAME', WHEEL_PACK, 11),
                ('PUT', BARRIER_PACK, 28, 'barrier'),
                ('PUT', MANIFEST_PACK, 307, 'manifest'),
            ], version='bbbbbbbb', contract_read=True)
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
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
            result = await run_logged(
                make_upload(workspace, store), dry_upload_log(), dry_run=True)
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            before = len(credentials_env.requests)
            result = await run_logged(make_upload(workspace, store), same_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            before = len(credentials_env.requests)
            await run_logged(make_upload(workspace, store), same_upload_log())
        finally:
            await store.aclose()
        requests = credentials_env.requests[before:]
        listing = [r for r in requests if r[0] == 'GET' and 'list-type=2' in r[1]]
        assert len(listing) == 1, requests
        assert [r for r in requests if r[0] == 'HEAD'] == []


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
            with logger.mock_capture_writer() as first_capture:
                await upload.run()
            assert_upload_log(first_capture, first_upload_log(warmed=False))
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            # the run that switches the version leaves the retirement to the next one
            switched = await run_logged(make_upload(workspace, store), updated_upload_log())
            assert switched.deleted == 0
            age_objects(credentials_env, 3600 + 1)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, store).run()
            expected = current_upload_log(
                'bbbbbbbb',
                cleanup=[
                    ('DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('DEL', UPDATE_PACK, 11),
                ])
            assert_upload_log(capture, expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            age_objects(credentials_env, 3600 + 1)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            switched = await run_logged(
                make_upload(workspace, store),
                updated_upload_log(with_wheel=False, manifest_size=247))
            assert switched.deleted == 0
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects

            # the barrier this run wrote has been in place for the grace: the
            # next run retires what it replaced
            age_objects(credentials_env, 3600 + 1)
            expected = current_upload_log(
                'bbbbbbbb', with_wheel=False, manifest_size=247,
                cleanup=[
                    ('DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('DEL', UPDATE_PACK, 11),
                    ('DEL', WHEEL_PACK, 11),
                ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            await run_logged(
                make_upload(workspace, store),
                updated_upload_log(with_wheel=False, manifest_size=247))
            result = await run_logged(
                make_upload(workspace, store),
                current_upload_log('bbbbbbbb', with_wheel=False, manifest_size=247))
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            # every object of the mirror is far older than the grace
            age_objects(credentials_env, 86400 * 7)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            switched = await run_logged(make_upload(workspace, store), updated_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            age_objects(credentials_env, 3600 + 1)
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            switched = await run_logged(make_upload(workspace, store), updated_upload_log())
            assert switched.deleted == 0

            age_objects(credentials_env, 3600 + 1)
            workspace.write('cccccccc', {
                'packrepo/cccccccc/full.pack': b'full pack of cccccccc',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            expected = updated_upload_log(
                'cccccccc',
                cleanup=[
                    ('DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('DEL', UPDATE_PACK, 11),
                ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            for version in ('bbbbbbbb', 'cccccccc'):
                workspace.write(version, {
                    f'packrepo/{version}/full.pack': f'full pack of {version}'.encode(),
                    'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
                })
                switched = await run_logged(
                    make_upload(workspace, store), updated_upload_log(version))
                assert switched.deleted == 0

            # the three generations are on the mirror, and the contract of the
            # last one has been in place for the grace
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
            assert f'{PREFIX}packrepo/bbbbbbbb/full.pack' in credentials_env.objects
            age_objects(credentials_env, 3600 + 1)
            expected = current_upload_log(
                'cccccccc',
                cleanup=[
                    ('DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('DEL', UPDATE_PACK, 11),
                    ('DEL', 'packrepo/bbbbbbbb/full.pack', 21),
                ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            # a newer barrier than the contract beside it: the switch of a run
            # that never published its contract
            credentials_env.objects[f'{PREFIX}{BARRIER_KEY}'].last_modified = 1.0
            credentials_env.objects[f'{PREFIX}{MANIFEST_KEY}'].last_modified = 0.0
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
            })
            result = await run_logged(
                make_upload(workspace, store),
                updated_upload_log(with_wheel=False, manifest_size=247))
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            age_objects(credentials_env, 3600 + 1)
            before = len(credentials_env.requests)
            result = await run_logged(make_upload(workspace, store), same_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            before = len(credentials_env.requests)
            result = await run_logged(make_upload(workspace, store), updated_upload_log())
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            await run_logged(make_upload(workspace, store), updated_upload_log())
            age_objects(credentials_env, 3600 + 1)
            credentials_env.fail_delete_keys = {f'{PREFIX}packrepo/aaaaaaaa/full.pack'}
            full_url = (
                f'http://fake-cos.local:9000/pack/{CHANNEL}/packrepo/aaaaaaaa/full.pack')
            extra = [
                f'WARNING | Request to "{full_url}" failed (attempt 1/3): '
                f"HTTPStatusError: Server error '500 Internal Server Error' for url '{full_url}'",
                f'WARNING | [cos-main] LmeSzinc_Repo_master: cannot delete '
                f'"packrepo/aaaaaaaa/full.pack": Request of '
                f'"pack/{CHANNEL}/packrepo/aaaaaaaa/full.pack" failed: '
                '500 InternalError: injected delete failure',
            ]
            expected = current_upload_log(
                'bbbbbbbb',
                cleanup=[
                    ('DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('DEL', UPDATE_PACK, 11),
                ], extra=extra)
            result = await run_logged(make_upload(workspace, store), expected)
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
            await run_logged(make_upload(workspace, store), first_upload_log())
            workspace.write('bbbbbbbb', {
                'packrepo/bbbbbbbb/full.pack': b'full pack of bbbbbbbb',
                'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl': b'wheel bytes',
            })
            await run_logged(make_upload(workspace, store), updated_upload_log())
            age_objects(credentials_env, 3600 + 1)
            with logger.mock_capture_writer() as capture:
                result = await make_upload(workspace, store).run(dry_run=True)
            expected = current_upload_log(
                'bbbbbbbb',
                cleanup=[
                    ('WOULD DEL', 'packrepo/aaaaaaaa/full.pack', 21),
                    ('WOULD DEL', UPDATE_PACK, 11),
                ])
            assert_upload_log(capture, expected)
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21)], warmed=True, summary=False,
                total=5, extra=put_failure_lines(FULL_PACK))
            result = await run_logged(make_upload(workspace, store), expected)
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
            expected = upload_run_log(
                [
                    ('PUT', WHEEL_PACK, 11),
                    ('PUT', FULL_PACK, 21),
                    ('PUT', UPDATE_PACK, 11),
                ], warmed=True, summary=False, total=5,
                extra=put_failure_lines(FULL_PACK))
            result = await run_logged(
                make_upload(workspace, store, concurrency=4), expected)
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21)], warmed=True, summary=False,
                total=5, extra=put_failure_lines(FULL_PACK))
            result = await run_logged(make_upload(workspace, store), expected)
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21)], warmed=True, summary=False, total=5)
            with logger.mock_capture_writer() as capture:
                with pytest.raises(PublishError) as caught:
                    await make_upload(workspace, store).run()
            assert_upload_log(capture, expected)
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
            expected = upload_run_log(
                [('PUT', FULL_PACK, 21), ('PUT', UPDATE_PACK, 11)],
                warmed=True, summary=False, total=5,
                extra=put_failure_lines(UPDATE_PACK))
            failed = await run_logged(make_upload(workspace, store), expected)
            assert failed.status == STATUS_FAILED
            assert f'{PREFIX}packrepo/aaaaaaaa/full.pack' in credentials_env.objects
            assert f'{PREFIX}{BARRIER_KEY}' not in credentials_env.objects
            assert f'{PREFIX}{MANIFEST_KEY}' not in credentials_env.objects
            credentials_env.fail_put_keys = set()
            before = len(credentials_env.requests)
            expected = upload_run_log([
                ('SAME', FULL_PACK, 21),
                ('PUT', UPDATE_PACK, 11),
                ('PUT', WHEEL_PACK, 11),
                ('PUT', BARRIER_PACK, 28, 'barrier'),
                ('PUT', MANIFEST_PACK, 353, 'manifest'),
            ])
            result = await run_logged(make_upload(workspace, store), expected)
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
            first = await run_logged(
                make_upload(workspace, store, local=local),
                'INFO | [cos-main] LmeSzinc_Repo_master: skipped, '
                'manifest.json is not there yet\n')
            assert first.status == STATUS_SKIPPED
            workspace.write(workspace.version, workspace.files)
            second = await run_logged(
                make_upload(workspace, store, local=local), first_upload_log())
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
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner(REMOTE) + first_upload_log())
        with logger.mock_capture_writer() as capture:
            results = await run.run()
        assert_upload_log(capture, expected)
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
        list_failure = (
            f'WARNING | Request to "http://fake-cos.local:9000/?list-type=2&max-keys=1000'
            f'&prefix=pack/{CHANNEL}/" failed (attempt 1/3): HTTPStatusError: '
            "Server error '500 Internal Server Error' for url "
            f"'http://fake-cos.local:9000/?list-type=2&max-keys=1000&prefix=pack/{CHANNEL}/'")
        list_error = (
            f'ERROR | [cos-main] LmeSzinc_Repo_master: PublishError: '
            f'[cos-main] LmeSzinc_Repo_master: cannot list the workspace: '
            'Request of "alasio-test-1250000000" failed: '
            '500 InternalError: injected failure')
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner(REMOTE)
            + upload_run_log(
                [], warmed=True, summary=False, listing_done=False, sync=False,
                extra=[list_failure, list_error])
            + upload_banner('backup')
            + first_upload_log(warmed=False, remote='backup'))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(PublishRunError) as caught:
                await run.run()
        assert_upload_log(capture, expected)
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
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner(REMOTE))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError, match='Prefix'):
                await UploadRun(config, client=credentials_env.client()).run()
        assert_upload_log(capture, expected)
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
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner(REMOTE) + first_upload_log()
            + upload_banner('backup') + same_upload_log(warmed=False, remote='backup'))
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(
                config, client=credentials_env.client()).run(remotes=[])
        assert_upload_log(capture, expected)
        assert [result.remote for result in results] == [REMOTE, 'backup']
        assert [result.status for result in results] == [STATUS_OK, STATUS_OK]

    @pytest.mark.trio
    async def test_remotes_are_published_in_the_config_order(
            self, workspace, credentials_env, run_dir):
        """The remotes are published in the order the Publish map names them, not sorted."""
        config = write_config(
            run_dir, make_model(remotes={'zeta': make_remote(), 'alpha': make_remote()}))
        assert list(config.data.Publish) == ['zeta', 'alpha']
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner('zeta') + first_upload_log(remote='zeta')
            + upload_banner('alpha') + same_upload_log(warmed=False, remote='alpha'))
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(config, client=credentials_env.client()).run()
        assert_upload_log(capture, expected)
        assert [result.remote for result in results] == ['zeta', 'alpha']
        assert [result.status for result in results] == [STATUS_OK, STATUS_OK]

    @pytest.mark.trio
    async def test_a_subset_of_the_remotes(self, workspace, credentials_env, run_dir):
        """A non-empty selection publishes to exactly those remotes."""
        config = write_config(
            run_dir, make_model(remotes={REMOTE: make_remote(), 'backup': make_remote()}))
        expected = (
            ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
            + upload_banner('backup') + first_upload_log(remote='backup'))
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(
                config, client=credentials_env.client()).run(remotes=['backup'])
        assert_upload_log(capture, expected)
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
        expected = ' UPLOAD '.center(100, '=') + '\nINFO | UPLOAD\n'
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(config, client=credentials_env.client()).run()
        assert_upload_log(capture, expected)
        assert results == []
        assert keys_of(credentials_env) == []

    @pytest.mark.trio
    async def test_a_config_with_a_bad_value_is_refused(self, workspace, credentials_env, run_dir):
        """A value the reader refused stops the run instead of publishing elsewhere.

        YamlConfig falls back to the default of a value that fails validation,
        so a run that trusted the result would publish with a value nobody
        wrote: the file is refused before any request.
        """
        file = write_text_config(run_dir, BROKEN_VALUE_CONFIG)
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(file.name)
        expected = ''.join(
            f'WARNING | Invalid pack config value: {error}, file={file}\n'
            for error in config.errors)
        expected += f'INFO | Write config {file}\n'
        assert capture.concat() == expected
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
            result = await run_logged(make_upload(workspace, store), first_upload_log())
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
