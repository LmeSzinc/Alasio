import datetime as d
import threading
from typing import TYPE_CHECKING

import pytest
from msgspec.msgpack import encode as msgpack_encode

from alasio.config.alasio.group_proxy import GroupProxy
from alasio.config.base import AlasioConfigBase, config_access
from alasio.config.const import DataInconsistent
from alasio.config.entry.model import ConfigSetEvent, ModelConfigRef, ModelGroupRef, ModelTaskRef
from alasio.config.sweep.core import ConfigSweep
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable
from alasio.logger import logger

if TYPE_CHECKING:
    from alasio.config.alasio import alasio_model as scheduler
    from ExampleMod.module.config.main import main_model as main

pytestmark = [
    pytest.mark.parallel,
]


def new_config(config_cls, name=':memory:', task='Main'):
    """Create a config and assert the complete log of the construction."""
    with logger.mock_capture_writer() as capture:
        config = config_cls(name, task=task)
    assert capture.concat() == f"""\
INFO | Init config="{name}" as mod="example_mod"
INFO | [ConfigMigration] "{name}" example_mod v0 -> v3
"""
    return config


class TestAlasioConfigBase:
    """Test suite for AlasioConfigBase lifecycle management"""

    # Use a single test config for all tests to reduce file creation
    TEST_CONFIG_NAME = ':memory:'

    def test_config_initialization(self, config_cls):
        """Test basic config initialization"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)

        assert config.config_name == self.TEST_CONFIG_NAME
        assert config.task == 'Main'
        assert config.auto_save is True
        assert config.batch_set().depth == 0
        assert config.is_template_config is False

    def test_template_config_readonly(self, config_cls):
        """Test that template config has auto_save disabled"""
        # Note: Since we strictly use ':memory:' for in-memory DB,
        # we still use a file for template test to trigger .startswith("template")
        config = config_cls('template_test', task='Main')

        assert config.is_template_config is True
        assert config.auto_save is False

    def test_config_no_entry_raises_error(self):
        """Test that config without entry raises DataInconsistent"""

        class BadConfig(AlasioConfigBase):
            pass

        with pytest.raises(DataInconsistent):
            BadConfig('test', task='Main')

    def test_bound_group_access(self, config_cls):
        """Test accessing bound group returns GroupProxy"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)

        # Scheduler is bound to Main task
        campaign = config.Campaign
        assert type(campaign) is GroupProxy
        assert campaign._task == 'Main'
        assert campaign._group == 'Campaign'

    def test_bound_alasio_group_access(self, config_cls):
        """
        Test accessing a group that does not define in mod, but define in alasio, should return GroupProxy
        """
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)

        # Scheduler is bound to Main task
        scheduler = config.Scheduler
        assert type(scheduler) is GroupProxy
        assert scheduler._task == 'Main'
        assert scheduler._group == 'Scheduler'

    def test_bound_group_default_values(self, config_cls):
        """Test bound group has correct default values"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)

        assert config.Scheduler.Enable is False
        assert config.Scheduler.NextRun == d.datetime(2020, 1, 1, 0, 0, tzinfo=d.timezone.utc)
        assert config.Scheduler.ServerUpdate == '00:00'

    def test_unbound_group_fallback(self, config_cls):
        """Test accessing unbound group triggers fallback"""

        class ConfigWithUnbound(AlasioConfigBase):
            entry = config_cls.entry
            # UnboundGroup is not in Main task
            UnboundGroup: "main.Campaign"

        config = new_config(ConfigWithUnbound)

        # Access should trigger fallback, not bound to task
        group = config.UnboundGroup
        # Should be plain Struct, not GroupProxy
        assert type(group).__name__ == 'Campaign'
        # Default values should work
        assert group.Name == '12-4'

    def test_invalid_group_access_raises_error(self, config_cls):
        """Test accessing non-existent group raises AttributeError"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)

        with pytest.raises(AttributeError):
            _ = config.NonExistentGroup

    def test_init_task_clears_cache(self, config_cls):
        """Test that init_task clears cache and reloads from DB"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)
        config.auto_save = False

        # Set a value without saving
        config.Scheduler.Enable = True
        assert config.Scheduler.Enable is True
        assert len(config._modified) == 1

        # Re-init should clear modifications and reload from DB (which has default False)
        with logger.mock_capture_writer() as capture:
            config.release()
        assert capture.concat() == """\
ERROR | Trying to release config cache but having unsaved config modifications, this could lead to data inconsistency
"""
        config.init_task()
        assert config.Scheduler.Enable is False
        assert len(config._modified) == 0

    def test_init_task_with_no_task(self, config_cls):
        """Test init_task with empty task does nothing"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME, task='')

        # Should not raise error
        with logger.mock_capture_writer() as capture:
            config.init_task()
        assert capture.concat() == ''

        # dict_value should be empty
        assert len(config._dict_row) == 0

    def test_init_task_with_invalid_task(self, config_cls):
        """Test initialization with invalid task raises KeyError"""
        # KeyError happens during __init__ when task is invalid
        with logger.mock_capture_writer() as capture:
            with pytest.raises(KeyError):
                config_cls(self.TEST_CONFIG_NAME, task='InvalidTask')
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""


