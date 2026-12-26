"""
The concurrency of the flow, and the promise that local IO stays off the loop.

Two properties are checked here that no other test states:

- an upload and a cleanup run several transfers at once, and never more than the
  cap of the tool (common.MAX_CONCURRENCY, 16). A mirror round trip is dominated
  by the latency of the request, so one at a time would waste it; more than the
  cap only moves the queue into the connection pool;
- the local reads of a generation (stat, MD5, the walk of the workspace) run in
  worker threads. A synchronous call inside a coroutine stalls every other
  transfer of the run, which is exactly what this suite would not notice.
"""

import re
import threading

import pytest
import trio
import trio.testing

from alasio.deploy_dev.pack_server.publish.channel import STATUS_OK, ChannelUpload
from alasio.deploy_dev.pack_server.publish.common import MANIFEST_KEY, MAX_CONCURRENCY
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BARRIER_KEY, CHANNEL, REMOTE_PREFIX, age_objects, fill, make_remote, make_store
)

pytestmark = [
    pytest.mark.parallel,
]

PREFIX = f'{REMOTE_PREFIX}/{CHANNEL}/'
GRACE = 3600

# every file of the fixture generation, the contract included
ALL_FILES = (
    BARRIER_KEY,
    MANIFEST_KEY,
    'packrepo/aaaaaaaa/full.pack',
    'packrepo/aaaaaaaa/update_00000001.pack',
    'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
)

# the files a generation of this test holds: more than the cap, so a run that
# serialises them is visible, and small, so the test stays fast
FILE_COUNT = 20


def many_files():
    """
    Returns:
        dict: Relative key -> bytes, FILE_COUNT files of the same size
    """
    return {
        'packrepo/aaaaaaaa/w%02d.pack' % index: b'content %02d' % index
        for index in range(FILE_COUNT)
    }


def count_in_flight(store, method):
    """
    Wrap one method of a store so the test sees how many calls overlap.

    Args:
        store (ObjectStore): The store to instrument
        method (str): Name of the method to wrap

    Returns:
        dict: {'peak': int, 'calls': int}, filled as the calls happen
    """
    stats = {'peak': 0, 'calls': 0, 'now': 0}
    original = getattr(store, method)

    async def counted(*args, **kwargs):
        stats['now'] += 1
        stats['calls'] += 1
        stats['peak'] = max(stats['peak'], stats['now'])
        try:
            # a request always waits; the in-process service answers without a
            # single checkpoint of the scheduler, so the yield is put here to
            # make a fake transfer overlap the way a real one does
            await trio.sleep(0)
            return await original(*args, **kwargs)
        finally:
            stats['now'] -= 1

    setattr(store, method, counted)
    return stats


def normalize_log(text):
    """Normalize the progress numbers and order of a concurrent log."""
    return sorted(
        re.sub(r'(\b(?:PUT|SAME|DEL))\s+\d+/', r'\1 #/', line)
        for line in text.splitlines()
    )


def assert_log_complete(capture, expected):
    """Assert the complete log, allowing concurrent ordering and numbering."""
    assert normalize_log(capture.concat()) == normalize_log(expected)


def first_upload_log():
    """Complete log of the first upload of the fixture generation."""
    return """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update warmup done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   PUT     5/5      353.00B manifest.json  manifest
"""


def retire_log():
    """Complete log of a run that retires twenty old files."""
    lines = [
        'INFO | Update publish',
        f'INFO |   LIST    1/1              {CHANNEL}',
        'INFO | Update listing done',
        'INFO | Update warmup done',
        'INFO | Update sync',
        'INFO |   SAME    1/25      21.00B packrepo/aaaaaaaa/full.pack',
        'INFO |   SAME    2/25      11.00B packrepo/aaaaaaaa/update_00000001.pack',
        'INFO |   SAME    3/25      11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        f'INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 0 to upload (0.00B), 5 unchanged, 20 to retire (60.00B)',
        'INFO |   SAME    4/25      28.00B packrepo/latest.pack  barrier',
        'INFO |   SAME    5/25     353.00B manifest.json  manifest',
        '----------------------------------- CLEANUP LMESZINC_REPO_MASTER -----------------------------------',
        'INFO | CLEANUP LMESZINC_REPO_MASTER',
    ]
    for index in range(FILE_COUNT):
        lines.append(
            f'INFO |   DEL     {index + 6}/25       3.00B old/w{index:02d}.pack')
    return '\n'.join(lines) + '\n'


