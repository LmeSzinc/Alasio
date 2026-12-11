"""
Tests for the startup config migration gate (config_migration/gate.py)

The migrator of the chains and the mod loader are stand-ins: the gate decides
which config runs against which mod and contains the failures, the chains
themselves are tested with the runner.
"""
import pytest

from alasio.backend.config_migration import gate as gate_module
from alasio.config.table.scan import ConfigInfo
from alasio.config.update.model import ConfigMigrationResult
from alasio.logger import logger


class FakeMod:
    """A mod of the loader, only its name is read"""

    def __init__(self, name):
        self.name = name


class FakeLoader:
    """The mod loader: a fixed mod dict"""

    def __init__(self, mods):
        self.dict_mod = mods


class FakeMigrator:
    """
    The migrator of one config: recorded instead of executed

    ``results`` maps a config name to the status of its run, ``errors`` to the
    exception its ``ensure()`` raises.
    """
    calls = []
    results = {}
    errors = {}

    def __init__(self, mod, config_name, on_step=None):
        self.mod = mod
        self.config_name = config_name

    def ensure(self):
        FakeMigrator.calls.append((self.mod.name, self.config_name))
        error = FakeMigrator.errors.get(self.config_name)
        if error is not None:
            raise error
        status = FakeMigrator.results.get(self.config_name, 'up_to_date')
        return ConfigMigrationResult.create(
            self.config_name, self.mod.name, status, 0.0, 0)


def info(name, mod):
    """The scan row of a config of a mod"""
    return ConfigInfo(name=name, mod=mod, gid=1, iid=1)


class FakeScan:
    """ConfigScanSource stand-in: fixed data, all refreshes recorded"""

    data = {}
    forces = []

    def __init__(self):
        pass

    async def reinit(self, force=False):
        FakeScan.forces.append(force)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    """A loader with two mods, the fakes, no state of a former test"""
    FakeMigrator.calls = []
    FakeMigrator.results = {}
    FakeMigrator.errors = {}
    FakeScan.data = {}
    FakeScan.forces = []
    monkeypatch.setattr(gate_module, 'MOD_LOADER', FakeLoader({
        'mod_a': FakeMod('mod_a'),
        'mod_b': FakeMod('mod_b'),
    }))
    monkeypatch.setattr(gate_module, 'ConfigMigrator', FakeMigrator)
    monkeypatch.setattr(gate_module, 'ConfigScanSource', FakeScan)


class TestMigrateConfigs:
    """The gate over the configs of the scan"""

    def test_every_config_runs_against_the_mod_of_its_row(self):
        """Each config is migrated by its own mod, in the order of the scan"""
        results = gate_module.migrate_configs({
            'cfg_a': info('cfg_a', 'mod_a'),
            'cfg_b': info('cfg_b', 'mod_b'),
        })
        assert FakeMigrator.calls == [('mod_a', 'cfg_a'), ('mod_b', 'cfg_b')]
        assert [result.status for result in results] == ['up_to_date', 'up_to_date']

    def test_a_config_of_an_uninstalled_mod_is_left_alone(self):
        """
        A mod that is no longer installed has no chain to run: the config is
        reported and skipped, the other configs still migrate
        """
        with logger.mock_capture_writer() as capture:
            results = gate_module.migrate_configs({
                'cfg_a': info('cfg_a', 'gone'),
                'cfg_b': info('cfg_b', 'mod_b'),
            })
        assert FakeMigrator.calls == [('mod_b', 'cfg_b')]
        assert [result.config for result in results] == ['cfg_b']
        assert capture.concat() == """\
WARNING | [ConfigMigration] "cfg_a" belongs to mod "gone", which is not installed: the config is left as it is
"""

    def test_a_failed_config_does_not_stop_the_next_one(self):
        """An error of one config is reported, the next config still migrates"""
        FakeMigrator.errors['cfg_a'] = OSError('the database is broken')
        with logger.mock_capture_writer() as capture:
            results = gate_module.migrate_configs({
                'cfg_a': info('cfg_a', 'mod_a'),
                'cfg_b': info('cfg_b', 'mod_b'),
            })
        assert FakeMigrator.calls == [('mod_a', 'cfg_a'), ('mod_b', 'cfg_b')]
        assert [result.config for result in results] == ['cfg_b']
        lines = capture.concat().splitlines()
        assert lines[0] == 'WARNING | [ConfigMigration] "cfg_a": OSError: the database is broken'
        # the traceback of the unexpected error follows the message
        assert len(lines) > 1

    def test_a_migrated_and_a_skipped_config_are_summarized(self):
        """One line reports the pass once a config moved or was left behind"""
        FakeMigrator.results['cfg_a'] = 'migrated'
        FakeMigrator.results['cfg_b'] = 'skipped'
        with logger.mock_capture_writer() as capture:
            gate_module.migrate_configs({
                'cfg_a': info('cfg_a', 'mod_a'),
                'cfg_b': info('cfg_b', 'mod_b'),
            })
        assert capture.concat() == """\
INFO | [ConfigMigration] Checked 2 configs: 1 migrated, 1 skipped
"""

    def test_a_converged_install_writes_no_log(self):
        """Every config at its target versions: the startup stays quiet"""
        with logger.mock_capture_writer() as capture:
            gate_module.migrate_configs({
                'cfg_a': info('cfg_a', 'mod_a'),
                'cfg_b': info('cfg_b', 'mod_b'),
            })
        assert capture.concat() == ''

    def test_a_broken_mod_list_migrates_nothing(self, monkeypatch):
        """A loader that cannot build its mod list is reported, not raised"""

        class BrokenLoader:
            @property
            def dict_mod(self):
                raise OSError('the declaration cannot be read')

        monkeypatch.setattr(gate_module, 'MOD_LOADER', BrokenLoader())
        with logger.mock_capture_writer() as capture:
            results = gate_module.migrate_configs({'cfg_a': info('cfg_a', 'mod_a')})
        assert results == []
        assert FakeMigrator.calls == []
        assert capture.concat() == """\
WARNING | [ConfigMigration] The mods cannot be loaded: OSError: the declaration cannot be read
"""