class TestConfigModification:
    """Test suite for config modification and saving"""

    TEST_CONFIG_NAME = ':memory:'

    @pytest.fixture
    def config(self, example_mod):
        """Create test config instance"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        return new_config(MyConfig, name=self.TEST_CONFIG_NAME)

    def test_single_modification_auto_save(self, config):
        """Test single modification triggers auto save"""
        # Set value
        with logger.mock_capture_writer() as capture:
            config.Scheduler.Enable = True
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""

        # Check modified dict is cleared after auto save
        assert len(config._modified) == 0
        # Re-init and verify
        config.init_task()
        assert config.Scheduler.Enable is True

        # Verify persisted to DB
        config.release()
        config.init_task()
        assert config.Scheduler.Enable is True

    def test_multiple_modifications_auto_save(self, config):
        """Test multiple modifications each trigger auto save"""
        with logger.mock_capture_writer() as capture:
            config.Scheduler.Enable = True
            config.Scheduler.ServerUpdate = '12:00'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='12:00'
"""

        # Re-init and verify
        config.init_task()
        assert config.Scheduler.Enable is True
        assert config.Scheduler.ServerUpdate == '12:00'

        # Verify persisted to DB
        config.release()
        config.init_task()
        assert config.Scheduler.Enable is True
        assert config.Scheduler.ServerUpdate == '12:00'

    def test_modification_without_auto_save(self, config):
        """Test modification without auto save"""
        config.auto_save = False

        with logger.mock_capture_writer() as capture:
            config.Scheduler.Enable = True

            # Modified dict should contain the change
            assert len(config._modified) == 1
            key = ('Main', 'Scheduler', 'Enable')
            assert key in config._modified

            # Manual save
            config.save()
            assert len(config._modified) == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""

    def test_batch_set_context_manager(self, config):
        """Test batch_set context manager"""
        with logger.mock_capture_writer() as capture:
            with config.batch_set():
                config.Scheduler.Enable = True
                config.Scheduler.ServerUpdate = '15:00'
                # Should not save yet
                assert len(config._modified) == 2

            # Should save after context exit
            assert len(config._modified) == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True, Main.Scheduler.ServerUpdate='15:00'
"""

        # Re-init and verify
        config.init_task()
        assert config.Scheduler.Enable is True
        assert config.Scheduler.ServerUpdate == '15:00'

        # Verify persisted to DB
        config.release()
        config.init_task()
        assert config.Scheduler.Enable is True
        assert config.Scheduler.ServerUpdate == '15:00'

    def test_nested_batch_set(self, config):
        """Test nested batch_set context managers"""
        with logger.mock_capture_writer() as capture:
            with config.batch_set() as bs:
                config.Scheduler.Enable = True
                assert bs.depth == 1

                with config.batch_set() as bs2:
                    config.Scheduler.ServerUpdate = '18:00'
                    assert bs2.depth == 2
                    # Should not save yet
                    assert len(config._modified) == 2

                # Should not save at inner exit
                assert bs.depth == 1
                assert len(config._modified) == 2

            # Should save after outermost exit
            assert config.batch_set().depth == 0
            assert len(config._modified) == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True, Main.Scheduler.ServerUpdate='18:00'
"""

    def test_batch_set_without_auto_save(self, config):
        """Test batch_set when auto_save is disabled"""
        config.auto_save = False

        with config.batch_set():
            config.Scheduler.Enable = True
            config.Scheduler.ServerUpdate = '20:00'

        # Should not save even after context exit
        assert len(config._modified) == 2

    def test_save_empty_modifications(self, config):
        """Test save() with no modifications does nothing"""
        with logger.mock_capture_writer() as capture:
            result = config.save()
        assert result is False
        assert capture.concat() == ''

    def test_register_modify(self, config):
        """Test register_modify directly"""
        config.auto_save = False

        config.register_modify(
            task='Main',
            group='Scheduler',
            arg='Enable',
            value=True
        )

        # Check modified dict
        key = ('Main', 'Scheduler', 'Enable')
        assert key in config._modified
        event = config._modified[key]
        assert event.task == 'Main'
        assert event.group == 'Scheduler'
        assert event.arg == 'Enable'
        assert event.value is True


class TestConfigEdgeCases:
    """Test suite for edge cases and error handling"""

    TEST_CONFIG_NAME = ':memory:'

    @pytest.fixture
    def config(self, example_mod):
        """Create test config instance"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        return new_config(MyConfig, name=self.TEST_CONFIG_NAME)

    def test_group_construct_invalid_annotation(self, config):
        """Test _group_construct with invalid annotation format"""

        class BadConfig(AlasioConfigBase):
            entry = config.mod.entry
            # Invalid annotation without dot
            BadGroup: "scheduler"

        cfg = BadConfig(':memory:', task='Main')

        with logger.mock_capture_writer() as capture:
            with pytest.raises(DataInconsistent):
                _ = cfg.BadGroup
        assert capture.concat() == ''

    def test_group_construct_non_existent_model(self, config):
        """Test _group_construct with non-existent model file"""

        class BadConfig(AlasioConfigBase):
            entry = config.mod.entry
            # Non-existent model
            BadGroup: "nonexistent.NonExistentModel"

        cfg = BadConfig(':memory:', task='Main')
        path = cfg.mod.resolve_config_path('nonexistent/nonexistent_model.py')

        with logger.mock_capture_writer() as capture:
            with pytest.raises(DataInconsistent):
                _ = cfg.BadGroup
        assert capture.concat() == f"""\
