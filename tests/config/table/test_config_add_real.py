"""
Tests of the version record a new config is created with, run on CI.

A config is created at the versions its mod declares: its data is written by the
current model, so the chain of migrations must not run over it. The record is
written together with the mod key, so a config never exists without it.

A config created before the versions were recorded has no record at all, and the
migration takes it as version 0 of the mod it names, see ConfigMigrator.

config_add() and config_copy() are file operations: a config name is refused
when it is ':memory:', and the table writes the file of the config, which sqlite
writes through its own library, the one the in-memory filesystem does not cover.
The tests of this file therefore use a real database file and only CI runs them.
The root is a folder of the disposable folder of the repository, unique per
process, so the parallel runs never share a file.
"""
import os
import shutil
from types import SimpleNamespace

import pytest

from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.config.table.scan import ScanTable
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger

pytestmark = [
    pytest.mark.skipif(
        not env.CI,
        reason='a config is a real database file, the in-memory suite covers the readers of one'),
    pytest.mark.parallel,
]

CONFIG_NAME = 'test_config'
COPY_NAME = f'{CONFIG_NAME}_copy'
MOD_NAME = 'example_mod'


@pytest.fixture(autouse=True)
def project_root(monkeypatch):
    """
    Point the project root at a folder of this test, so a config is its file.

    The scan table is a singleton that holds the root it was created with, so it
    is dropped around every test.
    """
    root = env.ALASIO_TEMP.joinpath(f'config_add/{os.getpid()}')
    folder = root.joinpath('config')
    shutil.rmtree(str(root), ignore_errors=True)
    os.makedirs(str(folder), exist_ok=True)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    ScanTable.singleton_clear()
    yield
    ScanTable.singleton_clear()
    with logger.mock_capture_writer():
        for name in (CONFIG_NAME, COPY_NAME):
            SQLITE_POOL.delete_file(f'{folder}/{name}.db')
    shutil.rmtree(str(root), ignore_errors=True)


@pytest.fixture
def table():
    return ScanTable()


def make_mod(version=3, alasio_version=2):
    """
    A mod of the shape the table reads: its name and the versions it declares.

    Returns:
        SimpleNamespace: name and the two config versions
    """
    return SimpleNamespace(name=MOD_NAME, config_version=version, alasio_config_version=alasio_version)


class TestCreate:
    def test_a_new_config_records_the_versions_of_its_mod(self, table):
        with logger.mock_capture_writer() as capture:
            table.config_add(CONFIG_NAME, make_mod(version=3, alasio_version=2))
        assert capture.concat() == f"""\
INFO | config_add: name="{CONFIG_NAME}", mod="{MOD_NAME}", version=3, alasio_version=2
"""

        key_table = AlasioKeyTable(CONFIG_NAME)
        assert key_table.mod_get() == MOD_NAME
        assert key_table.config_version_get() == ConfigVersion(
            mod=MOD_NAME, version=3, alasio_version=2)

    def test_a_new_config_without_a_chain_records_zero(self, table):
        """A mod without a version file still records the fact it is at 0"""
        with logger.mock_capture_writer() as capture:
            table.config_add(CONFIG_NAME, make_mod(version=0, alasio_version=0))
        assert capture.concat() == f"""\
INFO | config_add: name="{CONFIG_NAME}", mod="{MOD_NAME}", version=0, alasio_version=0
"""

        record = AlasioKeyTable(CONFIG_NAME).config_version_get()
        assert record == ConfigVersion(mod=MOD_NAME, version=0, alasio_version=0)

    def test_the_record_names_the_versions_it_was_created_with(self, table):
        with logger.mock_capture_writer() as capture:
            table.config_add(CONFIG_NAME, make_mod(version=1, alasio_version=0))

        assert capture.concat() == f"""\
INFO | config_add: name="{CONFIG_NAME}", mod="{MOD_NAME}", version=1, alasio_version=0
"""

    def test_an_existing_config_is_refused(self, table):
        with logger.mock_capture_writer() as capture:
            table.config_add(CONFIG_NAME, make_mod(version=1, alasio_version=0))
        assert capture.concat() == f"""\
INFO | config_add: name="{CONFIG_NAME}", mod="{MOD_NAME}", version=1, alasio_version=0
"""

        with pytest.raises(Exception) as excinfo:
            table.config_add(CONFIG_NAME, make_mod(version=2, alasio_version=0))
        assert 'already exists' in str(excinfo.value)
        # the refused call wrote nothing: the record is the one of the first call
        assert AlasioKeyTable(CONFIG_NAME).config_version_get() == ConfigVersion(
            mod=MOD_NAME, version=1, alasio_version=0)

    def test_an_invalid_name_is_refused(self, table):
        with pytest.raises(Exception):
            table.config_add('', make_mod())


class TestCopy:
    def test_a_copied_config_keeps_the_record(self, table):
        """A copy is the same data, so it is the same versions"""
        with logger.mock_capture_writer() as capture:
            table.config_add(CONFIG_NAME, make_mod(version=3, alasio_version=2))
        assert capture.concat() == f"""\
INFO | config_add: name="{CONFIG_NAME}", mod="{MOD_NAME}", version=3, alasio_version=2
"""

        with logger.mock_capture_writer() as capture:
            table.config_copy(CONFIG_NAME, COPY_NAME)
        assert capture.concat() == f"""\
INFO | config_copy: source="{CONFIG_NAME}", target="{COPY_NAME}"
"""

        assert AlasioKeyTable(COPY_NAME).config_version_get() == ConfigVersion(
            mod=MOD_NAME, version=3, alasio_version=2)