class TestMigrateScannedConfigs:
    """The backend entry: the scan refresh and the thread hop of the pass"""

    @pytest.mark.trio
    async def test_migrates_the_scanned_configs(self):
        """The rows of the scan are the configs of the pass, in scan order"""
        FakeScan.data = {
            'cfg_a': info('cfg_a', 'mod_a'),
            'cfg_b': info('cfg_b', 'mod_b'),
        }
        await gate_module.migrate_scanned_configs()
        # one forced refresh: the configs to migrate are the folder as it is now
        assert FakeScan.forces == [True]
        assert FakeMigrator.calls == [('mod_a', 'cfg_a'), ('mod_b', 'cfg_b')]

    @pytest.mark.trio
    async def test_a_failed_scan_falls_back_to_the_current_data(self, monkeypatch):
        """A refresh that fails must not abandon the pass: the last scan runs"""
        class FailingScan(FakeScan):
            async def reinit(self, force=False):
                raise OSError('scan is broken')

        FakeScan.data = {'cfg_a': info('cfg_a', 'mod_a')}
        monkeypatch.setattr(gate_module, 'ConfigScanSource', FailingScan)
        with logger.mock_capture_writer() as capture:
            await gate_module.migrate_scanned_configs()
        assert FakeMigrator.calls == [('mod_a', 'cfg_a')]
        assert capture.concat() == """\
WARNING | [ConfigMigration] Config scan refresh failed, using the last scan: OSError: scan is broken
"""

    @pytest.mark.trio
    async def test_no_config_does_not_run_the_migration(self):
        """An install without configs has nothing to migrate and writes one line"""
        with logger.mock_capture_writer() as capture:
            await gate_module.migrate_scanned_configs()
        assert FakeMigrator.calls == []
        assert capture.concat() == """\
INFO | [ConfigMigration] No config to migrate
"""

    @pytest.mark.trio
    async def test_a_failed_pass_does_not_reach_the_startup(self, monkeypatch):
        """An error of the pass itself is logged, the caller goes on"""
        class BrokenScan(FakeScan):
            async def reinit(self, force=False):
                raise OSError('scan is broken')

        def broken(configs):
            raise OSError('the thread pool is gone')

        FakeScan.data = {'cfg_a': info('cfg_a', 'mod_a')}
        monkeypatch.setattr(gate_module, 'ConfigScanSource', BrokenScan)
        monkeypatch.setattr(gate_module, 'migrate_configs', broken)
        with logger.mock_capture_writer() as capture:
            await gate_module.migrate_scanned_configs()
        lines = capture.concat().splitlines()
        assert lines[0] == ('WARNING | [ConfigMigration] Config scan refresh failed, using the last scan: '
                            'OSError: scan is broken')
        assert lines[1] == 'WARNING | [ConfigMigration] The pass failed: OSError: the thread pool is gone'
        # the traceback of the unexpected error follows the message
        assert len(lines) > 2