WARNING | DataInconsistent: failed to import model.py "nonexistent/nonexistent_model.py": [Errno 2] No such file or directory: '{path}'
"""

    def test_old_style_config_reference_raises_error(self, config):
        """Test old style Group_Arg reference raises clear error"""
        with pytest.raises(AttributeError) as excinfo:
            _ = config.Scheduler_Enable

        assert str(excinfo.value) == (
            "'MyConfig' object has no attribute 'Scheduler_Enable'. "
            "Old config reference style detected, use self.config.Scheduler.Enable instead."
        )

    def test_constant_attribute_is_not_split_into_dotted_path(self, config):
        """A constant with "_" is not reported as a dotted path of a config group"""
        with pytest.raises(AttributeError) as excinfo:
            _ = config.MAP_HAS_MODE_SWITCH

        assert str(excinfo.value) == (
            "'MyConfig' object has no attribute 'MAP_HAS_MODE_SWITCH'. "
            "'MAP_HAS_MODE_SWITCH' is not a config arg of format 'Group_Arg'. "
            "If it is a constant, read it from the class that defines it."
        )

    def test_cross_get_non_existent_task(self, config):
        """Test cross_get with non-existent task"""
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('NonExistentTask', 'Scheduler', 'Enable')
        assert result is None
        assert capture.concat() == """\
WARNING | cross_get failed, no such task: "NonExistentTask"
"""

    def test_cross_get_non_existent_group(self, config):
        """Test cross_get with non-existent group"""
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('Main', 'NonExistentGroup', 'Enable')
        assert result is None
        assert capture.concat() == """\
WARNING | cross_get failed, no such group: "Main.NonExistentGroup"
"""

    def test_cross_get_with_default(self, config):
        """Test cross_get with custom default value"""
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('Main', 'NonExistentGroup', 'Enable', default=False)
        assert result is False
        assert capture.concat() == """\
WARNING | cross_get failed, no such group: "Main.NonExistentGroup"
"""

    def test_cross_get_global_bind_group(self, config_cls):
        """cross_get resolves a global_bind group to the row of its owner task"""
        with logger.mock_capture_writer() as capture:
            setup = config_cls(self.TEST_CONFIG_NAME, task='Device')
            setup.Emulator.Serial = '127.0.0.1:5555'
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Device.Emulator.Serial='127.0.0.1:5555'
"""

        config = config_cls(self.TEST_CONFIG_NAME, task='Main')
        # Drop the bound cache so cross_get() must resolve the global_bind ref
        config._dict_group.clear()
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('Main', 'Emulator', 'Serial')

        assert result == '127.0.0.1:5555'
        assert capture.concat() == ''
        assert ('Device', 'Emulator') in config._dict_group

    def test_cross_get_ignores_cross_task_scheduler(self, config, monkeypatch):
        """A Scheduler group referenced from another task is ignored with a warning"""
        index = dict(config.mod.task_index_data())
        index['OpsiExplore'] = ModelTaskRef(
            group={
                'Scheduler': ModelGroupRef(file='alasio/alasio_model.py', cls='Scheduler', task='Main'),
            },
            config=ModelConfigRef(task=[], group=[]),
        )
        monkeypatch.setattr(config.mod, 'task_index_data', lambda: index)
        config.mod.__dict__.pop('invalid_scheduler_refs', None)

        with logger.mock_capture_writer() as capture:
            result = config.cross_get('OpsiExplore', 'Scheduler', 'Enable', default=False)

        assert result is False
        assert capture.concat() == (
            'WARNING | DataInconsistent: Task "OpsiExplore" should not reference '
            'scheduler group "Scheduler" of task "Main"\n'
        )

    def test_cross_get_ignores_global_bind_scheduler(self, config, monkeypatch):
        """A Scheduler group declared under _global_bind is ignored with a warning"""
        original = config.mod.task_index_data()
        global_bind = original['_global_bind']
        groups = dict(global_bind.group)
        groups['Scheduler'] = ModelGroupRef(file='alasio/alasio_model.py', cls='Scheduler', task='Main')
        index = dict(original)
        index['_global_bind'] = ModelTaskRef(group=groups, config=global_bind.config)
        monkeypatch.setattr(config.mod, 'task_index_data', lambda: index)
        config.mod.__dict__.pop('invalid_scheduler_refs', None)

        with logger.mock_capture_writer() as capture:
            result = config.cross_get('Alas', 'Scheduler', 'Enable', default=False)

        assert result is False
        assert capture.concat() == (
            'WARNING | DataInconsistent: Global bind task should not have group "Scheduler"\n'
        )

    def test_cross_get_cross_task_group_warns_on_stale_row(self, config_cls):
        """A conflicting non-owner row is ignored with a warning in favor of the owner row"""
        with logger.mock_capture_writer() as capture:
            owner = config_cls(self.TEST_CONFIG_NAME, task='OpsiGeneral')
            owner.OpsiGeneral.OilLimit = 1234
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": OpsiGeneral.OpsiGeneral.OilLimit=1234
"""

        # Simulate a row left under the referencing task by the old cross_set bug
        AlasioConfigTable(self.TEST_CONFIG_NAME).upsert_row(
            [ConfigRow(task='OpsiExplore', group='OpsiGeneral', value=msgpack_encode({'OilLimit': 999}))],
            conflicts=('task', 'group'), updates='value')

        config = config_cls(self.TEST_CONFIG_NAME, task='OpsiExplore')
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('OpsiExplore', 'OpsiGeneral', 'OilLimit')

        assert result == 1234
        assert capture.concat() == """\
