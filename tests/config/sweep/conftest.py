import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger

# The mod the sweep tests run on
entry = ModEntry(env.ALASIO_ROOT.joinpath('ExampleMod'))
# Importing the mod set the project root to the mod, the tests rely on the
# value, so it is set here without importing the mod
if not env.PROJECT_ROOT:
    env.set_project_root(entry.root)

env.ALASIO_ROOT.chdir_here()


@pytest.fixture(scope='module')
def example_mod():
    """The mod whose groups are validated"""
    return Mod(entry)


@pytest.fixture(autouse=True)
def backend_role(monkeypatch):
    """Load model files the way the sweep child does."""
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the in-memory config database after each test"""
    yield
    # delete_file(':memory:') will release the pool and clear the database, and
    # the pool logs what it drops: that line belongs to the teardown. The writer
    # is not captured while the test runs, so a test can drive it itself (the
    # sweep entry mutes the logger of its spawn child)
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(':memory:')
