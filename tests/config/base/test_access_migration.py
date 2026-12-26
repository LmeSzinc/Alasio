"""
Tests of the config migration a worker runs when it loads a config

The config under test is the shipped ExampleMod over the memory database of the
config tests: the rows are stated in the keys the mod really has and the chain
that converts them is the one the mod ships (see tests/config/migrate).

The backend runs the same chains for every config at its startup. The worker
runs them here because it may start between the moment the new files land and
the restart that serves them, and because a config can be created by hand while
the process runs.
"""
import pytest

from alasio.config.base import config_access
from alasio.config.table.key import ConfigVersion
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger
from tests.config.migrate.helpers import (
    MOD_NAME, read_row, read_version, row_value, write_mod, write_row, write_version
)

pytestmark = [
    pytest.mark.parallel,
]


class TestConfigMigrationOnLoad:
    """The pass config_cache() runs before it reads the rows"""

    @pytest.fixture(autouse=True)
    def config_role(self, monkeypatch):
        """
        Load the version files and the models the way the backend does

        The test process imports no package of the mod (a worker puts the mod
        root on sys.path and imports its entry file), so every file is executed
        on its own: the log of a test carries the chain alone.
        """
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')

    def test_an_old_config_is_brought_to_the_target_version(self, config_cls, example_mod):
        """
        A config behind the chain is migrated on load, and the snapshot the
        config binds is the rows the chain produced
        """
        write_mod()
        # the config is behind the chain of the mod, the library is the release in
        # use: its chain has already run, and a library release does not change
        # the expectation of a test of the mod
        write_version(0, alasio_version=example_mod.alasio_config_version)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert read_version() == ConfigVersion(
            mod=MOD_NAME, version=3, alasio_version=example_mod.alasio_config_version)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert config.Emotion.Mode == 'calculate_ignore'

    def test_a_config_at_the_target_version_writes_nothing(self, config_cls, example_mod):
        """The chains are idempotent: a converged config answers with key reads"""
        write_mod()
        write_version(3, alasio_version=example_mod.alasio_config_version)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        stored = read_row('Main', 'Emotion').value

        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')

        assert capture.concat() == ''
        assert read_row('Main', 'Emotion').value == stored
        # the chain did not run again, so the stored setting is the user's one
        assert config.Emotion.Mode == 'ignore'

    def test_the_rows_are_migrated_before_the_snapshot_is_read(self, config_cls, monkeypatch):
        """
        The migration runs with the pool reduced to one connection, and the
        rows it writes are the rows the snapshot of the same call reads
        """
        seen = []

        def migrate_config(mod, config_name):
            seen.append((config_name, SQLITE_POOL.pool_size))
            write_row('Main', 'Emotion', {'Mode': 'calculate_ignore'})

        monkeypatch.setattr(config_access, 'migrate_config', migrate_config)
        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
"""

        assert seen == [(':memory:', 1)]
        assert config.Emotion.Mode == 'calculate_ignore'

    def test_a_cached_config_does_not_migrate_again(self, config_cls, monkeypatch):
        """The pass belongs to the load: a warm cache is just returned"""
        calls = []
        monkeypatch.setattr(config_access, 'migrate_config', lambda mod, name: calls.append(name))
        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
"""
        config.config_cache()
        assert calls == [':memory:']

    def test_a_released_config_migrates_on_the_next_load(self, config_cls, monkeypatch):
        """A reload is a load: the snapshot is read again, so the data is brought again"""
        calls = []
        monkeypatch.setattr(config_access, 'migrate_config', lambda mod, name: calls.append(name))
        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')
        assert capture.concat() == """\
INFO | Init config=":memory:" as mod="example_mod"
"""
        config.release()
        config.init_task()
        assert calls == [':memory:', ':memory:']

    def test_a_template_config_does_not_migrate(self, config_cls, monkeypatch):
        """A template config is read only: it holds no config data to bring"""
        calls = []
        monkeypatch.setattr(config_access, 'migrate_config', lambda mod, name: calls.append(name))
        config = config_cls('template_example', task='Main')
        assert config.is_template_config is True
        assert calls == []

    def test_a_config_of_another_mod_is_not_migrated(self, config_cls):
        """The chain of this mod must not rewrite the rows of another mod"""
        write_mod('other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            config = config_cls(':memory:', task='Main')

        assert capture.concat() == """\
WARNING | Loading config=":memory:" mod="other_mod" as mod="example_mod", maybe wrong config? Config data sweep is skipped for it.
"""
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
        assert config.Emotion.Mode == 'ignore'
