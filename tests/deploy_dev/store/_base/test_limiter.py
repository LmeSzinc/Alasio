"""
Tests for Limiter: the per-operation trio.CapacityLimiter mapping.

Every operation of a store has its own limiter, so a slow operation holds only
its own places; the caller enters the limiter of the operation with
`async with limiter.get(name):`.
"""

import pytest
import trio

from alasio.deploy_dev.store._base import Limiter


class TestLimiter:
    """Construction, lookup and use as an async context manager."""

    def test_get_returns_one_limiter_per_operation(self):
        """Each operation has its own limit of its capacity limiters."""
        limiter = Limiter({'default': 4, 'upload': 2, 'propfind': 8})
        assert limiter.limits == {'default': 4, 'upload': 2, 'propfind': 8}
        assert limiter.default_limit == 4
        upload = limiter.get('upload')
        propfind = limiter.get('propfind')
        assert upload is not propfind
        assert upload.total_tokens == 2
        assert propfind.total_tokens == 8
        assert isinstance(limiter.get_default(), trio.CapacityLimiter)

    def test_a_default_only_mapping_is_the_channel_lock_alone(self):
        """A mapping with only the default entry has no operation limits."""
        limiter = Limiter({'default': 3})
        assert limiter.limits == {'default': 3}
        assert limiter.default_limit == 3
        assert limiter.get_default().total_tokens == 3
        assert limiter.get('default') is limiter.get_default()
        with pytest.raises(KeyError, match='unknown operation: "upload"'):
            limiter.get('upload')

    def test_overrides_update_operation_and_channel_limits(self):
        """Overrides update the base mapping and reject unknown operations."""
        limiter = Limiter(
            {'default': 8, 'upload': 2, 'propfind': 8},
            overrides={'upload': 1, 'default': 4})
        assert limiter.limits == {'default': 4, 'upload': 1, 'propfind': 8}
        assert limiter.default_limit == 4
        assert limiter.get('upload').total_tokens == 1
        assert limiter.get_default().total_tokens == 4
        integer = Limiter({'default': 8, 'upload': 2}, overrides=3)
        assert integer.limits == {'default': 3, 'upload': 2}
        assert integer.default_limit == 3
        with pytest.raises(ValueError, match='unknown operations'):
            Limiter({'default': 8, 'upload': 2}, overrides={'delete': 1})
        with pytest.raises(ValueError, match='concurrency'):
            Limiter({'default': 8, 'upload': 2}, overrides='many')
        with pytest.raises(ValueError, match='concurrency'):
            Limiter({'default': 8, 'upload': 2}, overrides=True)

    def test_get_unknown_operation(self):
        """An operation without a limiter is an error."""
        limiter = Limiter({'default': 4, 'upload': 2})
        with pytest.raises(KeyError, match='unknown operation: "delete"'):
            limiter.get('delete')

    @pytest.mark.parametrize('limits, name, expected', [
        ({'default': 4, 'upload': 2, 'propfind': 8}, 'upload', 2),
        ({'default': 4, 'upload': 2, 'propfind': 8}, 'propfind', 4),
        ({'default': 4, 'upload': 2, 'propfind': 8}, 'default', 4),
        ({'default': 1, 'upload': 5}, 'upload', 1),
        ({'default': 5, 'upload': 5}, 'upload', 5),
    ])
    def test_get_concurrency_is_bounded_by_the_channel_limit(self, limits, name, expected):
        """The effective concurrency is the smaller of the operation and channel limits."""
        assert Limiter(limits).get_concurrency(name) == expected

    def test_get_concurrency_reflects_overrides(self):
        """Overrides update the effective concurrency of the operation."""
        limiter = Limiter(
            {'default': 8, 'upload': 2}, overrides={'upload': 6, 'default': 3})
        assert limiter.get_concurrency('upload') == 3
        assert limiter.get_concurrency('default') == 3

    def test_get_concurrency_unknown_operation(self):
        """An operation without a limiter has no effective concurrency."""
        limiter = Limiter({'default': 4, 'upload': 2})
        with pytest.raises(KeyError, match='unknown operation: "delete"'):
            limiter.get_concurrency('delete')

    @pytest.mark.parametrize('limits', [
        3,
        ['upload'],
        'upload',
        {},
        {'upload': 2},
        {'default': 0},
        {'default': -1},
        {'default': 'many'},
        {'default': True},
        {'default': 4, 'upload': 0},
        {'default': 4, 'upload': -1},
        {'default': 4, 'upload': 'many'},
        {'default': 4, 'upload': None},
    ])
    def test_invalid_limits_are_refused(self, limits):
        """A non-mapping, a missing default or a bad limit is refused."""
        with pytest.raises(ValueError, match='concurrency'):
            Limiter(limits)

    def test_limits_are_copied_and_normalized(self):
        """The input mapping can be changed after construction without effect."""
        limits = {'default': 4, 'upload': 2}
        limiter = Limiter(limits)
        limits['upload'] = 9
        limits['delete'] = 3
        assert limiter.limits == {'default': 4, 'upload': 2}
        assert limiter.get('upload').total_tokens == 2
        with pytest.raises(KeyError):
            limiter.get('delete')

    def test_get_default_returns_the_channel_limiter(self):
        """The default limiter is the global lock of the channel."""
        limiter = Limiter({'default': 4, 'upload': 2, 'propfind': 8})
        default = limiter.get_default()
        assert isinstance(default, trio.CapacityLimiter)
        assert default.total_tokens == 4
        assert limiter.default_limit == 4
        assert limiter.get('default') is default
        assert limiter.get('upload').total_tokens == 2
        assert limiter.get_default() is default

    def test_the_default_entry_sets_the_channel_limit(self):
        """The default entry of the channel dictionary is the global lock."""
        limiter = Limiter({'default': 5, 'upload': 2})
        assert limiter.get_default().total_tokens == 5
        assert limiter.get('default') is limiter.get_default()
        assert limiter.limits == {'default': 5, 'upload': 2}
        with pytest.raises(ValueError, match='default'):
            Limiter({'upload': 2})

    @pytest.mark.trio
    async def test_operations_use_their_own_limiter(self):
        """Holding the upload limiter does not hold the propfind limiter."""
        limiter = Limiter({'default': 4, 'upload': 1, 'propfind': 1})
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
        limiter = Limiter({'default': 4, 'upload': 1})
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

    @pytest.mark.trio
    async def test_the_default_limiter_bounds_every_operation(self):
        """The channel lock is acquired by get() itself, across operations."""
        limiter = Limiter({'default': 1, 'upload': 5, 'propfind': 5})
        entered = trio.Event()
        release = trio.Event()
        second = trio.Event()

        async def holder():
            async with limiter.get('upload'):
                entered.set()
                await release.wait()

        async def waiter():
            async with limiter.get('propfind'):
                second.set()

        async with trio.open_nursery() as nursery:
            nursery.start_soon(holder)
            await entered.wait()
            nursery.start_soon(waiter)
            await trio.sleep(0)
            # the operation budget has a free place, the channel lock has not
            assert not second.is_set()
            release.set()
            with trio.fail_after(1):
                await second.wait()
        assert limiter.get_default().borrowed_tokens == 0
        assert limiter.get('upload').borrowed_tokens == 0
        assert limiter.get('propfind').borrowed_tokens == 0
