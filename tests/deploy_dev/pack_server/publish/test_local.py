"""
The local side of a publication: one reader per file, and one generation per
channel.

The tests here pin the properties that separated reading from publishing: the
record of a generation is read before anything else and before the remote is
asked, the generation is read once for every mirror of a channel, and a mirror
waits for the file it is about to publish rather than for the generation.
"""

import hashlib
from contextlib import asynccontextmanager

import pytest
import trio

import alasio.deploy_dev.pack_server.publish.local as local_module
from alasio.deploy_dev.pack_server.publish.channel import STATUS_OK, STATUS_SKIPPED, ChannelUpload
from alasio.deploy_dev.pack_server.publish.common import MANIFEST_KEY, SkipChannel
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.pack_server.repo_latest import RepoLatest
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BARRIER_KEY, CHANNEL, REMOTE, make_model, make_remote, make_store, prewarm, prewarm_upload_runs, write_config
)

pytestmark = [
    pytest.mark.parallel,
]

# the files of the fixture generation: three content files, the barrier and the
# contract, each read and digested once
GENERATION_FILES = 5

WHEEL = 'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl'
FULL_PACK = 'packrepo/aaaaaaaa/full.pack'

# every file of the fixture generation, the contract included
ALL_FILES = (BARRIER_KEY, MANIFEST_KEY, FULL_PACK,
             'packrepo/aaaaaaaa/update_00000001.pack', WHEEL)


@asynccontextmanager
async def warming(local, expect_log=True):
    """
    Read the generation beside the block, as a publication does.

    The caller opens the nursery and starts the warmup of the generation in it:
    the reads run in the order of the manifest while the block does its own
    work.

    Args:
        local (LocalGeneration): The generation to read
        expect_log (bool): Capture and assert the warmup completion line

    Yields:
        None: The block that runs beside the reads
    """
    if not expect_log:
        await local.prepare()
        async with trio.open_nursery() as nursery:
            local.start(nursery)
            yield
        return
    with logger.mock_capture_writer() as capture:
        await local.prepare()
        async with trio.open_nursery() as nursery:
            local.start(nursery)
            yield
    assert capture.concat() == """\
INFO | Update warmup done
"""


def count_digests(monkeypatch):
    """
    Count the calls of the local digest, the one IO the generation costs.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test

    Returns:
        list[str]: The paths digested, filled as the run goes
    """
    calls = []
    real = local_module.md5_local

    async def counting(path):
        calls.append(str(path))
        return await real(path)

    monkeypatch.setattr(local_module, 'md5_local', counting)
    return calls


class TestBarrierKey:
    """The key of the barrier is the one the record of the generation names."""

    def test_the_record_of_the_workspace(self, workspace):
        """The record a publication is handed names the barrier of the workspace."""
        local = LocalGeneration(workspace.workspace, workspace.latest)

        assert local.barrier_key == workspace.barrier_key
        assert isinstance(local.latest, RepoLatest)

    def test_a_record_of_another_layout(self, workspace):
        """A record whose barrier lives elsewhere names its own key."""
        latest = RepoLatest(workspace.workspace.joinpath('latest.json'))

        local = LocalGeneration(workspace.workspace, latest=latest)

        assert local.barrier_key == 'latest.json'

    def test_a_barrier_outside_the_workspace_is_refused(self, workspace):
        """A '..' segment is not a key of the workspace, even with its prefix."""
        latest = RepoLatest(workspace.workspace.joinpath('..').joinpath('latest.json'))
        local = LocalGeneration(workspace.workspace, latest=latest)

        with pytest.raises(ValueError, match='not a file of the workspace'):
            local.barrier_key


