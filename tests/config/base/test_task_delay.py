"""
Tests for task_delay(), see alasio/config/base/config_task.py.

task_delay(server_update=True) reads the Scheduler.ServerUpdate of the task it
delays: the bound proxy of the target task is used when available, otherwise
the value is read through cross_get() from the rows the config cache loads.
"""
import pytest

from alasio.config.alasio.group_proxy import GroupProxy
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

TEST_CONFIG_NAME = ':memory:'


class TestTaskDelayServerUpdate:
    """task_delay(server_update=True) resolves the Scheduler of the delayed task"""

    def test_uses_the_bound_target_task_proxy(self, config_cls):
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Scheduler.ServerUpdate = '04:00'

            config = config_cls(TEST_CONFIG_NAME, task='Main')
            assert type(config.Scheduler) is GroupProxy
            assert config.Scheduler._task == 'Main'

            expected = config.servertime.get_next_update('04:00')
            config.task_delay(server_update=True)
        assert capture.concat() == f"""\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='04:00'
INFO | Delay task `Main` to {expected} (server_update='04:00')
INFO | config_set ":memory:": Main.Scheduler.NextRun='{expected.isoformat()}'
"""

        assert config.cross_get('Main', 'Scheduler', 'NextRun') == expected
        fresh = config_cls(TEST_CONFIG_NAME, task='Main')
        assert fresh.Scheduler.NextRun == expected

    def test_uses_the_target_task_not_the_bound_task(self, config_cls):
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Scheduler.ServerUpdate = '14:00'

            config = config_cls(TEST_CONFIG_NAME, task='Commission')
            assert type(config.Scheduler) is GroupProxy
            assert config.Scheduler._task == 'Commission'
            assert config.Scheduler.ServerUpdate == '00:00'

            expected = config.servertime.get_next_update('14:00')
            config.task_delay(server_update=True, task='Main')
        assert capture.concat() == f"""\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='14:00'
INFO | Delay task `Main` to {expected} (server_update='14:00')
INFO | config_set ":memory:": Main.Scheduler.NextRun='{expected.isoformat()}'
"""

        assert config.cross_get('Main', 'Scheduler', 'NextRun') == expected
        fresh = config_cls(TEST_CONFIG_NAME, task='Main')
        assert fresh.Scheduler.NextRun == expected

    def test_loads_the_cache_after_release(self, config_cls):
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Scheduler.ServerUpdate = '04:00'

            config = config_cls(TEST_CONFIG_NAME, task='Main')
            config.release()
            assert config._config_cached is False
            assert config._dict_row == {}
            assert config._dict_group == {}

            expected = config.servertime.get_next_update('04:00')
            config.task_delay(server_update=True, task='Main')
        assert capture.concat() == f"""\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='04:00'
INFO | Delay task `Main` to {expected} (server_update='04:00')
INFO | config_set ":memory:": Main.Scheduler.NextRun='{expected.isoformat()}'
"""

        assert config.cross_get('Main', 'Scheduler', 'ServerUpdate') == '04:00'
        assert config.cross_get('Main', 'Scheduler', 'NextRun') == expected
        fresh = config_cls(TEST_CONFIG_NAME, task='Main')
        assert fresh.Scheduler.NextRun == expected

    def test_task_delay_uses_target_task_server_update(self, config_cls):
        """
        task_delay(server_update=True, task=...) resolves ServerUpdate from the target task
        both before init_task() (e.g. _skip_first_tasks) and when delaying a different task.
        """
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Scheduler.ServerUpdate = '04:00'

            # Case 1: delaying a task before init_task() (after release + get_task_schedule)
            config = config_cls(TEST_CONFIG_NAME, task='')
            config.release()
            config.get_task_schedule()
            expected = config.servertime.get_next_update('04:00')
            config.task_delay(server_update=True, task='Main')
            assert config.cross_get('Main', 'Scheduler', 'NextRun') == expected
            assert 'Scheduler' not in config.__dict__

            # Case 2: delaying another task while bound to a task with a different ServerUpdate ('00:00')
            config.init_task('Commission')
            assert config.Scheduler.ServerUpdate == '00:00'
            config.cross_set('Main', 'Scheduler', 'ServerUpdate', '14:00')
            expected_other = config.servertime.get_next_update('14:00')
            config.task_delay(server_update=True, task='Main')
            assert config.cross_get('Main', 'Scheduler', 'NextRun') == expected_other
        assert capture.concat() == f"""\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='04:00'
INFO | Delay task `Main` to {expected} (server_update='04:00')
INFO | config_set ":memory:": Main.Scheduler.NextRun='{expected.isoformat()}'
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='14:00'
INFO | Delay task `Main` to {expected_other} (server_update='14:00')
INFO | config_set ":memory:": Main.Scheduler.NextRun='{expected_other.isoformat()}'
"""
