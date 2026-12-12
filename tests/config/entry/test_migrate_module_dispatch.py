"""
Tests of the migration script loader of a mod, ModBase.get_migrate_module().

A version file of the config migration chain lives in the config folder of the
mod, next to the model files. The loader follows the role of the process, the
same way the model loader does:

- a worker imports the file through the package of the mod, so a helper or a
  constant the script reads is the one the rest of the mod uses;
- the backend executes the file on its own, so nothing of a mod enters
  sys.modules and a whole generation can be dropped.

The tests put the mod root on sys.path like the worker does, so the mod is
imported under the same name a deployed mod uses.
"""
import importlib
import os
import sys

import pytest

from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.ext import env
from alasio.ext.path import PathStr

pytestmark = [
    pytest.mark.parallel,
]

VERSION_FILE = '_migrate/v1.py'
MODULE_NAME = 'module.config._migrate.v1'
MOD_ROOT = os.path.abspath('ExampleMod')


def make_mod():
    """
    Build a ModBase of ExampleMod.

    Returns:
        ModBase:
    """
    return ModBase(ModEntry(root=PathStr.new('ExampleMod'), data=ModEntryModel.build(name='example_mod')))


def make_library():
    """
    Build a ModBase of the library itself.

    Returns:
        ModBase:
    """
    return ModBase(ModEntry.alasio)


@pytest.fixture
def worker_package(monkeypatch):
    """
    Import ExampleMod the way a worker does: mod root first on sys.path.

    Yields:
        None: The block of the test
    """
    monkeypatch.syspath_prepend(MOD_ROOT)
    importlib.invalidate_caches()
    yield
    # leave sys.modules as found, the name is only valid while the test runs
    for name in [n for n in sys.modules if n == 'module' or n.startswith('module.')]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def restore_role():
    """Leave the role as it was found."""
    role = env.PROCESS_ROLE
    yield
    env.PROCESS_ROLE = role


@pytest.fixture(autouse=True)
def no_side_effect_of_the_import(monkeypatch):
    """
    Keep the package import of the mod inside this test.

    Restores the project root the package of the mod points at the mod, and
    keeps the interpreter from writing a bytecode cache next to the shipped
    files: the tree is shared with the test files that run in parallel.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
    """
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    monkeypatch.setattr(env, 'PROJECT_ROOT', env.PROJECT_ROOT)


class TestWorkerRole:
    """
    A worker loads the version file through the package of the mod.
    """

    def test_is_the_module_of_the_package(self, monkeypatch, worker_package):
        """The module is the one the package import gives, not a second copy."""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'worker')
        module = make_mod().get_migrate_module(VERSION_FILE)
        assert module is importlib.import_module(MODULE_NAME)
        assert callable(module.migrate)

    def test_the_function_migrates_a_row(self, monkeypatch, worker_package):
        """The loaded file is the shipped version file of the mod."""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'worker')
        module = make_mod().get_migrate_module(VERSION_FILE)
        row = {'Mode': 'ignore'}
        module.migrate(row)
        assert row == {'Mode': 'calculate_ignore'}

    def test_falls_back_to_loadpy_without_a_package(self, monkeypatch, worker_package):
        """A mod not imported as a package is still loadable."""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'worker')
        mod = make_mod()
        monkeypatch.setattr(type(mod), 'package_name', property(lambda self: ''), raising=False)
        module = mod.get_migrate_module(VERSION_FILE)
        assert MODULE_NAME not in sys.modules
        row = {'Mode': 'ignore'}
        module.migrate(row)
        assert row == {'Mode': 'calculate_ignore'}


class TestBackendRole:
    """
    The backend executes the version file on its own.
    """

    def test_does_not_touch_sys_modules(self, monkeypatch):
        """The file of a mod is never imported under a package name."""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
        monkeypatch.delitem(sys.modules, MODULE_NAME, raising=False)
        module = make_mod().get_migrate_module(VERSION_FILE)
        assert MODULE_NAME not in sys.modules
        assert callable(module.migrate)

    def test_a_file_is_loaded_once_per_process(self, monkeypatch):
        """Two configs of one mod share the module of a version file."""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
        first = make_mod().get_migrate_module(VERSION_FILE)
        second = make_mod().get_migrate_module(VERSION_FILE)
        assert first is second

    def test_a_missing_file_raises(self, monkeypatch):
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
        with pytest.raises(ImportError):
            make_mod().get_migrate_module('_migrate/v99.py')

    def test_a_file_that_is_not_python_raises(self, monkeypatch):
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
        with pytest.raises(ImportError):
            make_mod().get_migrate_module('_migrate/v1.txt')


class TestLibrary:
    """
    The chain of the library lives in ``alasio/config/_migrate``, inside the
    package of the library, and is loaded like any other file of the library.
    """

    LIBRARY_FILE = 'migrate/runner.py'
    LIBRARY_MODULE = 'alasio.config.migrate.runner'

    def test_a_worker_imports_it_through_the_library(self, monkeypatch):
        """The module is the one the library itself imports, not a copy"""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'worker')
        module = make_library().get_migrate_module(self.LIBRARY_FILE)
        assert module is importlib.import_module(self.LIBRARY_MODULE)

    def test_the_backend_loads_it_on_its_own(self, monkeypatch):
        """Nothing of the library enters sys.modules beyond what the process has"""
        monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
        module = make_library().get_migrate_module(self.LIBRARY_FILE)
        assert callable(module.ConfigMigrator)
        # a separate copy of the file, the class of the process is another one
        assert module.ConfigMigrator is not importlib.import_module(self.LIBRARY_MODULE).ConfigMigrator
