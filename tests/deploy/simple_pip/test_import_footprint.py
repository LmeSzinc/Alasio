"""
Import tests of the pip channel.

A mod whose folder already satisfies every pin must not pay for the install
channel: the update flow imports InstallBase before it reads the requirements
file, and the install of a satisfied pin answers from the listing of the folder
by the text of the version it records, so neither the channel, nor the
downloader of the index, nor the installer, nor the two archive handlers of a
wheel may be loaded by that path.

The code under measurement lives in tests/deploy/simple_pip/import_entry.py,
organized like alasio/backend/entry.py: the module is a process boundary, it
imports the standard library at module level and every project module inside a
function. HeavyImportTest pickles a callback into a spawned subprocess by
module path, so a callback defined here would start that child with pytest and
everything pytest holds, and the measurement could not tell the imports of the
flow from the imports of the parent.

Both steps of the flow share one spawned child: the module the flow imports,
then the flow itself. A spawn is the expensive part of the case, and the two
steps are the two halves of the same start up.

HeavyImportTest reports the modules that appear in the child between the
baseline and the end of the callback, so a module the child holds before the
callback starts is never reported. The callback therefore checks the module
table of the child itself at every step, which fails a contaminated child
instead of passing it for free.

The pins of the requirements file are the input of the install decisions, so
the fixture provides them as data: the read of the file is a step of its own,
and its parse validates every line with the PEP 440 specifier parser of the
download layer. The import of the flow and the install of a satisfied pin may
load no part of that layer: neither the channel, nor the downloader and its
PEP 440 parser, nor the http client of the downloader, nor the installer.
"""
import pytest

from tests.deploy.simple_pip.import_entry import WATCHED, run_satisfied_flow

pytestmark = [
    pytest.mark.parallel,
]


class TestGuardedChild:
    """The check the spawned child runs on itself."""

    def test_a_loaded_module_is_reported(self):
        """The guard fires when a watched module is loaded.

        pytest holds csv and zipfile at its own start up, so the test process
        is a loaded environment without spawning anything: a guard that
        answered nothing would let the case below pass for free.
        """
        from tests.deploy.simple_pip.import_entry import assert_no_watched_module

        with pytest.raises(AssertionError) as caught:
            assert_no_watched_module('the pytest process')

        reported = str(caught.value)
        assert 'csv' in reported
        assert 'zipfile' in reported

    def test_a_submodule_of_a_watched_package_is_reported(self, monkeypatch):
        """A watched package is watched whole: a module below it is the package
        loaded, whatever module of it the flow reached first."""
        import sys
        import types

        from tests.deploy.simple_pip import import_entry

        monkeypatch.setattr(
            import_entry, 'WATCHED', ('alasio.deploy.pip_download',))
        name = 'alasio.deploy.pip_download._fake_probe'
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))

        with pytest.raises(AssertionError) as caught:
            import_entry.assert_no_watched_module('the test')

        assert name in str(caught.value)


class TestSatisfiedPin:
    """A pin the folder already holds at its version."""

    def test_no_download_layer_is_loaded(self):
        """The import of the flow and the install of a satisfied pin load none
        of the download layer: not the channel, not the downloader of the
        index, not its PEP 440 parser, not the installer, not the two archive
        handlers, measured in one spawned child."""
        from tests.backend.import_testing import HeavyImportTest

        HeavyImportTest(
            WATCHED, 'satisfied flow', timeout=120,
        ).run_test(run_satisfied_flow)
