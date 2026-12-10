"""
Fixtures of the config update tests of the example mod.

The update chain of the mod is exercised through ``alasio.testing.migrate``:
the tool writes an old user config into the memory database and runs the real
version files, the real index and the real models. A test only states the data
a user of an older release has and reads back what the chain made of it.
"""
import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.testing.migrate import Migrate


@pytest.fixture(scope='session')
def mod():
    # tests/config/conftest.py -> config -> tests -> mod root
    return Mod(ModEntry.create(__file__, uppath=3))


@pytest.fixture
def migrate(mod):
    with Migrate(mod) as migrate:
        yield migrate
