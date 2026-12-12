"""
The real loading path of a run: the chain through the package of the mod.

A worker runs the game script, which imports the mod as a package
(``from module.config.main.main_model import Campaign``): a version file or a
model file imported on its own would be a second copy of the helpers, the
constants and the classes of the mod. The backend serves every mod and only
validates values, so it executes the files on its own and leaves nothing of a
mod in sys.modules, which lets a whole generation be dropped.

The tests here are the only ones of the tool that put the root of the mod on
sys.path and read sys.modules: they run the shipped chain of ExampleMod end to
end, the way the process that really runs it does.

The real package import of the shipped mod runs on CI, the local run stays on the
tool tests that declare their chain in memory (``test_run.py``); set ``CI=1`` to
run this file on demand:

    CI=1 pytest tests/testing/migrate/test_run_real.py
"""
import importlib
import sys

import pytest

from alasio.ext import env
from alasio.testing.migrate import Migrate
from tests.config.migrate.helpers import EXAMPLE_MOD

pytestmark = [
    pytest.mark.skipif(
        not env.CI, reason='the real package import of the shipped mod runs on CI, '
                           'a local run stays on the in-memory chain'),
    pytest.mark.parallel,
]

# The root of the shipped mod, the folder a worker puts on sys.path
MOD_ROOT = str(EXAMPLE_MOD)
# The modules a worker gets from the package import
MAIN_MODEL = 'module.config.main.main_model'
VERSION_MODULE = 'module.config._migrate.v1'


def drop_mod_package():
    """
    Remove every module of the mod package from sys.modules.

    The name is only valid while a test holds the mod root on sys.path, so a
    test leaves sys.modules as it found it.
    """
    for name in [n for n in sys.modules if n == 'module' or n.startswith('module.')]:
        del sys.modules[name]


@pytest.fixture
def worker_package(monkeypatch):
    """
    Import ExampleMod the way a worker does: mod root first on sys.path.

    The import runs ``ExampleMod/module/__init__.py``, which points the project
    root at the mod, and it would drop bytecode caches next to the shipped
    files. A worker process is shared with the files after this one and a
    parallel file may be reading that tree, so both are kept for this block.

    Yields:
        None: The block of the test
    """
    # Nothing of the mod may be loaded before the run, so the entries seen
    # after it are the ones this run imported
    drop_mod_package()
    # Restored by monkeypatch: the value is a setting of the whole process
    monkeypatch.setattr(env, 'PROJECT_ROOT', env.PROJECT_ROOT)
    # The shipped mod stays read only, the same way the sweep test runs it
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    monkeypatch.syspath_prepend(MOD_ROOT)
    importlib.invalidate_caches()
    yield
    drop_mod_package()


class TestWorkerRole:
    """
    The tool loads the chain the way a worker does, through the package.

    A worker runs the game script, which imports the mod as a package: a
    version file imported on its own would read a second copy of the helpers
    and constants of the mod, so the run has to take the same import. The mod
    root is on sys.path here the way a worker puts it there; without it the
    loader falls back to loadpy(), which the tool test of the role covers.
    """

    def test_the_chain_runs_through_the_package_of_the_mod(self, mod, worker_package):
        with Migrate(mod) as migrate:
            migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})
            report = migrate.run(role='worker')

        assert report.capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert report.result.version.runs == (1, 2, 3)
        assert report.get_version() == 3
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        # every version file of the chain is the module of the package, not a
        # copy the loadpy() fallback would build
        assert sys.modules.get(VERSION_MODULE) is not None, \
            'the run must import the version file as a package module'
        assert callable(sys.modules[VERSION_MODULE].migrate)
        version_modules = [f'module.config._migrate.v{version}' for version in report.result.version.runs]
        assert all(name in sys.modules for name in version_modules)
        # the model is the class the game script imports, not a second class
        # built from a second execution of the file
        assert report.models[('Main', 'Emotion')] is importlib.import_module(MAIN_MODEL).Emotion

    def test_the_backend_takes_no_module_of_the_mod(self, mod, worker_package):
        """The other half of the switch: the same root on sys.path, no import"""
        with Migrate(mod) as migrate:
            migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})
            report = migrate.run()

        assert report.get_version() == 3
        # the backend validates the values on its own, so a whole generation
        # of models can be dropped without a module of the mod staying behind
        assert [n for n in sys.modules if n == 'module' or n.startswith('module.')] == []
        assert report.models[('Main', 'Emotion')].__name__ == 'Emotion'