class TestLocalGeneration:
    """One instance is a snapshot: it reads and digests each file once."""

    @pytest.mark.trio
    async def test_warmup_reads_the_whole_generation(self, workspace):
        """Every published file and the contract are readable in the block."""
        local = LocalGeneration(workspace.workspace, workspace.latest)
        async with warming(local):
            expected = dict(workspace.files)
            expected[BARRIER_KEY] = (
                workspace.version.encode() + bytes.fromhex(workspace.checksum))
            expected[MANIFEST_KEY] = workspace.path(MANIFEST_KEY).atomic_read_bytes()
            for relative, data in expected.items():
                item = await local.item(relative)
                assert item.relative == relative
                assert item.size == len(data)
                assert item.md5 == hashlib.md5(data).hexdigest()
                assert item.file.endswith(relative.rpartition('/')[2])

    @pytest.mark.trio
    async def test_the_block_only_waits_for_the_record(self, workspace, monkeypatch):
        """Entering the block validates the record and reads no content file.

        The barrier and the contract head the warmup queue, so they are the
        first files handed to a reader: the caller awaits their decisions when
        it needs them, not when it opens the generation.
        """
        reads = []
        real = local_module.md5_local

        async def spy(path):
            reads.append(PathStr.new(str(path)).name)
            return await real(path)

        monkeypatch.setattr(local_module, 'md5_local', spy)
        local = LocalGeneration(workspace.workspace, workspace.latest)
        async with warming(local):
            assert reads == []
            assert (await local.item(BARRIER_KEY)).relative == BARRIER_KEY
            assert (await local.item(MANIFEST_KEY)).relative == MANIFEST_KEY

    @pytest.mark.trio
    async def test_the_barrier_and_contract_do_not_wait_for_the_content(
            self, workspace, monkeypatch):
        """The two files the body decides on first are read before the content.

        With one reader the queue is read strictly in order: a content file
        held open blocks the rest of the queue, but the barrier and the
        contract are already read and the body can start its decisions while
        the content keeps reading in the background.
        """
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        real = local_module.md5_local
        reading = trio.Event()
        release = trio.Event()

        async def slow(path):
            if PathStr.new(str(path)).name == 'full.pack':
                reading.set()
                await release.wait()
            return await real(path)

        monkeypatch.setattr(local_module, 'md5_local', slow)
        async with warming(local):
            await reading.wait()
            with trio.fail_after(5):
                assert (await local.item(BARRIER_KEY)).relative == BARRIER_KEY
                assert (await local.item(MANIFEST_KEY)).relative == MANIFEST_KEY
            release.set()

    @pytest.mark.trio
    async def test_the_barrier_and_contract_are_claimed_first(self, workspace, monkeypatch):
        """One reader takes the queue in order: barrier, contract, then content.

        With a single reader there is no scheduler to hand the order to, so the
        reads follow the queue: the two files the body decides on first, then
        the published content in manifest order.
        """
        reads = []
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        real = local._read

        async def spy(relative):
            reads.append(relative)
            return await real(relative)

        monkeypatch.setattr(local, '_read', spy)
        async with warming(local):
            for relative in ALL_FILES:
                await local.item(relative)
        # the reads are serial, so the block sees the queue in its order
        assert reads == [
            'packrepo/latest.pack',
            'manifest.json',
            'packrepo/aaaaaaaa/full.pack',
            'packrepo/aaaaaaaa/update_00000001.pack',
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        ]

    @pytest.mark.trio
    async def test_warmup_is_idempotent(self, workspace, monkeypatch):
        """A second mirror warms the same generation up without reading again."""
        calls = count_digests(monkeypatch)
        local = LocalGeneration(workspace.workspace, workspace.latest)
        async with warming(local):
            for relative in ALL_FILES:
                await local.item(relative)
        async with warming(local, expect_log=False):
            for relative in ALL_FILES:
                await local.item(relative)
        assert len(calls) == GENERATION_FILES
        assert len(set(calls)) == GENERATION_FILES

    @pytest.mark.trio
    async def test_the_warmup_logs_its_completion_once(self, workspace):
        """The whole generation read logs one line; a later start logs none."""
        local = LocalGeneration(workspace.workspace, workspace.latest)
        with logger.mock_capture_writer() as capture:
            async with warming(local, expect_log=False):
                for relative in ALL_FILES:
                    await local.item(relative)
            async with warming(local, expect_log=False):
                for relative in ALL_FILES:
                    await local.item(relative)
        assert capture.concat() == 'INFO | Update warmup done\n'

    @pytest.mark.trio
    async def test_a_cancelled_read_is_queued_again(self, workspace, monkeypatch):
        """A run that fails while the content is read does not lose the file.

        A failure in the block cancels the content reads of that run. The next
        run of the same channel finds those slots unread and queues them again,
        while the record it already has costs nothing.
        """
        calls = count_digests(monkeypatch)
        # one reader: the block fails after the head of the queue is read, so the
        # rest of the queue is still unread when the run is cancelled
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)

        class Boom(Exception):
            pass

        with pytest.raises(BaseException):
            async with warming(local):
                raise Boom('the mirror refused the run')
        assert len(calls) < GENERATION_FILES
        async with warming(local):
            for relative in ALL_FILES:
                await local.item(relative)
        # the read that was in flight when the block failed runs again: its
        # digest may have run, but its slot was never settled
        assert len(set(calls)) == GENERATION_FILES
        assert len(calls) <= GENERATION_FILES + 1

    @pytest.mark.trio
    async def test_a_slow_file_does_not_hold_up_the_others(self, workspace, monkeypatch):
        """One reader per file in flight: a slow file blocks only its own slot.

        The pack is held open by the test and the wheel is read by another
        reader at the same time: awaiting the wheel does not wait for the pack,
        which is what the concurrency of the reads buys.
        """
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=2)
        real = local_module.md5_local
        reading = trio.Event()
        release = trio.Event()

        async def slow(path):
            if PathStr.new(str(path)).name == 'full.pack':
                reading.set()
                await release.wait()
            return await real(path)

        monkeypatch.setattr(local_module, 'md5_local', slow)
        async with warming(local):
            await reading.wait()
            with trio.fail_after(5):
                item = await local.item(WHEEL)
            assert item.size == len(workspace.files[WHEEL])
            release.set()

    @pytest.mark.trio
    async def test_a_missing_file_fails_its_waiter_only(self, workspace):
        """One file that is gone is a skip of that file, not of the generation."""
        workspace.remove(WHEEL)
        local = LocalGeneration(workspace.workspace, workspace.latest)
        async with warming(local):
            with pytest.raises(SkipChannel) as caught:
                await local.item(WHEEL)
            assert 'missing on the disk' in str(caught.value)
            assert (await local.item(FULL_PACK)).size

    @pytest.mark.trio
    async def test_an_unknown_key_is_a_bug(self, workspace):
        """A key the warmup did not queue is a KeyError, not a state of the disk.

        Both lists come from the manifest, so a key that one has and the other
        does not is a bug of the flow: it must not be silently read here.
        """
        local = LocalGeneration(workspace.workspace, workspace.latest)
        async with warming(local):
            with pytest.raises(KeyError):
                await local.item('wheel/not/in/the/manifest.whl')

    @pytest.mark.trio
    async def test_the_record_is_validated_before_the_first_request(self, workspace,
                                                                    credentials_env):
        """A broken generation is refused without a single request.

        The record is the first thing a run reads, so a workspace without one
        never reaches the remote: no listing, no HEAD, no PUT.
        """
        workspace.remove('manifest.json')
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest), store, remote_name=REMOTE)
        with logger.mock_capture_writer() as capture:
            try:
                result = await upload.run()
            finally:
                await store.aclose()
        assert result.status == STATUS_SKIPPED
        assert credentials_env.requests == []
        assert capture.concat() == """\
INFO | [cos-main] LmeSzinc_Repo_master: skipped, manifest.json is not there yet
"""

    @pytest.mark.trio
    async def test_a_missing_manifest_is_a_skip(self, workspace):
        """The guard runs once per instance and refuses a broken generation."""
        workspace.remove('manifest.json')
        local = LocalGeneration(workspace.workspace, workspace.latest)
        with pytest.raises(SkipChannel) as caught:
            async with warming(local):
                pass
        assert 'not there yet' in str(caught.value)

    @pytest.mark.trio
    async def test_the_barrier_and_contract_head_the_queue(self, workspace, monkeypatch):
        """The head of the queue is the first file handed to a reader.

        The barrier and the contract head the queue, then the content in
        manifest order: the first `item()` of the caller waits for two files
        instead of for the whole disk. One reading task per file would read the
        queue backwards, because trio runs the tasks a nursery starts in the
        reverse of the order they were started.
        """
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        real = local._read
        order = []

        async def spy(relative):
            order.append(relative)
            return await real(relative)

        monkeypatch.setattr(local, '_read', spy)
        async with warming(local):
            for relative in list(workspace.files) + [MANIFEST_KEY]:
                await local.item(relative)
        # every file is read once: the barrier and the contract first, then the
        # published content in manifest order
        expected = [BARRIER_KEY, MANIFEST_KEY] + sorted(set(workspace.files) - {BARRIER_KEY})
        assert order == expected


