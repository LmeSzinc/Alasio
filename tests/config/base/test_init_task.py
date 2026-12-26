"""
Tests for the task lifecycle of a config, see alasio/config/base/config_access.py.

`init_task(task)` binds the config to a task: the groups of the task are loaded
from the config, and the groups of the previous task are released. A template
config has no database, binding a task only sets the task of the config, every
group still reads its default. The template config notice is for the user of the
backend, a test or a dev tool without a backend does not need it.
"""
import pytest

from alasio.backend.worker.bridge import BackendBridge
from alasio.config.alasio.group_proxy import GroupProxy
from alasio.db.conn import SQLITE_POOL
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

# Use a single test config for all tests to reduce file creation
TEST_CONFIG_NAME = ':memory:'
NOTICE = 'Using template config, which is read only'


def new_config(config_cls, name=TEST_CONFIG_NAME, task='Main'):
    """Create a config and assert the complete log of the construction."""
    with logger.mock_capture_writer() as capture:
        config = config_cls(name, task=task)
    assert capture.concat() == f"""\
INFO | Init config="{name}" as mod="example_mod"
INFO | [ConfigMigration] "{name}" example_mod v0 -> v3
"""
    return config


@pytest.fixture
def backend_inited():
    """
    The state BackendBridge has in a process with a backend, restored afterwards
    """
    backend = BackendBridge()
    previous = backend.inited
    backend.inited = True
    yield backend
    backend.inited = previous


class TestInitTaskBindsTask:
    """
    init_task(task) binds the config to a task: the groups of the task are loaded,
    and the groups of the previous task are released
    """

    def test_binds_the_task_of_a_config_without_a_task(self, config_cls):
        """A config created without a task is bound to a task by init_task(task)."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME, task='')
        assert config.task == ''

        config.init_task('Main')

        assert config.task == 'Main'
        assert type(config.Campaign) is GroupProxy
        assert ('Main', 'Campaign') in config._dict_group

    def test_keeps_the_task_without_an_argument(self, config_cls):
        """init_task() without an argument keeps the task of the config."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME, task='Dashboard')
        config.init_task('Main')

        config.init_task()

        assert config.task == 'Main'
        assert type(config.Campaign) is GroupProxy

    def test_rebinds_another_task(self, config_cls):
        """The groups of the previous task are released on a rebind."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME)
        assert type(config.Campaign) is GroupProxy

        config.init_task('Dashboard')

        assert config.task == 'Dashboard'
        # Campaign belongs to Main, it is not bound to Dashboard
        assert type(config.Campaign) is not GroupProxy
        assert ('Main', 'Campaign') not in config._dict_group

    def test_binds_the_same_task_again(self, config_cls):
        """Binding the task the config already has reloads the groups."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME)

        config.init_task('Main')

        assert config.task == 'Main'
        assert type(config.Campaign) is GroupProxy

    def test_loads_the_values_of_the_task_it_binds(self, config_cls):
        """The values saved for a task are loaded when it is bound again."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME)
        with logger.mock_capture_writer() as capture:
            config.Campaign.Name = '7-2'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Name='7-2'
"""

        config.init_task('Dashboard')
        config.init_task('Main')

        assert config.task == 'Main'
        assert type(config.Campaign) is GroupProxy
        assert config.Campaign.Name == '7-2'

    def test_binds_group_pre_cached_by_cross_get(self, config_cls):
        """A group pre-cached in _dict_group by cross_get() is still bound as GroupProxy by init_task()."""
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Campaign.Name = '7-2'
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Campaign.Name='7-2'
"""

        config = config_cls(TEST_CONFIG_NAME, task='')
        assert config.cross_get('Main', 'Campaign', 'Name') == '7-2'
        assert ('Main', 'Campaign') in config._dict_group
        assert 'Campaign' not in config.__dict__

        config.task = 'Main'
        config.init_task()

        assert type(config.Campaign) is GroupProxy
        assert config.Campaign.Name == '7-2'
        # Writes through the bound GroupProxy must persist to DB
        with logger.mock_capture_writer() as capture:
            config.Campaign.Name = '8-4'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Name='8-4'
"""
        assert config_cls(TEST_CONFIG_NAME, task='Main').Campaign.Name == '8-4'

    def test_binds_scheduler_pre_cached_by_get_task_schedule(self, config_cls):
        """
        get_task_schedule() pre-caches (task, 'Scheduler') in _dict_group without binding
        self.Scheduler. Subsequent init_task() must still bind self.Scheduler as a GroupProxy
        wrapping the task's actual Scheduler model rather than falling back to default Scheduler.
        """
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Scheduler.Enable = True
            setup.Scheduler.ServerUpdate = '04:00'
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Scheduler.Enable=True
INFO | config_set ":memory:": Main.Scheduler.ServerUpdate='04:00'
"""

        config = config_cls(TEST_CONFIG_NAME, task='')
        config.release()
        config.get_task_schedule()
        assert ('Main', 'Scheduler') in config._dict_group
        assert 'Scheduler' not in config.__dict__

        config.task = 'Main'
        config.init_task()

        assert type(config.Scheduler) is GroupProxy
        assert config.Scheduler.Enable is True
        assert config.Scheduler.ServerUpdate == '04:00'
        # Writes to config.Scheduler must persist to DB
        with logger.mock_capture_writer() as capture:
            config.Scheduler.Enable = False
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Scheduler.Enable=False
"""
        assert config_cls(TEST_CONFIG_NAME, task='Main').Scheduler.Enable is False

    def test_replaces_default_group_bound_by_getattr(self, config_cls):
        """A default group bound by unbound access is replaced by the proxied group on init_task()."""
        with logger.mock_capture_writer() as capture:
            setup = config_cls(TEST_CONFIG_NAME, task='Main')
            setup.Campaign.Name = '7-2'
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
INFO | config_set ":memory:": Main.Campaign.Name='7-2'
"""

        config = config_cls(TEST_CONFIG_NAME, task='')
        # Accessing an unbound group binds a plain default struct
        default = config.Campaign
        assert type(default) is not GroupProxy
        assert default.Name == '12-4'

        config.task = 'Main'
        config.init_task()

        assert type(config.Campaign) is GroupProxy
        assert config.Campaign is not default
        assert config.Campaign.Name == '7-2'
        with logger.mock_capture_writer() as capture:
            config.Campaign.Name = '8-4'
        assert capture.concat() == """\
