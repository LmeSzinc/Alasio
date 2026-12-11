"""
Fixtures of the tests of the config migration test tool.

The mod under test is the shipped ExampleMod, the same mod the tests of the
executor use: its version files, its index and its models are the ones it
ships, so a test states old user data in the keys the mod really has.
"""
import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger
from alasio.testing.migrate import Migrate
from tests.config.migrate.helpers import EXAMPLE_MOD

MEMORY = ':memory:'


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the shared in-memory config database around each test."""
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)
    yield
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)


@pytest.fixture
def mod(monkeypatch):
    """
    The shipped ExampleMod, loaded the way the backend loads it.
    """
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
    return Mod(ModEntry(EXAMPLE_MOD))


@pytest.fixture
def migrate(mod):
    """
    The tool, with its sandbox dropped when the test ends.
    """
    with Migrate(mod) as migrate:
        yield migrate


@pytest.fixture
def synthetic(migrate):
    """
    The tool over a chain declared in memory: there is no folder to check.
    """
    migrate.check_generation = False
    return migrate
