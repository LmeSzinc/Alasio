"""
Tests for `GameState.cache()`, the values cached on a state class

A property decorated by `GameState.cache()` is computed on the first access and
kept in the instance `__dict__` like a cached_property, until a field of the
state class it depends on changes or the state class is reset, see
`alasio.base.state.StateCache`.
"""
import gc
import weakref

import pytest

from alasio.base.cache import cached_on_game_state
from alasio.base.state import GameStateBase, TaskState

pytestmark = [
    pytest.mark.parallel,
]


class TestCachedOnGameState:
    def test_compute_once_and_reuse(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        value = asset.templates
        assert value == ('cn',)
        assert asset.templates is value
        assert asset.compute_count == 1

    def test_recompute_when_a_field_changes(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        first = asset.templates
        GS.server = 'jp'
        second = asset.templates
        assert second == ('jp',)
        assert second is not first
        assert asset.compute_count == 2

    def test_value_is_a_plain_attribute(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        value = asset.templates
        assert asset.__dict__['templates'] is value
        assert cached_on_game_state.has(asset, 'templates')
        assert cached_on_game_state.get(asset, 'templates') is value

    def test_value_is_dropped_by_the_change(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        assert 'templates' in asset.__dict__
        GS.server = 'jp'
        assert 'templates' not in asset.__dict__
        assert not cached_on_game_state.has(asset, 'templates')

    def test_value_is_released_on_change(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Value:
            pass

        class Asset:
            @GS.cache()
            def value(self):
                return Value()

        asset = Asset()
        ref = weakref.ref(asset.value)
        gc.collect()
        assert ref() is not None

        GS.server = 'jp'
        gc.collect()
        assert ref() is None
        # the asset itself is still alive
        assert isinstance(asset, Asset)

    def test_same_value_write_keeps_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'
            lang: str = 'zh-CN'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        GS.server = 'cn'
        assert cached_on_game_state.has(asset, 'templates')
        assert asset.compute_count == 1

    def test_other_field_change_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'
            lang: str = 'zh-CN'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        GS.lang = 'ja-JP'
        assert not cached_on_game_state.has(asset, 'templates')

    def test_unrelated_state_class_keeps_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class CS(TaskState):
            stage: str = '1'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        CS.stage = '2'
        assert cached_on_game_state.has(asset, 'templates')

    def test_second_state_class_change_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class CS(TaskState):
            stage: str = '1'

        class Asset:
            compute_count = 0

            @GS.cache(CS)
            def value(self):
                self.compute_count += 1
                return GS.server, CS.stage

        asset = Asset()
        assert asset.value == ('cn', '1')
        CS.stage = '2'
        assert asset.value == ('cn', '2')
        GS.server = 'jp'
        assert asset.value == ('jp', '2')
        assert asset.compute_count == 3

    def test_all_instances_are_dropped(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset_a = Asset()
        asset_b = Asset()
        _ = asset_a.templates
        _ = asset_b.templates
        GS.server = 'jp'
        assert not cached_on_game_state.has(asset_a, 'templates')
        assert not cached_on_game_state.has(asset_b, 'templates')

    def test_recomputed_value_is_dropped_again(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        GS.server = 'jp'
        _ = asset.templates
        assert cached_on_game_state.has(asset, 'templates')
        GS.server = 'en'
        assert not cached_on_game_state.has(asset, 'templates')

    def test_instance_is_not_kept_alive(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        ref = weakref.ref(asset)
        del asset
        gc.collect()
        assert ref() is None

    def test_dead_instance_is_skipped_on_change(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        _ = asset.templates
        del asset
        gc.collect()
        # releasing must skip the instance that is gone
        GS.server = 'jp'
        assert GS.server == 'jp'
        assert GS.__cache__._registry == {}

    def test_exception_is_not_cached(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def value(self):
                self.compute_count += 1
                raise ValueError

        asset = Asset()
        with pytest.raises(ValueError):
            _ = asset.value
        assert not cached_on_game_state.has(asset, 'value')

        with pytest.raises(ValueError):
            _ = asset.value
        assert asset.compute_count == 2

    def test_manual_pop_recomputes(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        value = asset.templates
        cached_on_game_state.pop(asset, 'templates')
        assert not cached_on_game_state.has(asset, 'templates')

        assert asset.templates == value
        assert asset.compute_count == 2

    def test_warm(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def templates(self):
                self.compute_count += 1
                return (GS.server,)

        asset = Asset()
        assert not cached_on_game_state.has(asset, 'templates')
        assert cached_on_game_state.warm(asset, 'templates')
        assert cached_on_game_state.has(asset, 'templates')
        assert asset.compute_count == 1

    def test_set_is_managed(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        cached_on_game_state.set(asset, 'templates', 'manual')
        assert asset.templates == 'manual'
        assert cached_on_game_state.has(asset, 'templates')

        GS.server = 'jp'
        assert not cached_on_game_state.has(asset, 'templates')

    def test_assignment_is_not_managed(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        asset.templates = 'manual'
        GS.server = 'jp'
        # not recommended, but the behavior is defined: a direct assignment is
        # not registered, so the state never drops it, use set() instead
        assert asset.templates == 'manual'

    def test_reset_field_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        GS.server = 'jp'
        assert asset.templates == ('jp',)

        GS.reset_field('server')
        assert not cached_on_game_state.has(asset, 'templates')
        assert asset.templates == ('cn',)

    def test_reset_all_fields_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        GS.server = 'jp'
        assert asset.templates == ('jp',)

        GS.reset_all_fields()
        assert not cached_on_game_state.has(asset, 'templates')
        assert asset.templates == ('cn',)

    def test_reset_all_subclasses_drops_the_value(self):
        class CS(TaskState):
            stage: str = '1'

        class Asset:
            @CS.cache()
            def stage(self):
                return CS.stage

        asset = Asset()
        CS.stage = '2'
        assert asset.stage == '2'

        TaskState.reset_all_subclasses()
        assert not cached_on_game_state.has(asset, 'stage')
        assert asset.stage == '1'

    def test_batch_set_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        assert asset.templates == ('cn',)
        with GS.batch_set():
            GS.server = 'jp'
        assert not cached_on_game_state.has(asset, 'templates')
        assert asset.templates == ('jp',)

    def test_update_from_class_drops_the_value(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            @GS.cache()
            def templates(self):
                return (GS.server,)

        asset = Asset()
        assert asset.templates == ('cn',)

        class Override:
            server = 'jp'

        GS.update_from_class(Override)
        assert not cached_on_game_state.has(asset, 'templates')
        assert asset.templates == ('jp',)

    def test_patch_drops_and_restores(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Asset:
            compute_count = 0

            @GS.cache()
            def server_name(self):
                self.compute_count += 1
                return GS.server

        asset = Asset()
        assert asset.server_name == 'cn'

        @GS.patch(server='jp')
        def check():
            assert not cached_on_game_state.has(asset, 'server_name')
            assert asset.server_name == 'jp'
            return GS.server

        assert check() == 'jp'
        assert not cached_on_game_state.has(asset, 'server_name')
        assert asset.server_name == 'cn'
        assert asset.compute_count == 3

    def test_patch_of_inherited_field_drops_the_value(self):
        class Base(GameStateBase):
            server: str = 'cn'

        class GS(Base):
            pass

        class Asset:
            @GS.cache()
            def server_name(self):
                return GS.server

        asset = Asset()
        assert asset.server_name == 'cn'

        @GS.patch_server('jp')
        def check():
            assert asset.server_name == 'jp'
            return GS.server

        assert check() == 'jp'
        assert 'server' not in GS.__dict__
        assert not cached_on_game_state.has(asset, 'server_name')
        assert asset.server_name == 'cn'

    def test_task_state_cache(self):
        class CS(TaskState):
            stage: str = '1'

        class Asset:
            @CS.cache()
            def stage(self):
                return CS.stage

        asset = Asset()
        assert asset.stage == '1'
        CS.stage = '2'
        assert asset.stage == '2'


class TestCachedOnGameStateContract:
    def test_requires_a_state_class(self):
        with pytest.raises(TypeError, match='requires at least one state class'):
            cached_on_game_state()

    def test_rejects_a_non_state_class(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class NotState:
            pass

        with pytest.raises(TypeError, match='expects state classes'):
            GS.cache(NotState)

    def test_bare_decorator_without_parens_is_rejected(self):
        class GS(GameStateBase):
            server: str = 'cn'

        with pytest.raises(TypeError, match='expects state classes'):
            @GS.cache
            def broken(self):
                return 1

    def test_instance_without_dict(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class Slotted:
            __slots__ = ()

            @GS.cache()
            def value(self):
                return 1

        instance = Slotted()
        with pytest.raises(TypeError) as e:
            _ = instance.value
        assert str(e.value) == "No '__dict__' attribute on 'Slotted' instance to cache 'value' property."

    def test_instance_without_weak_reference(self):
        class GS(GameStateBase):
            server: str = 'cn'

        class NoWeakref:
            __slots__ = ('__dict__',)

            @GS.cache()
            def value(self):
                return 1

        instance = NoWeakref()
        with pytest.raises(TypeError) as e:
            _ = instance.value
        assert str(e.value) == (
            'NoWeakref does not support weak references, cannot cache a value on the game state')
        # nothing is cached and nothing is registered
        assert 'value' not in instance.__dict__
        assert GS.__cache__._registry == {}
