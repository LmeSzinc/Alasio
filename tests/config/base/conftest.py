import sys
from typing import TYPE_CHECKING

import pytest

from alasio.config.base import AlasioConfigBase
from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.logger import logger

if TYPE_CHECKING:
    from ExampleMod.module.config.main import main_model as main

# The mod the config tests of this folder run on
entry = ModEntry(env.ALASIO_ROOT.joinpath('ExampleMod'))
# Importing the mod set the project root to the mod, the tests rely on the
# value, so it is set here without importing the mod
if not env.PROJECT_ROOT:
    env.set_project_root(entry.root)

env.ALASIO_ROOT.chdir_here()


# Module-level fixtures shared across all test classes
@pytest.fixture(scope='module')
def example_mod():
    """Get the example mod from MOD_LOADER"""
    mod = Mod(entry)
    return mod


@pytest.fixture(scope='module')
def config_cls(example_mod):
    """Create a dynamic config class for testing"""

    class MyConfig(AlasioConfigBase):
        entry = example_mod.entry
        # Annotation mapping group name to "nav.Class"
        # Scheduler: "scheduler.Scheduler"
        Campaign: "main.Campaign"

    return MyConfig


@pytest.fixture(autouse=True)
def no_bytecode_of_the_mod(monkeypatch):
    """
    Keep the shipped mod read only while a test loads its files.

    The configs of these tests load the version files and the models of
    ``ExampleMod``, and the interpreter would drop a bytecode cache next to
    them. The tree is shared with the test files that run in parallel.
    """
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)


@pytest.fixture(autouse=True)
def backend_role(monkeypatch):
    """
    Load the model files the way the backend does.

    A worker imports the mod as a package, which these tests do not put on
    sys.path; the backend executes every model file on its own, so the log of
    a test carries only what the test does.
    """
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear memory database after each test"""
    yield
    # delete_file(':memory:') will release the pool and clear the database
    with logger.mock_capture_writer() as capture:
        SQLITE_POOL.delete_file(':memory:')
    assert capture.concat() == ''
