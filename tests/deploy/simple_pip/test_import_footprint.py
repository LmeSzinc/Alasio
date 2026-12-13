"""
Import tests of the pip channel.

A mod whose folder already satisfies every pin must not pay for the download
layer: the update flow imports InstallBase before it reads the requirements
file, and the install of a satisfied pin answers from the listing of the
folder, so neither the downloader of the index, nor the installer, nor the two
archive handlers of a wheel may be loaded by that path.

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

A pin of the requirements file is compared with the PEP 440 parser of
alasio.deploy.pip_download (the _version and _specifiers modules a requirement
reads), that parse is what lets the flow compare a pin at all. The downloader,
its http client and the installer stay unloaded.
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


class TestSatisfiedPin:
    """A pin the folder already holds at its version."""

    def test_no_download_layer_is_loaded(self):
        """The import of the channel and the install of a satisfied pin load
        neither the downloader, nor the installer, nor the two archive
        handlers, measured in one spawned child."""
        from tests.backend.import_testing import HeavyImportTest

        HeavyImportTest(
            WATCHED, 'satisfied flow', timeout=120,
        ).run_test(run_satisfied_flow)
