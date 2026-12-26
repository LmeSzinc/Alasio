"""123pan WebDAV upload tests."""
import re

import pytest
import trio
import trio.testing

from alasio.deploy_dev.pack_server.model import ConfigError, WebDavRemote
from alasio.deploy_dev.pack_server.publish.channel import STATUS_DRY_RUN, STATUS_OK
from alasio.deploy_dev.pack_server.publish.common import MANIFEST_KEY, MAX_CONCURRENCY
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.ext.path.atomic import atomic_write
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BARRIER_KEY, CHANNEL, make_model, make_remote, make_store, prewarm, write_config
)
from tests.deploy_dev.pack_server.publish.helpers import make_upload
from tests.deploy_dev.store.pan123webdav.fake_pan123webdav import FakePan123WebDav

pytestmark = [
    pytest.mark.parallel,
]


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