WARNING | DataInconsistent: group "OpsiExplore.OpsiGeneral" refers to "OpsiGeneral.OpsiGeneral", using the owner row and ignoring stale row "OpsiExplore.OpsiGeneral"
"""

    def test_cross_get_cross_task_group_ignores_identical_stale_row(self, config_cls):
        """An identical non-owner row is harmless and does not log a warning"""
        with logger.mock_capture_writer() as capture:
            owner = config_cls(self.TEST_CONFIG_NAME, task='OpsiGeneral')
            owner.OpsiGeneral.OilLimit = 1234
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": OpsiGeneral.OpsiGeneral.OilLimit=1234
"""
        AlasioConfigTable(self.TEST_CONFIG_NAME).upsert_row(
            [ConfigRow(task='OpsiExplore', group='OpsiGeneral', value=msgpack_encode({'OilLimit': 1234}))],
            conflicts=('task', 'group'), updates='value')

        config = config_cls(self.TEST_CONFIG_NAME, task='OpsiExplore')
        with logger.mock_capture_writer() as capture:
            result = config.cross_get('OpsiExplore', 'OpsiGeneral', 'OilLimit')

        assert result == 1234
        assert capture.concat() == ''

    def test_cross_set_cross_task_group_saves_owner_row(self, config_cls):
        """cross_set of a cross-task group records and saves the owner task row"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME, task='OpsiExplore')
        config.auto_save = False
        with logger.mock_capture_writer() as capture:
            config.cross_set('OpsiExplore', 'OpsiGeneral', 'OilLimit', 2000)

            assert list(config._modified) == [('OpsiGeneral', 'OpsiGeneral', 'OilLimit')]
            assert config._modified[('OpsiGeneral', 'OpsiGeneral', 'OilLimit')].value == 2000

            config.save()
        assert capture.concat() == """\
INFO | config_set ":memory:": OpsiGeneral.OpsiGeneral.OilLimit=2000
"""
        fresh = config_cls(self.TEST_CONFIG_NAME, task='OpsiGeneral')
        assert fresh.OpsiGeneral.OilLimit == 2000
        assert ('OpsiExplore', 'OpsiGeneral') not in fresh._dict_row

    def test_cross_set_global_bind_group_saves_owner_row(self, config_cls):
        """cross_set of a global_bind group records and saves the owner task row"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)
        config.auto_save = False
        with logger.mock_capture_writer() as capture:
            config.cross_set('Main', 'Emulator', 'Serial', '127.0.0.1:5555')

            assert list(config._modified) == [('Device', 'Emulator', 'Serial')]
            assert config._modified[('Device', 'Emulator', 'Serial')].value == '127.0.0.1:5555'

            config.save()
        assert capture.concat() == """\
INFO | config_set ":memory:": Device.Emulator.Serial='127.0.0.1:5555'
"""
        fresh = config_cls(self.TEST_CONFIG_NAME, task='Device')
        assert fresh.Emulator.Serial == '127.0.0.1:5555'
        assert ('Main', 'Emulator') not in fresh._dict_row

    def test_cross_set_non_existent_group(self, config):
        """Test cross_set with non-existent group does not crash"""
        with logger.mock_capture_writer() as capture:
            config.cross_set('NonExistentTask', 'Scheduler', 'Enable', True)

        assert capture.concat() == """\
WARNING | cross_get failed, no such task: "NonExistentTask"
WARNING | cross_set failed, no such group: "NonExistentTask.Scheduler"
"""

    def test_cross_set_same_value(self, config):
        """Test cross_set with same value does not register modify"""
        config.auto_save = False
        # Scheduler.Enable default is False, set to False should do nothing
        modified_count_before = len(config._modified)
        with logger.mock_capture_writer() as capture:
            config.cross_set('Main', 'Scheduler', 'Enable', False)
        assert len(config._modified) == modified_count_before
        assert capture.concat() == ''

    def test_cross_set_different_value(self, config):
        """Test cross_set with different value registers modify"""
        config.auto_save = False
        with logger.mock_capture_writer() as capture:
            config.cross_set('Main', 'Scheduler', 'Enable', True)
        assert len(config._modified) == 1
        assert capture.concat() == ''

    def test_cross_set_and_get_roundtrip(self, config):
        """Test cross_set then cross_get roundtrip"""
        with logger.mock_capture_writer() as capture:
            config.cross_set('Main', 'Scheduler', 'Enable', True)
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""
        result = config.cross_get('Main', 'Scheduler', 'Enable')
        assert result is True

    def test_scheduler_default_values(self, config):
        """Test Scheduler group default values"""
        assert config.Scheduler.Enable is False
        assert config.Scheduler.ServerUpdate == '00:00'
        assert config.Scheduler.NextRun == d.datetime(2020, 1, 1, 0, 0, tzinfo=d.timezone.utc)

    def test_task_stop_raises_exception(self):
        """Test task_stop raises TaskStop"""
        from alasio.base.exception import TaskStop
        with pytest.raises(TaskStop):
            AlasioConfigBase.task_stop()

    def test_task_stop_with_message(self):
        """Test task_stop with custom message"""
        from alasio.base.exception import TaskStop
        with pytest.raises(TaskStop, match='Custom stop message'):
            AlasioConfigBase.task_stop('Custom stop message')

    def test_release_method(self, config):
        """Test release clears internal state"""
        config.auto_save = False
        # Access group to populate cache
        _ = config.Scheduler

        # Set modification
        config.Scheduler.Enable = True
        assert len(config._modified) == 1

        # Release
        with logger.mock_capture_writer() as capture:
            config.release()
        assert capture.concat() == """\
ERROR | Trying to release config cache but having unsaved config modifications, this could lead to data inconsistency
"""

        # Should have clear state
        assert len(config._dict_row) == 0
        assert len(config._dict_group) == 0
        assert len(config._modified) == 0
        assert config._config_cached is False

    def test_init_task_after_release(self, config):
        """Test init_task after release restores state"""
        config.auto_save = False
        config.Scheduler.Enable = True

        # Release and re-init
        with logger.mock_capture_writer() as capture:
            config.release()
        assert capture.concat() == """\
ERROR | Trying to release config cache but having unsaved config modifications, this could lead to data inconsistency
"""
        config.init_task()

        # Modified dict should be empty after re-init
        assert len(config._modified) == 0
        # Value reverts to DB default since modification wasn't saved
        assert config.Scheduler.Enable is False

    def test_thread_safety_across_multiple_threads(self, config):
        """Test that config operations are thread-safe"""
        errors = []

        def set_enable(value):
            try:
                config.auto_save = False
                config.Scheduler.Enable = value
            except Exception as e:
                errors.append(e)

        threads = []
        for i in range(10):
            t = threading.Thread(target=set_enable, args=(i % 2 == 0,))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        # Should have no errors
        assert len(errors) == 0, f'Thread safety errors: {errors}'

    def test_register_modify_with_batch_set(self, config):
        """Test register_modify inside batch_set context"""
        with logger.mock_capture_writer() as capture:
            with config.batch_set():
                config.register_modify('Main', 'Scheduler', 'Enable', True)
                assert len(config._modified) == 1

            # Should save after context exit
            assert len(config._modified) == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""

    def test_temporary_override_with_existing_modified(self, config):
        """Test temporary override when there are pending modifications"""
        config.auto_save = False
        config.Scheduler.Enable = True

        with config.temporary(Scheduler_Enable=False):
            assert config.Scheduler.Enable is False

        # After temporary, should restore to modified value (True)
        assert config.Scheduler.Enable is True

    def test_multiple_batch_set_depth_tracking(self, config):
        """Test depth tracking in deeply nested batch_set"""
        with logger.mock_capture_writer() as capture:
            with config.batch_set() as bs1:
                assert bs1.depth == 1
                with config.batch_set() as bs2:
                    assert bs2.depth == 2
                    with config.batch_set() as bs3:
                        assert bs3.depth == 3
                        config.Scheduler.Enable = True
                    assert bs3.depth == 2  # after __exit__, depth decremented to 2
                assert bs2.depth == 1
            assert bs1.depth == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""

    def test_save_with_modified_contains_auto_save_disabled(self, config):
        """Test that save() correctly handles modified when auto_save is disabled"""
        config.auto_save = False
        with logger.mock_capture_writer() as capture:
            config.Scheduler.Enable = True
            config.Scheduler.ServerUpdate = '10:00'

            # Save should persist both changes
            config.save()
            assert len(config._modified) == 0
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True, Main.Scheduler.ServerUpdate='10:00'
"""

    def test_scheduler_group_with_no_scheduler(self, config):
        """Test that accessing Scheduler group works"""
        # Scheduler should be accessible without task having explicit Scheduler group
        sched = config.Scheduler
        assert hasattr(sched, 'Enable')
        assert hasattr(sched, 'NextRun')

    def test_config_repr(self, config_cls):
        """Test config repr does not crash"""
        config = new_config(config_cls, name=self.TEST_CONFIG_NAME)
        # Just ensure no exception
        repr(config)

    def test_long_running_memory_stability(self, config):
        """
        Test that repeated init_task/release cycles don't leak memory
        """
        with logger.mock_capture_writer() as capture:
            for _ in range(10):
                config.init_task()
                config.Scheduler.Enable = True
                config.release()
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.Enable=True
"""
        # After all cycles, should still work
        config.init_task()
        assert config.Scheduler.Enable is True