class TestOncePerChannel:
    """Every mirror of a channel shares the generation of the channel."""

    @pytest.mark.trio
    async def test_two_remotes_digest_the_generation_once(self, workspace, credentials_env,
                                                         run_dir, monkeypatch):
        """Three files, the barrier and the contract: five digests for two hosts.

        Without the shared generation the second host reads and digests the same
        five files again; with it the digest of a generation costs one pass over
        the channel, whatever the number of mirrors.
        """
        prewarm_upload_runs(monkeypatch)
        config = write_config(
            run_dir, make_model({
                REMOTE: make_remote(Concurrency=1),
                'backup': make_remote(Concurrency=1),
            }))
        calls = count_digests(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(
                config, client=credentials_env.client(), concurrency=1).run()
        assert [result.status for result in results] == [STATUS_OK, STATUS_OK]
        assert len(calls) == GENERATION_FILES
        assert len(set(calls)) == GENERATION_FILES
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   PUT     5/5      353.00B manifest.json  manifest
------------------------------ PUBLISH LMESZINC_REPO_MASTER -> BACKUP ------------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> BACKUP
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update sync
INFO |   SAME    1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   SAME    2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   SAME    3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [backup] LmeSzinc_Repo_master: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)
INFO |   SAME    4/5       28.00B packrepo/latest.pack  barrier
INFO |   SAME    5/5      353.00B manifest.json  manifest
"""

    @pytest.mark.trio
    async def test_the_run_holds_one_generation(self, workspace, credentials_env, run_dir):
        """`UploadRun.local` is the snapshot every channel of the run awaits."""
        config = write_config(run_dir)
        run = UploadRun(config, client=credentials_env.client())
        assert isinstance(run.local, LocalGeneration)
        assert run.local.workspace.name == CHANNEL

    @pytest.mark.trio
    async def test_a_channel_shares_the_generation_it_is_given(self, workspace,
                                                               credentials_env):
        """A channel publishes the generation it was handed, it does not read one."""
        local = LocalGeneration(workspace.workspace, workspace.latest, concurrency=1)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        await prewarm(local)
        try:
            with logger.mock_capture_writer() as capture:
                result = await ChannelUpload(
                    local, store, remote_name=REMOTE, concurrency=1).run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        assert result.uploaded == len(workspace.files) + 2
        # every file of the report was read through this instance
        assert set(local._slots) == set(workspace.files) | {BARRIER_KEY, MANIFEST_KEY}
        assert capture.concat() == """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   PUT     5/5      353.00B manifest.json  manifest
"""

    @pytest.mark.trio
    async def test_a_broken_generation_skips_every_remote(self, workspace, credentials_env,
                                                          run_dir):
        """One broken workspace is a skip of the channel, not a failed mirror."""
        workspace.remove('packrepo/latest.pack')
        config = write_config(
            run_dir, make_model({REMOTE: make_remote(), 'backup': make_remote()}))
        with logger.mock_capture_writer() as capture:
            results = await UploadRun(config, client=credentials_env.client()).run()
        assert [result.status for result in results] == [STATUS_SKIPPED, STATUS_SKIPPED]
        assert all('latest.pack' in result.reason for result in results)
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | [cos-main] LmeSzinc_Repo_master: skipped, packrepo/latest.pack is not there yet
------------------------------ PUBLISH LMESZINC_REPO_MASTER -> BACKUP ------------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> BACKUP
INFO | [backup] LmeSzinc_Repo_master: skipped, packrepo/latest.pack is not there yet
"""