INFO | config_set ":memory:": Main.Campaign.Name='8-4'
"""
        assert config_cls(TEST_CONFIG_NAME, task='Main').Campaign.Name == '8-4'

    def test_rebinds_proxy_bound_to_another_task(self, config_cls):
        """A cached GroupProxy for the same object but another task is replaced by init_task()."""
        config = new_config(config_cls, name=TEST_CONFIG_NAME)

        # Simulate a proxy that points at the right object but carries stale task metadata
        config.__dict__['Campaign'] = GroupProxy(
            _obj=config.Campaign._obj, _config=config, _task='Other', _group='Campaign')

        config.init_task()

        assert type(config.Campaign) is GroupProxy
        assert config.Campaign._task == 'Main'
        assert config.Campaign._group == 'Campaign'


class TestInitTaskTemplateConfig:
    """
    A template config is read only and has no database: binding a task sets the
    task of the config, and every group still reads its default
    """

    def test_binds_the_task_of_a_template_config(self, config_cls):
        config = config_cls('template')
        assert config.task == ''

        config.init_task('Main')

        assert config.task == 'Main'
        assert config.is_template_config is True

    def test_reads_defaults_without_a_database(self, config_cls):
        # Pools left by the tests before this one are not the ones under test
        before = set(SQLITE_POOL.all_pool)

        config = config_cls('template')
        config.init_task('Main')

        assert len(config._dict_row) == 0
        assert len(config._dict_group) == 0
        # Default of Campaign.Name in the example mod, see main_model.py
        assert config.Campaign.Name == '12-4'
        # No database was opened, the group above read its default in memory
        assert set(SQLITE_POOL.all_pool) == before


class TestTemplateConfigNotice:
    """
    The notice of a template config is logged when a backend is inited, the user
    of the backend is the one it is written for
    """

    def test_without_a_backend(self, config_cls):
        with logger.mock_capture_writer() as capture:
            config_cls('template')

        assert capture.concat() == ''

    def test_with_a_backend(self, config_cls, backend_inited):
        with logger.mock_capture_writer() as capture:
            config_cls('template')

        assert capture.concat() == f'INFO | {NOTICE}\n'