class MockBackendBridge:
    """
    Stand-in of BackendBridge that captures the events broadcast by the worker
    """

    def __init__(self):
        self.inited = True
        self.sent = []

    def send(self, event):
        self.sent.append(event)


def broadcast_payload(bridge):
    """
    Unwrap the broadcast events into an assertable list

    Args:
        bridge (MockBackendBridge):

    Returns:
        list[tuple[str, str, str, Any, Any]]:
            (task, group, arg, value, error) of every event
    """
    return [(e.v.task, e.v.group, e.v.arg, e.v.value, e.v.error) for e in bridge.sent]


class TestSaveBroadcast:
    """
    Test suite for the broadcast payload of save()

    The listener displays config values, so save() broadcasts the result of the write
    (the validated value of every written arg) and never the event as it was written.
    A failed save has written nothing, so it broadcasts nothing.
    """

    TEST_CONFIG_NAME = ':memory:'

    @pytest.fixture
    def bridge(self, monkeypatch):
        """Capture what save() broadcasts to the backend"""
        bridge = MockBackendBridge()
        monkeypatch.setattr(config_access, 'BackendBridge', lambda: bridge)
        return bridge

    @pytest.fixture
    def config(self, example_mod):
        """Create test config instance"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Campaign: "main.Campaign"
            HpControl: "main.HpControl"

        return new_config(MyConfig, name=self.TEST_CONFIG_NAME)

    def test_success_broadcasts_validated_value(self, config, bridge):
        """A save broadcasts the validated value, not the value that was written"""
        # int is accepted for a float arg and stored as float
        with logger.mock_capture_writer() as capture:
            config.HpControl.HpBalanceThreshold = 1
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.HpControl.HpBalanceThreshold=1
"""

        assert [e.t for e in bridge.sent] == ['ConfigArg']
        assert broadcast_payload(bridge) == [
            ('Main', 'HpControl', 'HpBalanceThreshold', 1.0, None),
        ]
        # the broadcast value has the type of the model, not the type of the written value
        assert isinstance(bridge.sent[0].v.value, float)

    def test_success_batch_broadcasts_every_written_arg(self, config, bridge):
        """A batch save broadcasts one event per written arg"""
        with logger.mock_capture_writer() as capture:
            with config.batch_set():
                config.Campaign.Name = '13-4'
                config.Campaign.Mode = 'hard'
                config.HpControl.HpBalanceThreshold = 1
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Name='13-4', Main.Campaign.Mode='hard', Main.HpControl.HpBalanceThreshold=1
"""
        assert broadcast_payload(bridge) == [
            ('Main', 'Campaign', 'Name', '13-4', None),
            ('Main', 'Campaign', 'Mode', 'hard', None),
            ('Main', 'HpControl', 'HpBalanceThreshold', 1.0, None),
        ]
        assert isinstance(bridge.sent[2].v.value, float)

    def test_success_broadcasts_none_value(self, config, bridge, monkeypatch):
        """
        Every response of a successful save is broadcast as it is: the broadcast is not
        filtered by value, an arg whose stored value is None is broadcast as None
        """
        responses = [
            ConfigSetEvent(task='Main', group='Campaign', arg='Name', value=None),
            ConfigSetEvent(task='Main', group='Campaign', arg='Mode', value='hard'),
        ]
        monkeypatch.setattr(
            config.mod, 'config_set',
            lambda config_name, event, post_edit=False: (True, responses))

        config.Campaign.Name = '13-4'

        assert broadcast_payload(bridge) == [
            ('Main', 'Campaign', 'Name', None, None),
            ('Main', 'Campaign', 'Mode', 'hard', None),
        ]

    def test_rejected_write_broadcasts_nothing(self, config, bridge):
        """A rejected write has written nothing, so the rejected value is not broadcast"""
        with logger.mock_capture_writer() as capture:
            config.Campaign.Name = '13-4'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Name='13-4'
"""
        bridge.sent.clear()

        with logger.mock_capture_writer() as capture:
            config.Campaign.Name = 'not_a_map'

            assert bridge.sent == []
        assert capture.concat() == """\
INFO | Failed to save config ":memory:", key=Main.Campaign.Name, error=ErrorInfo(msg="Invalid enum value 'not_a_map' - at `$.Name`", type=<ErrorType.INVALID_ENUM_VALUE>, loc=('Name',), ctx=ErrorCtx())
"""

        # the value on disk (and so the one the frontend displays) is unchanged
        config.release()
        config.init_task()
        assert config.Campaign.Name == '13-4'

    def test_rejected_batch_broadcasts_nothing(self, config, bridge):
        """A batch is atomic: a failed batch broadcasts nothing at all"""
        with logger.mock_capture_writer() as capture:
            config.Campaign.Mode = 'hard'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Mode='hard'
