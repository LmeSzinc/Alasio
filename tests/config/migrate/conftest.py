import sys

import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger
from tests.config.migrate.helpers import EXAMPLE_MOD

MEMORY = ':memory:'


@pytest.fixture(autouse=True)
def no_bytecode_of_the_mod(monkeypatch):
    """
    Keep the shipped mod read only while a test loads its files.

    The chain loads the version files and the models of ``ExampleMod``, and the
    interpreter would drop a bytecode cache next to every one of them. The tree
    is shared with the files that run in parallel, one of which snapshots it, so
    the cache is off for the tests of this folder.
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


@pytest.fixture
def mod(monkeypatch):
    """
    The shipped ExampleMod.

    The models load the way the backend loads them: every file is executed on
    its own, the classes of the test process stay untouched.
    """
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
    return Mod(ModEntry(EXAMPLE_MOD))
