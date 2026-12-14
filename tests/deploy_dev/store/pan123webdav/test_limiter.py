"""
Tests for Limiter: the per-operation trio.CapacityLimiter mapping.

Every operation of the WebDAV API has its own limiter, so a slow operation
holds only its own places; the caller enters the limiter of the operation
with `async with limiter.get(name):`.
"""

import pytest
import trio

from alasio.deploy_dev.store.pan123webdav.limiter import Limiter


class TestLimiter:
    """Construction, lookup and use as an async context manager."""

    def test_get_returns_one_capacity_limiter_per_operation(self):
        """Each operation has its own trio.CapacityLimiter of its limit."""
        limiter = Limiter({'upload': 2, 'propfind': 8})
        assert limiter.limits == {'upload': 2, 'propfind': 8}
        upload = limiter.get('upload')
        propfind = limiter.get('propfind')
        assert isinstance(upload, trio.CapacityLimiter)
        assert isinstance(propfind, trio.CapacityLimiter)
        assert upload.total_tokens == 2
        assert propfind.total_tokens == 8
        assert upload is not propfind
        assert limiter.get('upload') is upload

    def test_get_unknown_operation(self):
        """An operation without a limiter is an error."""
        limiter = Limiter({'upload': 2})
        with pytest.raises(KeyError, match='unknown WebDAV operation: "delete"'):
            limiter.get('delete')

    @pytest.mark.parametrize('limits', [
        ['upload'],
        'upload',
        {'upload': 0},
        {'upload': -1},
        {'upload': 'many'},
        {'upload': None},
    ])
    def test_invalid_limits_are_refused(self, limits):
        """A non-mapping or a limit that is not a positive integer is refused."""
        with pytest.raises(ValueError, match='concurrency'):
            Limiter(limits)

    def test_limits_are_copied_and_normalized(self):
        """The input mapping can be changed after construction without effect."""
        limits = {'upload': 2}
        limiter = Limiter(limits)
        limits['upload'] = 9
        limits['delete'] = 3
        assert limiter.limits == {'upload': 2}
        assert limiter.get('upload').total_tokens == 2
        with pytest.raises(KeyError):
            limiter.get('delete')

    @pytest.mark.trio
    async def test_operations_use_their_own_limiter(self):
        """Holding the upload limiter does not hold the propfind limiter."""
        limiter = Limiter({'upload': 1, 'propfind': 1})
        entered = trio.Event()
        release = trio.Event()

        async def holder():
            async with limiter.get('upload'):
                entered.set()
                await release.wait()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(holder)
            await entered.wait()
            # propfind has a limiter of its own and does not wait for upload
            with trio.fail_after(1):
                async with limiter.get('propfind'):
                    pass
            release.set()
        assert limiter.get('upload').borrowed_tokens == 0

    @pytest.mark.trio
    async def test_a_held_operation_blocks_its_own_next_request(self):
        """A second task waits for the place of the same operation."""
        limiter = Limiter({'upload': 1})
        entered = trio.Event()
        release = trio.Event()
        second = trio.Event()

        async def holder():
            async with limiter.get('upload'):
                entered.set()
                await release.wait()

        async def waiter():
            async with limiter.get('upload'):
                second.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(holder)
            await entered.wait()
            nursery.start_soon(waiter)
            await trio.sleep(0)
            assert not second.is_set()
            release.set()
            with trio.fail_after(1):
                await second.wait()
        assert limiter.get('upload').borrowed_tokens == 0