"""
        bridge.sent.clear()

        with logger.mock_capture_writer() as capture:
            with config.batch_set():
                config.Campaign.Name = '13-4'
                config.Campaign.Mode = 'not_a_mode'

        assert capture.concat() == """\
INFO | Failed to save config ":memory:", key=Main.Campaign.Mode, error=ErrorInfo(msg="Invalid enum value 'not_a_mode' - at `$.Mode`", type=<ErrorType.INVALID_ENUM_VALUE>, loc=('Mode',), ctx=ErrorCtx())
"""
        assert bridge.sent == []

        # nothing was written
        config.release()
        config.init_task()
        assert config.Campaign.Name == '12-4'
        assert config.Campaign.Mode == 'hard'

    def test_write_to_unknown_group_broadcasts_nothing(self, config, bridge):
        """An arg that cannot be written at all has no value to broadcast"""
        with logger.mock_capture_writer() as capture:
            config.register_modify('Main', 'NoSuchGroup', 'Arg', 1)

            assert bridge.sent == []
            assert capture.concat() == """\
INFO | Failed to save config ":memory:", key=Main.NoSuchGroup.Arg, error=ErrorInfo(msg='No such group: Main.NoSuchGroup', type=<ErrorType.INPUT_REJECTED>, loc=('Arg',), ctx=ErrorCtx())
"""


class TestSweepAtTaskStart:
    """
    Test suite for the sweep a worker runs at its first task start

    The values a task holds are the ones a pass writes, so the sweep runs in a
    thread beside the task instead of holding its start. It validates every row
    of the config from the snapshot the worker already read, writes back what a
    reader would fall back on, and compacts a valid row stored the way an older
    model wrote it. It never deletes: telling a leftover from a live row needs a
    full table scan, which is the job of the background sweep. One pass per
    process is enough: a later task start reads the same value the read path
    already gives it.

    The pass starts only when the scheduler asks for it explicitly, so binding
    a task and constructing a config are read only; the worker itself is built
    on that request as well. A config that records another mod is not validated:
    its rows were written by that mod, and the models of this one must not
    rewrite them.
    """

    TEST_CONFIG_NAME = ':memory:'

    @pytest.fixture
    def config(self, example_mod):
        """A config with no task yet: the constructor binds but never sweeps"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        return new_config(MyConfig, name=self.TEST_CONFIG_NAME, task='')

    def table(self):
        return AlasioConfigTable(self.TEST_CONFIG_NAME)

    def put(self, task, group, value):
        """Store one row as the read path would find it"""
        self.table().upsert_row(
            ConfigRow(task=task, group=group, value=value),
            conflicts=('task', 'group'), updates='value')

    def get(self, task, group):
        """The stored bytes of one row, or None"""
        row = self.table().select_one(task=task, group=group)
        return None if row is None else row.value

    @staticmethod
    def wait(config):
        """Wait for the pass the last request_sweep() started"""
        assert config._sweep.wait(timeout=10)

    def test_a_broken_row_is_validated_after_the_task_started(self, config):
        """The task reads the value the pass writes, the write-back follows"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            # The task holds the value a pass would write, so it does not wait
            assert config.Scheduler.Enable is False
            config.request_sweep()
            self.wait(config)

        assert self.get('Main', 'Scheduler') == b'\x80'
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

    def test_a_valid_row_is_not_rewritten(self, config):
        """A row already stored the way its model writes it needs no lock"""
        stored = msgpack_encode({})
        self.put('Main', 'Scheduler', stored)
        statements = []
        with self.table().cursor() as c:
            # The cursor goes back to the pool before the pass runs: an
            # in-memory database exists once per connection
            c.connection.set_trace_callback(statements.append)
            conn = c.connection
        try:
            with logger.mock_capture_writer() as capture:
                config.init_task('Main')
                config.request_sweep()
                self.wait(config)
        finally:
            conn.set_trace_callback(None)

        assert self.get('Main', 'Scheduler') == stored
        writes = [
            sql for sql in statements
            if sql.lstrip().upper().startswith(('UPDATE', 'DELETE', 'BEGIN'))
        ]
        assert writes == []
        # A pass that writes nothing logs nothing
        assert capture.concat() == ''

    def test_an_older_row_is_compacted_at_task_start(self, config):
        """A row an older model wrote is rewritten once, beside the task start"""
        stored = msgpack_encode({'Enable': True, 'NoSuchArg': 9})
        self.put('Main', 'Scheduler', stored)
        statements = []
        with self.table().cursor() as c:
            # The cursor goes back to the pool before the pass runs: an
            # in-memory database exists once per connection
            c.connection.set_trace_callback(statements.append)
            conn = c.connection
        try:
            config.init_task('Main')
            with logger.mock_capture_writer() as capture:
                config.request_sweep()
                self.wait(config)
        finally:
            conn.set_trace_callback(None)

        # The value a reader sees is unchanged, only the bytes are rewritten
        assert config.Scheduler.Enable is True
        assert self.get('Main', 'Scheduler') == msgpack_encode({'Enable': True})
        writes = [
            sql for sql in statements
            if sql.lstrip().upper().startswith(('UPDATE', 'DELETE'))
        ]
        assert len(writes) == 1
        assert writes[0].lstrip().upper().startswith('UPDATE')
        assert capture.concat() == """\
