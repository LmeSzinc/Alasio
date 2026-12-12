"""
Fixtures of the tests of the config migration test tool.

The mod under test is the shipped ExampleMod, the same mod the tests of the
executor use: its version files, its index and its models are the ones it
ships, so a test states old user data in the keys the mod really has.
"""
import sys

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
def no_bytecode_of_the_mod(monkeypatch):
    """
    Keep the shipped mod read only while a test loads its files.

    The tool runs the real chain, so the interpreter would drop a bytecode cache
    next to the version files and the models of ``ExampleMod``. The tree is
    shared with the test files that run in parallel, one of which snapshots it.
    """
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the shared in-memory config database around each test."""
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)
    yield
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)


@pytest.fixture(autouse=True)
def clear_generation_checks():
    """
    Forget the generation check of every mod around each test.

    The tool keeps the answer per mod for the whole process, because a session of
    the tests of a mod does not change its generated files. The tests of the tool
    do change what the check reads (they patch the index of a mod, its declared
    version, the chain of alasio), so they start from no answer.
    """
    Migrate.clear_generation_checks()
    yield
    Migrate.clear_generation_checks()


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