class TestUploadConcurrency:
    """The content files of a generation are written a few at a time."""

    @pytest.mark.trio
    async def test_uploads_run_in_parallel_up_to_the_cap(self, workspace, credentials_env):
        """Twenty files reach the mirror, never more than sixteen at once."""
        workspace.write('aaaaaaaa', many_files())
        remote = make_remote(Concurrency=MAX_CONCURRENCY)
        store = make_store(remote, CHANNEL, credentials_env)
        stats = count_in_flight(store.api, '_put_attempt')
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY), store,
            remote_name='cos-main', concurrency=MAX_CONCURRENCY)
        try:
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        assert_log_complete(capture, """\
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_Repo_master
INFO | Update listing done
INFO | Update warmup done
INFO | Update sync
INFO |   PUT     1/22      10.00B packrepo/aaaaaaaa/w00.pack
INFO |   PUT     2/22      10.00B packrepo/aaaaaaaa/w01.pack
INFO |   PUT     3/22      10.00B packrepo/aaaaaaaa/w02.pack
INFO |   PUT     4/22      10.00B packrepo/aaaaaaaa/w03.pack
INFO |   PUT     5/22      10.00B packrepo/aaaaaaaa/w04.pack
INFO |   PUT     6/22      10.00B packrepo/aaaaaaaa/w05.pack
INFO |   PUT     7/22      10.00B packrepo/aaaaaaaa/w06.pack
INFO |   PUT     8/22      10.00B packrepo/aaaaaaaa/w07.pack
INFO |   PUT     9/22      10.00B packrepo/aaaaaaaa/w08.pack
INFO |   PUT    10/22      10.00B packrepo/aaaaaaaa/w09.pack
INFO |   PUT    11/22      10.00B packrepo/aaaaaaaa/w10.pack
INFO |   PUT    12/22      10.00B packrepo/aaaaaaaa/w11.pack
INFO |   PUT    13/22      10.00B packrepo/aaaaaaaa/w12.pack
INFO |   PUT    14/22      10.00B packrepo/aaaaaaaa/w13.pack
INFO |   PUT    15/22      10.00B packrepo/aaaaaaaa/w14.pack
INFO |   PUT    16/22      10.00B packrepo/aaaaaaaa/w15.pack
INFO |   PUT    17/22      10.00B packrepo/aaaaaaaa/w16.pack
INFO |   PUT    18/22      10.00B packrepo/aaaaaaaa/w17.pack
INFO |   PUT    19/22      10.00B packrepo/aaaaaaaa/w18.pack
INFO |   PUT    20/22      10.00B packrepo/aaaaaaaa/w19.pack
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 22 to upload (1.09KB), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT    21/22      28.00B packrepo/latest.pack  barrier
INFO |   PUT    22/22     892.00B manifest.json  manifest
""")
        assert result.status == STATUS_OK
        assert stats['calls'] == FILE_COUNT + 2, stats  # files, barrier, manifest
        assert stats['peak'] == MAX_CONCURRENCY, stats
        assert len(credentials_env.objects) == FILE_COUNT + 2, stats  # and the barrier

    @pytest.mark.trio
    async def test_put_lines_follow_the_writes_in_flight(
            self, workspace, credentials_env, monkeypatch):
        """A queued PUT prints its line only once the upload request starts.

        Every file is printed once, but the lines are paced by the requests in
        flight: the line is written by the store right before the PUT is sent,
        so a put held before it enters the store prints nothing.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest, 2), store,
            remote_name='cos-main', concurrency=2)
        original_put = store.put
        started = []
        both_started = trio.Event()
        release = trio.Event()

        async def gated_put(relative, *args, **kwargs):
            started.append(relative)
            if len(started) == 2:
                both_started.set()
            await release.wait()
            return await original_put(relative, *args, **kwargs)

        monkeypatch.setattr(store, 'put', gated_put)
        results = []
        try:
            with logger.mock_capture_writer() as capture:
                with trio.fail_after(5):
                    async with trio.open_nursery() as nursery:
                        async def run():
                            results.append(await upload.run())

                        nursery.start_soon(run)
                        await both_started.wait()
                        await trio.testing.wait_all_tasks_blocked()
                        lines = [
                            line for line in capture.concat().splitlines()
                            if '|   PUT ' in line]
                        assert lines == [], capture.concat()
                        release.set()
        finally:
            await store.aclose()
        assert results[0].status == STATUS_OK
        assert results[0].uploaded == 5
        lines = [
            line for line in capture.concat().splitlines()
            if '|   PUT ' in line]
        assert len(lines) == 5, capture.concat()
        entries = [
            int(number) for number in re.findall(r'\bPUT\s+(\d+)/5\b', capture.concat())]
        assert entries == [1, 2, 3, 4, 5]

    @pytest.mark.trio
    async def test_the_cap_is_clamped(self, workspace, credentials_env):
        """A config that asks for more than the cap gets the cap."""
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        try:
            assert ChannelUpload(
                LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY), store, concurrency=64
            ).concurrency == MAX_CONCURRENCY
            assert ChannelUpload(
                LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY), store, concurrency=0
            ).concurrency == 1
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_local_digest_and_the_listing_overlap(self, workspace, credentials_env,
                                                           monkeypatch):
        """The record is validated before the first request, the content reads overlap it.

        The listing refuses to answer until a content file has started, and a
        content file refuses to read until the listing has started: a serial
        implementation (digest everything, then ask the mirror, or the reverse)
        deadlocks here instead of passing. The record is on the disk before the
        listing is sent, so a broken generation never reaches the remote.
        """
        remote = make_remote()
        store = make_store(remote, CHANNEL, credentials_env)
        local = LocalGeneration(workspace.workspace, workspace.latest)
        upload = ChannelUpload(local, store, remote_name='cos-main')
        listing_started = trio.Event()
        read_started = trio.Event()
        original_list = store.list
        original_read = local._read

        async def list_objects(on_progress=None):
            # the record is read and checked before the remote is asked anything
            assert 'record' in local.__dict__
            listing_started.set()
            with trio.fail_after(5):
                await read_started.wait()
            return await original_list()

        async def read(relative):
            if relative not in (BARRIER_KEY, MANIFEST_KEY):
                read_started.set()
                with trio.fail_after(5):
                    await listing_started.wait()
            return await original_read(relative)

        monkeypatch.setattr(store, 'list', list_objects)
        monkeypatch.setattr(local, '_read', read)
        try:
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        assert_log_complete(capture, """\
INFO | Update publish
INFO | Update listing done
INFO | Update warmup done
INFO | Update sync
INFO |   PUT     1/5       21.00B packrepo/aaaaaaaa/full.pack
INFO |   PUT     2/5       11.00B packrepo/aaaaaaaa/update_00000001.pack
INFO |   PUT     3/5       11.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 5 to upload (424.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       28.00B packrepo/latest.pack  barrier
INFO |   PUT     5/5      353.00B manifest.json  manifest
""")
        assert result.status == STATUS_OK


class TestRetireConcurrency:
    """The keys of a retired generation are deleted a few at a time."""

    @pytest.mark.trio
    async def test_the_report_of_a_concurrent_run_is_in_order(self, workspace, credentials_env):
        """The entries of the report are claimed when the line is written.

        A number fixed by the queue of the run would print out of order: the
        tasks of a concurrent run are scheduled by trio, so with every slot
        already warmed up the lines come out in the reverse of the manifest and
        the report stops reading as a progress bar.
        """
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY), store,
            remote_name='cos-main', concurrency=MAX_CONCURRENCY)
        try:
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        assert result.status == STATUS_OK
        entries = [int(m.group(1)) for m in re.finditer(
            r'(?:SAME|PUT)\s+(\d+)/', capture.concat())]
        assert entries == list(range(1, len(entries) + 1))
        assert len(entries) == result.uploaded + result.skipped

    @pytest.mark.trio
    async def test_delete_lines_follow_the_deletes_in_flight(
            self, workspace, credentials_env, monkeypatch):
        """A queued DELETE prints its line only once the delete request starts."""
        with logger.mock_capture_writer() as capture:
            await fill(workspace, credentials_env)
        assert_log_complete(capture, first_upload_log())
        for index in range(FILE_COUNT):
            credentials_env.store_object(
                f'{PREFIX}old/w%02d.pack' % index, b'old', 'application/octet-stream', None)
        age_objects(credentials_env, GRACE + 1)
        store = make_store(make_remote(), CHANNEL, credentials_env)
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest, 2), store,
            remote_name='cos-main', concurrency=2)
        original_delete = store.delete
        started = []
        both_started = trio.Event()
        release = trio.Event()

        async def gated_delete(relative, *args, **kwargs):
            started.append(relative)
            if len(started) == 2:
                both_started.set()
            await release.wait()
            return await original_delete(relative, *args, **kwargs)

        monkeypatch.setattr(store, 'delete', gated_delete)
        results = []
        first_number = len(workspace.files) + 3
        try:
            with logger.mock_capture_writer() as capture:
                with trio.fail_after(5):
                    async with trio.open_nursery() as nursery:
                        async def run():
                            results.append(await upload.run())

                        nursery.start_soon(run)
                        await both_started.wait()
                        await trio.testing.wait_all_tasks_blocked()
                        lines = [
                            line for line in capture.concat().splitlines()
                            if '|   DEL ' in line]
                        assert lines == [], capture.concat()
                        release.set()
        finally:
            await store.aclose()
        assert_log_complete(capture, retire_log())
        assert results[0].status == STATUS_OK
        assert results[0].deleted == FILE_COUNT
        lines = [
            line for line in capture.concat().splitlines()
            if '|   DEL ' in line]
        assert len(lines) == FILE_COUNT, capture.concat()
        entries = [
            int(number) for number in re.findall(r'\bDEL\s+(\d+)/', capture.concat())]
        assert entries == list(range(first_number, first_number + FILE_COUNT))

    @pytest.mark.trio
    async def test_deletes_run_in_parallel_up_to_the_cap(self, workspace, credentials_env):
        """Twenty leftovers are removed, never more than sixteen at once."""
        with logger.mock_capture_writer() as capture:
            await fill(workspace, credentials_env)
        assert_log_complete(capture, first_upload_log())
        for index in range(FILE_COUNT):
            credentials_env.store_object(
                f'{PREFIX}old/w%02d.pack' % index, b'old', 'application/octet-stream', None)
        age_objects(credentials_env, GRACE + 1)
        remote = make_remote(Concurrency=MAX_CONCURRENCY)
        store = make_store(remote, CHANNEL, credentials_env)
        # the single-shot client request runs inside the API limiter, so the
        # wrapper sees the requests that were actually allowed to start
        stats = count_in_flight(store.api._client, 'request_once')
        upload = ChannelUpload(
            LocalGeneration(workspace.workspace, workspace.latest, MAX_CONCURRENCY), store,
            remote_name='cos-main', concurrency=MAX_CONCURRENCY)
        try:
            with logger.mock_capture_writer() as capture:
                result = await upload.run()
        finally:
            await store.aclose()
        assert_log_complete(capture, retire_log())
        assert result.status == STATUS_OK, result
        assert result.deleted == FILE_COUNT, result
        assert stats['peak'] == MAX_CONCURRENCY, stats
        assert not [key for key in credentials_env.objects if '/old/' in key], sorted(
            credentials_env.objects)


class TestLocalIo:
    """The local files of a generation are read off the event loop."""

    @pytest.mark.trio
    async def test_the_local_digest_runs_in_a_worker_thread(self, workspace, monkeypatch):
        """The MD5 of a file is computed from a worker thread.

        Reading the file is the check that it exists, so this is the only
        local read of the uploader: a synchronous call inside a coroutine
        stalls every other transfer of the run.
        """
        import builtins

        loop_thread = threading.current_thread()
        threads = []
        real_open = builtins.open

        def spy(*args, **kwargs):
            threads.append(threading.current_thread())
            return real_open(*args, **kwargs)

        monkeypatch.setattr(builtins, 'open', spy)
        item = await LocalGeneration(workspace.workspace, workspace.latest)._read(
            'packrepo/aaaaaaaa/full.pack')

        assert item.size > 0
        assert threads
        assert all(thread is not loop_thread for thread in threads)

    @pytest.mark.trio
    async def test_every_published_file_is_opened_once(self, workspace, monkeypatch):
        """One pass over the manifest: no stat() sweep in front of the digests.

        Reading the file is the check that it exists, so a generation of N files
        costs N opens. A pass of stat() calls first would open the same tree
        twice and would still race with a file that disappears between them.
        """
        import builtins

        opened = []
        real_open = builtins.open

        def spy(file, *args, **kwargs):
            opened.append(PathStr.new(str(file)).name)
            return real_open(file, *args, **kwargs)

        local = LocalGeneration(workspace.workspace, workspace.latest)
        # the record is read before the spy: the test is about the files of the
        # generation, not about the two files that name it
        await local.prepare()
        monkeypatch.setattr(builtins, 'open', spy)
        # the warmup logs when it is done: the capture writer keeps that line
        # off the disk, so the spy sees the files of the generation only
        with logger.mock_capture_writer():
            async with trio.open_nursery() as nursery:
                local.start(nursery)
                for relative in ALL_FILES:
                    await local.item(relative)

        assert sorted(opened) == sorted(
            PathStr.new(relative).name for relative in ALL_FILES)