INFO | Config data compacted at ":memory:" Main.Scheduler: Object contains unknown field `NoSuchArg`
"""

    def test_a_row_without_defaults_is_left_alone(self, config, monkeypatch):
        """The model cannot build a value, so there is nothing to write"""
        import msgspec

        class Required(msgspec.Struct):
            Must: str

        real = config.mod.get_group_model
        monkeypatch.setattr(
            config.mod, 'get_group_model',
            lambda file, cls: Required if cls == 'SchedulerUedit' else real(file, cls))
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)

        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'
        assert capture.concat() == """\
WARNING | Class "SchedulerUedit" in "alasio/alasio_model.py" cannot be default constructed
WARNING | Config data validation failed at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

    def test_an_empty_row_without_defaults_is_not_checked(self, config, monkeypatch):
        """A reset row is the same setting as no row, and no row is not checked"""
        import msgspec

        class Required(msgspec.Struct):
            Must: str

        real = config.mod.get_group_model
        monkeypatch.setattr(
            config.mod, 'get_group_model',
            lambda file, cls: Required if cls == 'SchedulerUedit' else real(file, cls))
        self.put('Main', 'Scheduler', b'\x80')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)

        assert self.get('Main', 'Scheduler') == b'\x80'
        # The read path still says the group cannot be built; the pass is silent
        assert capture.concat() == """\
WARNING | Class "SchedulerUedit" in "alasio/alasio_model.py" cannot be default constructed
"""

    def test_the_pass_runs_off_the_task_start(self, config, monkeypatch):
        """The explicit request returns while the pass is still running"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        entered = threading.Event()
        leave = threading.Event()
        real_run = ConfigSweep.run

        def run(self, rows=None):
            entered.set()
            leave.wait(timeout=10)
            return real_run(self, rows)

        monkeypatch.setattr(ConfigSweep, 'run', run)

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            assert entered.wait(timeout=10)
            # The pass has not written yet, the task has already started
            assert self.get('Main', 'Scheduler') == b'not_msgpack_data'

            leave.set()
            self.wait(config)
        assert self.get('Main', 'Scheduler') == b'\x80'
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

    def test_a_release_does_not_empty_the_snapshot_of_a_running_pass(self, config, monkeypatch):
        """The scheduler releases the config right after the task start"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        entered = threading.Event()
        leave = threading.Event()
        seen = []
        real_run = ConfigSweep.run

        def run(self, rows=None):
            entered.set()
            assert leave.wait(timeout=10)
            # Read the snapshot only now, after the release below
            seen.append(dict(rows))
            return real_run(self, rows)

        monkeypatch.setattr(ConfigSweep, 'run', run)

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            assert entered.wait(timeout=10)
            # What _wait_future() does when the task is not due yet
            config.release()
            leave.set()
            self.wait(config)

        assert seen == [{('Main', 'Scheduler'): b'not_msgpack_data'}]
        assert self.get('Main', 'Scheduler') == b'\x80'
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

    def test_a_release_during_the_scan_does_not_truncate_the_pass(self, config, monkeypatch):
        """A release between counting the rows and reading them keeps every row"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        real_get = config.mod.get_sweep_refs

        def get_sweep_refs():
            # prepare() has already counted the rows and is about to read them:
            # this is the second half of the window a release can hit
            config.release()
            return real_get()

        monkeypatch.setattr(config.mod, 'get_sweep_refs', get_sweep_refs)

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)

        assert self.get('Main', 'Scheduler') == b'\x80'
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

    def test_a_config_of_another_mod_is_not_swept(self, config):
        """A config that records another mod is not ours to rewrite"""
        AlasioKeyTable(self.TEST_CONFIG_NAME).mod_set('another_mod')
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()

        # The task still binds with the fallback of this mod's model, only the
        # write-back is not ours to run
        assert config.Scheduler.Enable is False
        # The pass is never built, so the row keeps the bytes of the other mod
        assert config._sweep is None
        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'
        assert capture.concat() == """\
