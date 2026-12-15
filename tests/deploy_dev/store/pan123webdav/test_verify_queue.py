"""
Tests for the scheduling primitives of the two-sided batch proof.

VerifyQueue pre-splits the candidates of one batch into the list both channels
take from (largest first for WebDAV) and the list of requests the direct link
may read back (smallest first). WorkerReady holds the start barrier of the two
worker pools and BatchState the counters and breaker state of a batch.
"""

import pytest
import trio
import trio.testing

from alasio.deploy_dev.store import ObjectInfo, VerifyRequest
from alasio.deploy_dev.store.pan123webdav.verify_queue import BatchState, VerifyQueue, WorkerReady

pytestmark = [
    pytest.mark.parallel,
]


class TestVerifyQueue:
    """The pre-split candidate lists the two proof channels take from."""

    @staticmethod
    def make(relative, size):
        """
        One request with a listing size.

        Args:
            relative (str): Relative key of the object
            size (int): Size the listing reports

        Returns:
            VerifyRequest: The request
        """
        return VerifyRequest(
            relative=relative,
            info=ObjectInfo(size=size, last_modified=0.0),
        )

    def test_get_webdav_takes_the_largest(self):
        """WebDAV claims the largest pending request first."""
        requests = [self.make('s', 10), self.make('l', 30), self.make('m', 20)]
        queue = VerifyQueue(requests, max_bytes=100)
        assert queue.get_webdav().relative == 'l'
        assert queue.get_webdav().relative == 'm'
        assert queue.get_webdav().relative == 's'
        assert queue.get_webdav() is None

    def test_get_cdn_takes_the_smallest_eligible(self):
        """The direct link claims the smallest request it may read back."""
        requests = [
            self.make('l', 30),
            self.make('s', 10),
            self.make('m', 20),
            self.make('big', 50),
        ]
        queue = VerifyQueue(requests, max_bytes=25)
        assert queue.get_cdn().relative == 's'
        assert queue.get_cdn().relative == 'm'
        assert queue.get_cdn() is None
        # the objects over the bound are still proven by WebDAV
        assert queue.get_webdav().relative == 'big'
        assert queue.get_webdav().relative == 'l'
        assert queue.get_webdav() is None

    def test_lists_are_split_at_construction(self):
        """The low list holds only the eligible requests, both sorted by size."""
        requests = [
            self.make('l', 30),
            self.make('s', 10),
            self.make('m', 20),
            self.make('big', 50),
        ]
        queue = VerifyQueue(requests, max_bytes=25)
        assert [request.relative for request in queue.high] == ['s', 'm', 'l', 'big']
        assert [request.relative for request in queue.low] == ['s', 'm']

    def test_bound_is_inclusive(self):
        """An object of the bound size is eligible, one byte over is not."""
        queue = VerifyQueue(
            [self.make('at', 10), self.make('over', 11)], max_bytes=10)
        assert [request.relative for request in queue.low] == ['at']

    @pytest.mark.parametrize('relative', ['a%b.bin', 'a#b.bin'])
    def test_keys_the_direct_link_cannot_address_are_not_eligible(self, relative):
        """Keys with '%' or '#' never enter the low list."""
        queue = VerifyQueue(
            [self.make(relative, 5), self.make('ok', 5)], max_bytes=100)
        assert [request.relative for request in queue.low] == ['ok']

    def test_zero_bound_disables_the_direct_link(self):
        """A zero bound leaves the low list empty, even for a zero-byte object."""
        queue = VerifyQueue(
            [self.make('empty', 0), self.make('b', 5)], max_bytes=0)
        assert list(queue.low) == []
        assert queue.get_cdn() is None
        assert queue.get_webdav().relative == 'b'

    def test_both_ends_take_from_one_list(self):
        """A request handed out at one end is gone from the other end."""
        requests = [self.make('a', 10), self.make('b', 20), self.make('c', 30)]
        queue = VerifyQueue(requests, max_bytes=100)
        assert queue.get_cdn().relative == 'a'
        assert queue.get_webdav().relative == 'c'
        assert queue.get_webdav().relative == 'b'
        assert queue.get_cdn() is None
        assert queue.get_webdav() is None

    def test_webdav_skips_requests_claimed_by_cdn(self):
        """A small request claimed by the direct link is not handed to WebDAV."""
        requests = [self.make('a', 10), self.make('b', 20)]
        queue = VerifyQueue(requests, max_bytes=100)
        assert queue.get_cdn().relative == 'a'
        assert queue.get_webdav().relative == 'b'
        assert queue.get_webdav() is None

    def test_ties_keep_the_batch_order(self):
        """Equal sizes are taken in the order the batch gave them."""
        requests = [self.make('a', 10), self.make('b', 10), self.make('c', 10)]
        queue = VerifyQueue(requests, max_bytes=100)
        assert queue.get_webdav().relative == 'c'
        assert queue.get_cdn().relative == 'a'
        assert queue.get_webdav().relative == 'b'


