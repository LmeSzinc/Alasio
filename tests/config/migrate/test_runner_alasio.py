"""
Tests of ConfigMigrator over the chain of alasio and the chain of a mod together.

A config carries two versions, and both chains run in one transaction: the chain
of alasio first, because the mod scripts are written against the rows alasio
produces, then the chain of the mod, whatever the chain of alasio could convert.
A version that fails is reported and never retried: the record of both chains is
stamped at their target. The chain of the mod on its own is tested in
``test_runner.py``.

The config of the tests is the memory database and the mod is the shipped
ExampleMod. A test that needs a chain of its own for the library declares it in
memory, see ``use_alasio_chain()``.
"""
import pytest

from alasio.config.table.config import AlasioConfigTable
from alasio.config.table.key import ConfigVersion
from alasio.db.table import AlasioTable
from alasio.logger import logger
from tests.config.migrate.helpers import (
    MOD_NAME, migrate, migrate_logged, migrate_source, read_version, row_value, step, use_alasio_chain, use_chain,
    write_mod, write_row, write_version
)

pytestmark = [
    pytest.mark.parallel,
]


class TestAlasioChain:
    """
    The chain of alasio runs first, in the same transaction as the chain of the
    mod.
    """

    def test_alasio_runs_before_the_mod_in_one_transaction(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "events.append('alasio')"),
        }, context={'events': events})
        source = migrate_source('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')},
                               ["events.append('mod')"])
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')})]),
        }, context={'events': events})

        locks = []
        original = AlasioTable.exclusive_transaction

        def spy(self):
            locks.append(self.TABLE_NAME)
            return original(self)

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)
        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""", alasio)

        assert events == ['alasio', 'mod']
        # one transaction of the config covers both chains
        assert locks == ['config']
        assert result.version.runs == (1,)
        assert result.alasio_version.runs == (1,)
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=1)

    def test_both_chains_write_their_own_rows(self, monkeypatch, mod):
        """alasio and the mod both have a version to run, each on its own row"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_mod', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        # every line of alasio comes before the lines of the mod: the scripts of
        # the mod are written against the rows alasio produces
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_alasio: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mod: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 0
        assert result.version.to_version == 1
        assert result.version.runs == (1,)
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 1
        assert result.alasio_version.runs == (1,)
        assert result.rows_written == 2
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=1)

    def test_an_alasio_row_is_written_with_the_mod_rows_once(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_shared', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['EnabledInFleet'] = True"),
        })

        writes = []
        original = AlasioTable.upsert_row

        def spy(self, rows, *args, **kwargs):
            if isinstance(self, AlasioConfigTable):
                writes.append(len(rows))
            return original(self, rows, *args, **kwargs)

        monkeypatch.setattr(AlasioTable, 'upsert_row', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_shared: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mod: add Main.Emotion.EnabledInFleet=True
WARNING | Config data inconsistent at ":memory:" Main.Emotion: Object contains unknown field `EnabledInFleet`
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""", alasio)

        # the row both chains declared is read once and written once
        assert writes == [1]

    def test_only_alasio_has_a_version_to_run(self, monkeypatch, mod):
        """The mod chain is at its target, the alasio chain still runs"""
        write_mod()
        write_version(3)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_alasio: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 3
        assert result.version.to_version == 3
        assert result.version.runs == ()
        # the chain of alasio still had work, and the result names it
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 1
        assert result.alasio_version.runs == (1,)
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=1)

    def test_a_mod_without_a_chain_runs_the_alasio_chain(self, monkeypatch, mod):
        """
        The mod ships no migration at all, alasio does: the config data still has
        to go through the chain of alasio, and nothing names a mod version.
        """
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_alasio: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 0
        assert result.version.to_version == 0
        assert result.version.runs == ()
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 1
        assert result.alasio_version.runs == (1,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        # the record names the mod, which has no chain, at version 0
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=0, alasio_version=1)

    def test_a_record_without_the_alasio_version_runs_the_whole_alasio_chain(self, monkeypatch, mod):
        """A record written before alasio had a chain names no version"""
        write_mod()
        write_version(3)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: step('migrate_two', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['EnabledInFleet'] = True"),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_one: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" alasio v2 migrate_two: add Main.Emotion.EnabledInFleet=True
WARNING | Config data inconsistent at ":memory:" Main.Emotion: Object contains unknown field `EnabledInFleet`
INFO | [ConfigMigration] ":memory:" alasio v0 -> v2
""", alasio)

        assert result.version.from_version == 3
        assert result.version.to_version == 3
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 2
        assert result.alasio_version.runs == (1, 2)
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=2)

    def test_an_alasio_version_ahead_of_the_chain_is_refused(self, monkeypatch, mod):
        write_mod()
        write_version(3, alasio_version=2)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        reason = 'it is at alasio version 2, ahead of the chain of alasio at version 1'
        assert capture.concat() == f"""\
WARNING | [ConfigMigration] ":memory:" is left as it is: {reason}
"""
        assert result.status == 'skipped'
        assert result.reason == reason
        # the config was left as it is: both chains name the version they are at
        assert result.version.from_version == 3
        assert result.version.to_version == 3
        assert result.version.runs == ()
        assert result.alasio_version.from_version == 2
        assert result.alasio_version.to_version == 2
        assert result.alasio_version.runs == ()
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=2)

    def test_a_failing_alasio_version_does_not_hold_the_mod_chain(self, monkeypatch, mod):
        """A version of alasio that failed is repaired by the readers, not retried"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: (migrate_source('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')},
                              ["raise ValueError('boom')"]),
                [('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')})]),
        }, context={'events': events})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')},
                    "events.append('mod')"),
        }, context={'events': events})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_bad() raised: ValueError: boom
WARNING | [ConfigMigration] ":memory:" alasio v1: failed
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert events == ['mod']
        assert result.status == 'migrated'
        assert result.version.runs == (1,)
        # a version of alasio that failed is not in the runs of its chain
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 1
        assert result.alasio_version.runs == ()
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=1)

    def test_a_middle_alasio_version_that_fails_does_not_skip_the_next_one(self, monkeypatch, mod):
        """v1 fails, v2 still runs, and the mod chain runs after it"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: (migrate_source('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')},
                              ["raise ValueError('boom')"]),
                [('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')})]),
            2: step('migrate_good', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'"),
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_bad() raised: ValueError: boom
WARNING | [ConfigMigration] ":memory:" alasio v1: failed
INFO | [ConfigMigration] ":memory:" alasio v2 migrate_good: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mod: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" alasio v0 -> v2
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.runs == (1,)
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 2
        assert result.alasio_version.runs == (2,)
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=2)
        # a row v2 converted is written even though v1 failed
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

        # the failed version is never retried: the record is at both targets
        with logger.mock_capture_writer() as capture:
            again = migrate(mod, alasio)

        assert again.status == 'up_to_date'
        assert capture.concat() == ''

    def test_a_later_alasio_version_that_fails_does_not_hold_the_stamp_back(self, monkeypatch, mod):
        write_mod()
        write_version(3)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: (migrate_source('migrate_two', {'Main_Emotion': ('Main', 'Emotion')},
                              ["raise ValueError('boom')"]),
                [('migrate_two', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_one: set Main.Emotion.Mode='calculate_ignore'
WARNING | _migrate/v2.py: migrate_two() raised: ValueError: boom
WARNING | [ConfigMigration] ":memory:" alasio v2: failed
INFO | [ConfigMigration] ":memory:" alasio v0 -> v2
""", alasio)

        assert result.status == 'migrated'
        assert result.version.from_version == 3
        assert result.version.to_version == 3
        assert result.alasio_version.from_version == 0
        assert result.alasio_version.to_version == 2
        assert result.alasio_version.runs == (1,)
        # the record is at the target of alasio, so v2 is not run again
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=2)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_an_alasio_chain_with_no_index_is_not_a_chain(self, monkeypatch, mod):
        """A release of alasio without a migration has no index at all"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        # the chain of alasio is declared empty, which is the state of a
        # release that ships no version file
        alasio = use_alasio_chain(monkeypatch, mod, {})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod, alasio)

        # the index of alasio is missing in the installation, which is no
        # report: the chain of the mod runs as it did before
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.status == 'migrated'


class TestRecord:
    """
    The record of a run names both versions.
    """

    def test_both_versions_are_recorded(self, monkeypatch, mod):
        """The record of the run names both chains, not only the mod one"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_version(0)
        # both chains are declared here, so the test does not depend on the
        # release of alasio the installation ships
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" alasio v1 migrate_alasio: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" alasio v0 -> v1
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""", alasio)

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=1)