WARNING | Loading config=":memory:" mod="another_mod" as mod="example_mod", maybe wrong config? Config data sweep is skipped for it.
"""

    def test_the_mod_check_is_cached_until_the_table_is_released(self, config):
        """The key table is read once per load, not on every sweep request"""
        config.init_task('Main')
        assert config._mod_mismatch is False

        # The record changes behind the loaded cache: the answer belongs to the
        # load, so it stays False until release() drops it with the table
        AlasioKeyTable(self.TEST_CONFIG_NAME).mod_set('another_mod')
        assert config._mod_mismatch is False

        config.release()
        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
        assert config._mod_mismatch is True
        assert capture.concat() == """\
WARNING | Loading config=":memory:" mod="another_mod" as mod="example_mod", maybe wrong config? Config data sweep is skipped for it.
"""

    def test_a_failed_pass_does_not_block_the_task(self, config, monkeypatch):
        """A sweep that raises is a warning: the task starts anyway"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        def explode(self, rows=None):
            raise RuntimeError('database is locked')

        monkeypatch.setattr(ConfigSweep, 'run', explode)

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)

        assert config.Scheduler.Enable is False
        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'
        assert capture.concat() == """\
WARNING | Config data sweep failed at ":memory:": database is locked
"""

    def test_the_second_task_start_does_not_sweep_again(self, config, monkeypatch):
        """One pass per worker process: a later start runs nothing"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')
        passes = []
        real_run = ConfigSweep.run

        def run(self, rows=None):
            passes.append(dict(rows))
            return real_run(self, rows)

        monkeypatch.setattr(ConfigSweep, 'run', run)

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""
        assert passes == [{('Main', 'Scheduler'): b'not_msgpack_data'}]
        assert self.get('Main', 'Scheduler') == b'\x80'

        # Even a snapshot read again does not start a second pass
        with logger.mock_capture_writer() as capture:
            config.release()
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert len(passes) == 1
        assert capture.concat() == ''

    def test_a_row_broken_after_the_pass_still_reads_as_the_fallback(self, config):
        """A later break is answered by the read path, not by another pass"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')
        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

        # Someone stores a value this process will never judge
        self.put('Main', 'Scheduler', b'still_not_msgpack')
        with logger.mock_capture_writer() as capture:
            config.release()
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert capture.concat() == ''

        # The task gets the same value a sweep would have written, and the
        # row is left as it is: a second pass is the sweep's job
        assert config.Scheduler.Enable is False
        assert self.get('Main', 'Scheduler') == b'still_not_msgpack'

    def test_a_started_pass_answers_without_the_lock(self, config):
        """A task switch must not wait for the pass that is still running"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')
        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

        lock = config._sweep._lock
        assert lock.acquire(timeout=5)
        try:
            # The lock is held here, so a request that needed it would block:
            # the started flag alone answers, and it only ever goes one way
            answered = threading.Event()

            def request():
                config.request_sweep()
                answered.set()

            with logger.mock_capture_writer() as capture:
                caller = threading.Thread(target=request)
                caller.start()
                assert answered.wait(timeout=5)
                caller.join(timeout=5)
            assert not caller.is_alive()
            # The answer was "no pass", nothing was started again
            assert config._sweep._thread is None
            assert capture.concat() == ''
        finally:
            lock.release()

    def test_the_worker_keeps_no_copy_of_the_settings(self, config):
        """The snapshot lives in the thread, which is gone when the pass ends"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
            config.request_sweep()
            self.wait(config)
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
"""

        assert config._sweep._started is True
        assert config._sweep._thread is None
        assert not any(isinstance(value, bytes) for value in vars(config._sweep).values())

    def test_init_task_is_bind_only(self, config):
        """Binding a task reads the rows, it does not hand them to a pass"""
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        with logger.mock_capture_writer() as capture:
            config.init_task('Main')
        assert capture.concat() == ''

        assert config._sweep is None
        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'

    def test_the_constructor_does_not_sweep(self, example_mod):
        """A config without a task only binds: construction must not write"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        config = new_config(MyConfig, name=self.TEST_CONFIG_NAME, task='')
        self.put('Main', 'Scheduler', b'not_msgpack_data')

        assert config._sweep is None
        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'

    def test_construction_with_a_task_does_not_sweep(self, example_mod):
        """A config constructed with a task, as a dev tool does, must not write"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        self.put('Main', 'Scheduler', b'not_msgpack_data')

        config = new_config(MyConfig, name=self.TEST_CONFIG_NAME)

        assert config.task == 'Main'
        assert config._sweep is None
        assert self.get('Main', 'Scheduler') == b'not_msgpack_data'

    def test_a_template_config_is_not_swept(self, example_mod):
        """A template config is read only, even when the explicit call arrives"""

        class MyConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        with logger.mock_capture_writer() as capture:
            config = MyConfig('template_sweep_test', task='Main')
            config.request_sweep()

        assert config._sweep is None
        assert capture.concat() == ''
