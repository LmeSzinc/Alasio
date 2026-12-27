"""
The config of a name that maps to a real file, run on CI.

An empty config name is the base config of the project: it maps to
``<PROJECT_ROOT>/config/.db``, a real database file, which sqlite writes through
its own library -- the part the in-memory filesystem of the suite does not cover.
Every other test of the config base class names ':memory:' and stays local, see
test_access.py; this file writes a database to the real disk and only CI runs it.

The project root is a folder of the disposable folder of the repository, unique
per process, so a parallel run never shares it, and the pooled connection is
released before the folder goes, so the file can be removed on Windows.
"""
import os
from typing import TYPE_CHECKING

import pytest

from alasio.config.base import AlasioConfigBase
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger

if TYPE_CHECKING:
    from alasio.config.alasio import alasio_model as scheduler

pytestmark = [
    pytest.mark.skipif(
        not env.CI,
        reason='an empty config name maps to a real database file, the rest of the suite is in memory'),
    pytest.mark.parallel,
]


class TestAlasioConfigBase:
    """The tests of the base class that need a config file of the real disk."""

    def test_empty_config_name_creates_file(self, example_mod, monkeypatch):
        """Test config with empty name works as a base config"""
        # an empty name maps to <PROJECT_ROOT>/config/.db, point the project
        # root at temp/ so the database does not land in a real project root
        root = env.ALASIO_TEMP.joinpath(f'config_empty_name_{os.getpid()}')
        monkeypatch.setattr(env, 'PROJECT_ROOT', root)

        class EmptyNameConfig(AlasioConfigBase):
            entry = example_mod.entry
            Scheduler: "scheduler.Scheduler"

        try:
            with logger.mock_capture_writer() as capture:
                cfg = EmptyNameConfig('', task='')
            assert capture.concat() == f"""\
INFO | Init config="" as mod="{example_mod.name}"
INFO | [ConfigMigration] "" {example_mod.name} v0 -> v{example_mod.config_version}
"""
            # Should not crash
            assert cfg.config_name == ''
            assert cfg.task == ''
        finally:
            # release the pooled connection, then the temp folder can be
            # removed on Windows
            SQLITE_POOL.delete_file(root.joinpath('config/.db'))
            root.folder_rmtree()