class TestBatchState:
    """The statistics and breaker state shared by the workers of one batch."""

    def test_defaults_are_a_fresh_batch(self):
        """A new batch has no failures, no breaker and no counters."""
        state = BatchState()
        assert state.circuit_open is False
        assert state.consecutive_failures == 0
        assert state.fallback_count == 0
        assert state.last_failure == ''
        assert state.readback_files == 0
        assert state.readback_bytes == 0
        assert state.digest_files == 0

    def test_instances_do_not_share_state(self):
        """Two batches hold independent counters."""
        first = BatchState()
        second = BatchState()
        first.circuit_open = True
        first.readback_files += 3
        assert second.circuit_open is False
        assert second.readback_files == 0


class TestWorkerReady:
    """The start barrier of the two worker pools."""

    @pytest.mark.trio
    async def test_cdn_ready_waits_for_every_worker(self):
        """The direct-link side is ready only after every worker marked."""
        ready = WorkerReady(cdn_workers=2, webdav_workers=1)
        released = trio.Event()

        async def waiter():
            await ready.wait_cdn_ready()
            released.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(waiter)
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            ready.mark_cdn_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            ready.mark_cdn_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert released.is_set()

    @pytest.mark.trio
    async def test_webdav_ready_waits_for_every_worker(self):
        """The WebDAV side is ready only after every worker marked."""
        ready = WorkerReady(cdn_workers=1, webdav_workers=2)
        released = trio.Event()

        async def waiter():
            await ready.wait_webdav_ready()
            released.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(waiter)
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            ready.mark_webdav_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            ready.mark_webdav_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert released.is_set()

    @pytest.mark.trio
    async def test_wait_all_ready_waits_for_both_pools(self):
        """An all-ready waiter is released only once both pools marked."""
        ready = WorkerReady(cdn_workers=1, webdav_workers=1)
        released = trio.Event()

        async def waiter():
            await ready.wait_all_ready()
            released.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(waiter)
            await trio.testing.wait_all_tasks_blocked()
            ready.mark_cdn_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            ready.mark_webdav_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert released.is_set()

    @pytest.mark.trio
    async def test_an_absent_pool_is_ready_from_the_start(self):
        """A pool of zero workers never blocks either side."""
        ready = WorkerReady(cdn_workers=0, webdav_workers=1)
        with trio.fail_after(0.1):
            await ready.wait_cdn_ready()
        ready.mark_webdav_ready()
        with trio.fail_after(0.1):
            await ready.wait_webdav_ready()
            await ready.wait_all_ready()
        only_cdn = WorkerReady(cdn_workers=1, webdav_workers=0)
        with trio.fail_after(0.1):
            await only_cdn.wait_webdav_ready()
        only_cdn.mark_cdn_ready()
        with trio.fail_after(0.1):
            await only_cdn.wait_cdn_ready()
            await only_cdn.wait_all_ready()

    def test_marks_beyond_the_worker_count_raise(self):
        """A pool cannot be marked ready more times than it has workers."""
        ready = WorkerReady(cdn_workers=1, webdav_workers=1)
        ready.mark_cdn_ready()
        with pytest.raises(RuntimeError, match='mark_cdn_ready'):
            ready.mark_cdn_ready()
        ready.mark_webdav_ready()
        with pytest.raises(RuntimeError, match='mark_webdav_ready'):
            ready.mark_webdav_ready()

    @pytest.mark.parametrize('value', [-1, True, False, 1.0, '2', None])
    def test_invalid_worker_counts_raise(self, value):
        """A worker count must be a non-negative integer."""
        with pytest.raises(ValueError, match='cdn_workers'):
            WorkerReady(cdn_workers=value, webdav_workers=1)
        with pytest.raises(ValueError, match='webdav_workers'):
            WorkerReady(cdn_workers=1, webdav_workers=value)

    @pytest.mark.trio
    async def test_instances_do_not_share_state(self):
        """Two batches hold independent barriers."""
        first = WorkerReady(cdn_workers=1, webdav_workers=1)
        second = WorkerReady(cdn_workers=1, webdav_workers=1)
        first.mark_cdn_ready()
        first.mark_webdav_ready()
        with trio.fail_after(0.1):
            await first.wait_all_ready()
        released = trio.Event()

        async def waiter():
            await second.wait_all_ready()
            released.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(waiter)
            await trio.testing.wait_all_tasks_blocked()
            assert not released.is_set()
            second.mark_cdn_ready()
            second.mark_webdav_ready()
            await trio.testing.wait_all_tasks_blocked()
            assert released.is_set()
