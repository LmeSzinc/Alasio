"""
Tests of ConfigMigrator, the executor of the config migration chain of a mod.

The chain of alasio, and the chain of a mod together with the chain of alasio,
are tested in ``test_runner_alasio.py``.

The mod under test is the shipped ExampleMod: its settings are the data the
tests migrate, so a test states the user data of an old config in the keys the
mod really has (``Main_Emotion``, ``OpsiGeneral_OpsiGeneral``, ...) and reads
back what the chain of the mod made of it. The models, the task index and the
version files of the mod are the ones it ships, nothing of the mod is restated
here.

A test that needs a chain of its own declares the index and the sources of the
version files in memory, see ``use_chain()``: the settings and the models are
still the ones of the mod, only its history differs.
"""
import sqlite3

import msgspec
import pytest

from alasio.config.migrate.runner import migrate_config
from alasio.config.table.config import AlasioConfigTable
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.db.table import AlasioTable
from alasio.logger import logger
from tests.config.migrate.helpers import (
    DECODE_ERROR, MEMORY, MOD_NAME, TYPE_ERROR, forbid_index, migrate, migrate_logged, migrate_ref, migrate_source,
    read_row, read_version, row_value, step, use_chain, use_files, use_index, use_no_alasio_chain, write_mod, write_row,
    write_version
)

pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture(autouse=True)
def no_alasio_chain(monkeypatch, mod):
    """The tests of this module state the chain of the mod on its own"""
    use_no_alasio_chain(monkeypatch, mod)


class TestShippedChain:
    """
    The chain the mod ships, run over the settings of an old config.
    """

    def test_an_old_config_is_brought_to_the_target_version(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 0})
        write_row('Main', 'StopCondition', {'RunCount': -1})
        write_row('Main', 'Submarine', {'DistanceToBoss': 1})
        write_row('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_opsi_general: set OpsiGeneral.OpsiGeneral.OilLimit=500
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_main_stop_condition: del Main.StopCondition.RunCount
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_main_submarine: set Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_main_enemy_priority: del Main.EnemyPriority.EnemyScaleBalanceWeight
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 0
        assert result.version.to_version == 3
        assert result.version.runs == (1, 2, 3)
        assert result.rows_written == 5
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {'OilLimit': 500}
        # RunCount is back at the default of the model, so the row holds no
        # setting at all and is stored as the empty map
        assert read_row('Main', 'StopCondition').value == b'\x80'
        assert row_value('Main', 'Submarine') == {'DistanceToBoss': '1_grid_to_boss'}
        assert read_row('Main', 'EnemyPriority').value == b'\x80'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_at_the_target_version_loads_no_file_and_logs_nothing(self, mod):
        write_version(3)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.version.from_version == 3
        assert result.version.to_version == 3
        assert result.version.runs == ()
        assert result.rows_written == 0

    def test_a_config_without_a_chain_is_up_to_date(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.version.to_version == 0
        assert read_version() is None

    def test_only_the_versions_after_the_record_run(self, mod):
        write_mod()
        write_version(1)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 0})
        write_row('Main', 'StopCondition', {'RunCount': -1})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_opsi_general: set OpsiGeneral.OpsiGeneral.OilLimit=500
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_main_stop_condition: del Main.StopCondition.RunCount
INFO | [ConfigMigration] ":memory:" example_mod v1 -> v3
"""
        assert result.version.from_version == 1
        assert result.version.to_version == 3
        assert result.version.runs == (2, 3)
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {'OilLimit': 500}
        assert row_value('Main', 'StopCondition') == {}
        # v1 did not run, so its setting is the one the user wrote
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_version_without_functions_still_advances(self, monkeypatch, mod):
        use_chain(monkeypatch, mod, {
            1: ('value = 1\n', []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == (1,)
        assert read_version().version == 1


class TestNoUpdate:
    """
    A config that needs no version only compares two numbers.

    The target version is generated into the declaration of the mod, so a config
    that is already there (or past it, or not ours) is answered from the key
    table alone: migrate.index.json is not read, no version file is loaded and no
    lock is taken. The chain is read only when there is something to run.
    """

    def test_an_up_to_date_config_reads_no_index_and_takes_no_lock(self, monkeypatch, mod):
        write_version(3)
        forbid_index(monkeypatch, mod)
        monkeypatch.setattr(
            AlasioTable, 'exclusive_transaction',
            lambda self: pytest.fail('a config at the target version needs no lock'))

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.version.from_version == 3
        assert result.version.to_version == 3

    def test_a_config_ahead_of_the_chain_reads_no_index(self, monkeypatch, mod):
        write_version(4)
        forbid_index(monkeypatch, mod)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        reason = 'it is at version 4, ahead of the chain of "example_mod" at version 3'
        assert capture.concat() == f"""\
WARNING | [ConfigMigration] ":memory:" is left as it is: {reason}
"""
        assert result.reason == reason
        assert result.status == 'skipped'

    def test_a_config_of_another_mod_reads_no_index(self, monkeypatch, mod):
        write_mod('other_mod')
        forbid_index(monkeypatch, mod)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'

    def test_the_target_comes_from_the_declaration_not_from_the_index(self, monkeypatch, mod):
        """The version in the declaration decides, even with no index on disk"""
        write_version(3)
        forbid_index(monkeypatch, mod)

        assert migrate(mod).version.to_version == 3

    def test_a_config_that_needs_a_run_reads_the_index(self, monkeypatch, mod):
        """The counterpart: a run does read the chain it is about to execute"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        reads = []
        original = type(mod).migrate_index_data

        def spy(self):
            reads.append(self.name)
            return original(self)

        monkeypatch.setattr(type(mod), 'migrate_index_data', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
""")

        assert reads == [MOD_NAME]


class TestChainIndex:
    """
    The chain is migrate.index.json, and only what it lists runs.
    """

    def test_a_version_missing_from_the_index_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'StopCondition', {'RunCount': {'enable': True, 'value': 5}})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            3: step('migrate_oil', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['OilLimit'] = 2000"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration v2 of "example_mod" is not in the index, skipped
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_oil: add Main.StopCondition.OilLimit=2000
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.version.runs == (1, 3)
        assert result.version.to_version == 3
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000, 'RunCount': {'enable': True, 'value': 5}}

    def test_a_version_file_that_cannot_load_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (None, []),
            2: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration v1 ("_migrate/v1.py") cannot load: ImportError: file "v1.py" cannot be loaded
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
"""
        assert result.version.runs == (2,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version().version == 2

    def test_a_target_is_stamped_even_when_no_version_can_run(self, monkeypatch, mod):
        """
        The record follows the code of the release, not the scripts that ran.

        A version file that cannot load leaves the rows as they are, and the config
        is stamped at the target anyway: the next pass must not try the file again,
        and a reader repairs what the script did not convert.
        """
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (None, []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration v1 ("_migrate/v1.py") cannot load: ImportError: file "v1.py" cannot be loaded
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.runs == ()
        assert result.version.to_version == 1
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_missing_file_does_not_stop_the_stamp_at_the_target(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: (None, []),
            3: (None, []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration v2 ("_migrate/v2.py") cannot load: ImportError: file "v2.py" cannot be loaded
WARNING | Config migration v3 ("_migrate/v3.py") cannot load: ImportError: file "v3.py" cannot be loaded
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.version.runs == (1,)
        assert result.version.to_version == 3
        assert read_version().version == 3
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    @pytest.mark.parametrize('key', ['0', '-1', 'one', 'v1'])
    def test_an_invalid_version_does_not_start_a_chain(self, monkeypatch, mod, key):
        """A key that is not a version is no version: nothing runs, nothing logs"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            key: migrate_ref('_migrate/v1.py', [('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.version.to_version == 0
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_valid_version_survives_an_invalid_one(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            'one': migrate_ref('_migrate/v1.py', []),
            '1': migrate_ref('_migrate/v1.py', [('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        use_files(monkeypatch, mod, {'v1.py': migrate_source(
            'migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
            ["Main_Emotion['Mode'] = 'calculate_ignore'"])})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration index of "example_mod": invalid version "one", skipped
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == (1,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_duplicate_version_keeps_the_first_entry(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            '1': migrate_ref('_migrate/v1.py', [('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
            '01': migrate_ref('_migrate/dup.py', [('migrate_dup', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        use_files(monkeypatch, mod, {
            'v1.py': migrate_source('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                                   ["Main_Emotion['Mode'] = 'calculate_ignore'"]),
            'dup.py': migrate_source('migrate_dup', {'Main_Emotion': ('Main', 'Emotion')},
                                    ["Main_Emotion['Mode'] = 'calculate'"]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config migration index of "example_mod": duplicate version 1, skipped
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == (1,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_config_ahead_of_the_chain_is_left_alone(self, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_version(4)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        reason = 'it is at version 4, ahead of the chain of "example_mod" at version 3'
        assert capture.concat() == f"""\
WARNING | [ConfigMigration] ":memory:" is left as it is: {reason}
"""
        assert result.status == 'skipped'
        assert result.reason == reason
        assert result.version.from_version == 4
        assert result.version.to_version == 4
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=4, alasio_version=0)
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}


class TestInPlace:
    """
    A function mutates the row it receives, and the rows survive each other.
    """

    def test_a_version_sets_one_arg_and_keeps_the_others(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Fleet': 2, 'Mode': 'hunt_only'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_distance', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_distance: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert row_value('Main', 'Submarine') == {
            'Fleet': 2,
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }
        assert result.rows_written == 1

    def test_a_tuple_arg_takes_a_new_value(self, monkeypatch, mod):
        write_mod()
        write_row('OpsiGeneral', 'OpsiGeneral', {'AkashiShopFilter': ('ActionPoint100',)})
        use_chain(monkeypatch, mod, {
            1: step('migrate_filter', {'OpsiGeneral_OpsiGeneral': ('OpsiGeneral', 'OpsiGeneral')},
                    "OpsiGeneral_OpsiGeneral['AkashiShopFilter'] = ('ActionPoint100', 'RepairPack')"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_filter: set OpsiGeneral.OpsiGeneral.AkashiShopFilter=('ActionPoint100', 'RepairPack')
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert row_value('OpsiGeneral', 'OpsiGeneral') == {
            'AkashiShopFilter': ['ActionPoint100', 'RepairPack'],
        }

    def test_pop_removes_one_arg(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'OilLimit': 2000, 'RunCount': {'enable': True, 'value': 5}})
        use_chain(monkeypatch, mod, {
            1: step('migrate_pop', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition.pop('RunCount', None)"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_pop: del Main.StopCondition.RunCount
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000}

    def test_a_value_set_to_the_default_is_omitted(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_default', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate'"),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_default: set Main.Emotion.Mode='calculate'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        # the model writes a field at its default by leaving it out, so a
        # setting the migration reset to the default is stored as the empty map
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert result.rows_written == 1

    def test_only_the_non_default_fields_of_a_row_are_written(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {
            'Fleet': 2,
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_back', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'do_not_use'",
                    "Main_Submarine['DistanceToBoss'] = '2_grid_to_boss'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_back: set Main.Submarine.DistanceToBoss='2_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_back: set Main.Submarine.Mode='do_not_use'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        # Fleet = 2 is the only field that differs from the default, and it is
        # the only field the stored row holds
        assert read_row('Main', 'Submarine').value == msgspec.msgpack.encode({'Fleet': 2})

    def test_clear_writes_the_empty_map(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_clear', {'Main_EnemyPriority': ('Main', 'EnemyPriority')},
                    'Main_EnemyPriority.clear()'),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_clear: del Main.EnemyPriority.EnemyScaleBalanceWeight
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # the row is not deleted: the empty map is what every reader treats as
        # every arg at its default
        assert read_row('Main', 'EnemyPriority').value == b'\x80'
        assert result.rows_written == 1

    def test_a_row_without_content_is_not_created(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_HpControl': ('Main', 'HpControl')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # a row that never existed and stays empty is the row a reader already
        # falls back to
        assert read_row('Main', 'HpControl') is None
        assert result.rows_written == 0

    def test_an_untouched_empty_map_is_not_written(self, monkeypatch, mod):
        write_mod()
        raw = write_row('Main', 'Emotion', b'\x80')
        before = read_row('Main', 'Emotion')
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        after = read_row('Main', 'Emotion')
        assert after.value == raw
        assert after.id == before.id
        assert result.rows_written == 0
        assert result.rows_unchanged == 1

    def test_an_emptied_empty_map_is_not_deleted(self, monkeypatch, mod):
        write_mod()
        raw = write_row('Main', 'Emotion', b'\x80')
        before = read_row('Main', 'Emotion')
        use_chain(monkeypatch, mod, {
            1: step('migrate_clear', {'Main_Emotion': ('Main', 'Emotion')}, 'Main_Emotion.clear()'),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        # the empty map and a deleted row read the same, so a migration that
        # empties an empty map leaves the row where it is
        after = read_row('Main', 'Emotion')
        assert after.value == raw
        assert after.id == before.id
        assert result.rows_written == 0
        assert result.rows_unchanged == 1

    def test_a_row_without_content_is_created_by_a_migration(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_create', {'Main_HpControl': ('Main', 'HpControl')},
                    "Main_HpControl['UseHpBalance'] = True"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_create: add Main.HpControl.UseHpBalance=True
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert row_value('Main', 'HpControl') == {'UseHpBalance': True}

    def test_two_versions_hand_the_same_dict_on(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'"),
            2: step('migrate_distance', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss' "
                    "if Main_Submarine.get('Mode') == 'hunt_only' else '2_grid_to_boss'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_distance: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
""")

        assert row_value('Main', 'Submarine') == {
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }

    def test_an_intermediate_version_may_leave_a_temporary_arg(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_temp', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Temp'] = 'x'"),
            2: step('migrate_final', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion.pop('Temp', None)",
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_temp: add Main.Emotion.Temp='x'
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_final: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_final: del Main.Emotion.Temp
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
""")

        # the model of the row drops an arg it does not declare, so an arg only
        # an intermediate version needed does not reach the config
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}


class TestOneVersionManyFunctions:
    """
    A version file holds several migration functions, and the version runs them all.
    """

    def test_every_function_of_a_version_runs_in_index_order(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        events = []
        source = (
            "def migrate_emotion(Main_Emotion: dict) -> None:\n"
            "    events.append('emotion')\n"
            "    Main_Emotion['Mode'] = 'calculate_ignore'\n"
            "\n"
            "def migrate_submarine(Main_Submarine: dict) -> None:\n"
            "    events.append('submarine')\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('migrate_emotion', {'Main_Emotion': ('Main', 'Emotion')}),
                ('migrate_submarine', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        }, context={'events': events})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_emotion: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_submarine: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # the entry order of the index is the order of the functions
        assert events == ['emotion', 'submarine']
        assert result.version.runs == (1,)
        assert result.rows_written == 2
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}

    def test_a_function_sees_the_change_of_the_function_before_it(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        source = (
            "def migrate_mode(Main_Submarine: dict) -> None:\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
            "\n"
            "def migrate_distance(Main_Submarine: dict) -> None:\n"
            "    Main_Submarine['DistanceToBoss'] = (\n"
            "        '1_grid_to_boss' if Main_Submarine.get('Mode') == 'hunt_only' else '2_grid_to_boss')\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('migrate_mode', {'Main_Submarine': ('Main', 'Submarine')}),
                ('migrate_distance', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_distance: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        # both functions of the version received the same dict, so the second
        # one reads what the first one wrote
        assert row_value('Main', 'Submarine') == {
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }

    def test_a_failing_function_does_not_stop_the_next_one(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        events = []
        source = (
            "def migrate_bad(Main_Emotion: dict) -> None:\n"
            "    events.append('bad')\n"
            "    raise ValueError('boom')\n"
            "\n"
            "def migrate_good(Main_Submarine: dict) -> None:\n"
            "    events.append('good')\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')}),
                ('migrate_good', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        }, context={'events': events})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_bad() raised: ValueError: boom
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_good: add Main.Submarine.Mode='hunt_only'
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # the failed function only fails its version: the next function of the
        # same file still runs, and what it changed is written with the rows of
        # the chain, because the version is stamped past the failure
        assert events == ['bad', 'good']
        assert result.status == 'migrated'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}


class TestChangeLog:
    """
    A function reports every arg it changed, one line per arg.
    """

    def test_a_nested_change_is_reported_by_its_full_path(self, monkeypatch, mod):
        write_mod()
        write_row('Legacy', 'Retirement', {'Nested': {'Enable': False, 'Keep': 'custom'}})
        use_chain(monkeypatch, mod, {
            1: step('migrate_nested', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement['Nested']['Enable'] = True"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_nested: set Legacy.Retirement.Nested.Enable=True
WARNING | Legacy.Retirement has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.rows_written == 1
        # the sibling of the nested value is untouched
        assert row_value('Legacy', 'Retirement') == {'Nested': {'Enable': True, 'Keep': 'custom'}}

    def test_the_changes_of_one_function_are_sorted_by_path(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_both', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'",
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        # the patch walk visits the keys of a level in the order of a set, the
        # log sorts them so the same change writes the same lines
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_both: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_both: set Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.rows_written == 1

    def test_a_key_that_is_not_a_string_is_reported_as_text(self, monkeypatch, mod):
        write_mod()
        write_row('Legacy', 'Retirement', {1: 'old'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_key', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement[1] = 'new'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_key: set Legacy.Retirement.1='new'
WARNING | Legacy.Retirement has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.rows_written == 1


class TestLenient:
    """
    A function that breaks the contract is reported, and the chain still runs.
    """

    def test_a_returned_value_is_ignored(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "def migrate_bad(Main_Emotion: dict) -> dict:\n"
                "    Main_Emotion['Mode'] = 'calculate_ignore'\n"
                "    return Main_Emotion\n",
                [('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_bad() returned dict, the value is ignored
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_bad: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version().version == 1

    def test_a_group_without_a_model_is_stored_as_the_migrate_wrote_it(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_ghost', {'Main_Ghost': ('Main', 'Ghost')},
                    "Main_Ghost['Mode'] = 'ghost'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_ghost: add Main.Ghost.Mode='ghost'
WARNING | Main.Ghost has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Ghost') == {'Mode': 'ghost'}

    def test_an_arg_the_model_does_not_declare_is_dropped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_typo', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mod'] = 'calculate'",
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            migrate(mod)

        # the model of the row is what gets stored, an arg it does not declare
        # has no field to be written to
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        # The strict model is what catches the typo: the chain tail validates the
        # row it is about to store, and the unknown arg is named there. Without it
        # the arg would be dropped with no record of it
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_typo: add Main.Emotion.Mod='calculate'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_typo: set Main.Emotion.Mode='calculate_ignore'
WARNING | Config data inconsistent at ":memory:" Main.Emotion: Object contains unknown field `Mod`
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""

    def test_a_function_whose_arguments_do_not_match_the_index_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "def migrate_one(Main_Emotion: dict) -> None:\n"
                "    Main_Emotion['Mode'] = 'calculate'\n",
                [('migrate_one', {'Main_Fleet': ('Main', 'Fleet1')})],
            ),
            2: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | _migrate/v1.py: migrate_one() was not run, TypeError: {TYPE_ERROR}
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
"""
        assert result.version.runs == (2,)
        assert result.version.to_version == 2
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_failing_version_does_not_hold_the_stamp_back(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'OilLimit': 1000})
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['OilLimit'] = 2000"),
            2: (
                "def migrate_two(Main_StopCondition: dict) -> None:\n"
                "    Main_StopCondition['ReachLevel'] = 5\n"
                "    raise ValueError('boom')\n",
                [('migrate_two', {'Main_StopCondition': ('Main', 'StopCondition')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_one: set Main.StopCondition.OilLimit=2000
WARNING | _migrate/v2.py: migrate_two() raised: ValueError: boom
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_two: add Main.StopCondition.ReachLevel=5
WARNING | [ConfigMigration] ":memory:" example_mod v2: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
"""
        assert result.version.runs == (1,)
        assert result.version.to_version == 2
        assert read_version().version == 2
        # a version that fails hands its partial change on: the rows are written
        # once, at the end of the chain, and the failed version is not retried
        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000, 'ReachLevel': 5}

    def test_a_version_whose_function_is_missing_still_stamps_the_target(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: ('def helper_other() -> None:\n    pass\n', [('migrate_missing', {})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: no function "migrate_missing", the entry is skipped
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.version.runs == ()
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_an_async_function_is_not_run(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "async def migrate_async(Main_Emotion: dict) -> None:\n"
                "    Main_Emotion['Mode'] = 'calculate_ignore'\n",
                [('migrate_async', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_async() returned coroutine, the value is ignored
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}


class TestFailedVersion:
    """
    A version that fails is reported, the chain goes on, and the target is
    stamped: a version never runs twice, and a row it left is repaired by the
    model of the release, the way the read path repairs an old row.
    """

    def test_a_failed_version_is_not_run_again(self, monkeypatch, mod):
        """The versions are a sequence: reaching v2 means v1 never runs again"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        use_chain(monkeypatch, mod, {
            1: (
                migrate_source('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')},
                               ["events.append('v1')", "raise ValueError('boom')"]),
                [('migrate_bad', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
            2: step('migrate_two', {'Main_Emotion': ('Main', 'Emotion')},
                    "events.append('v2')", "Main_Emotion['Mode'] = 'calculate_ignore'"),
        }, context={'events': events})

        with logger.mock_capture_writer():
            first = migrate(mod)
        with logger.mock_capture_writer() as capture:
            second = migrate(mod)

        assert events == ['v1', 'v2']
        assert first.status == 'migrated'
        assert first.version.to_version == 2
        assert second.status == 'up_to_date'
        assert capture.concat() == ''
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=2, alasio_version=0)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_row_of_a_failed_version_is_repaired_at_the_chain_tail(self, monkeypatch, mod):
        """
        The row a failed version declares is validated by the model, like any row.

        The version is not retried, so the row is read by the worker with the model
        of the target: an arg the model does not declare is dropped, which is the
        repair the read path applies too. Keeping the old form would keep a row no
        reader can use.
        """
        write_mod()
        write_row('Main', 'Emotion', {'RetireMode': 'enhance'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        use_chain(monkeypatch, mod, {
            1: (
                migrate_source('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                               ["raise ValueError('boom')"]),
                [('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
            2: step('migrate_two', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_mode() raised: ValueError: boom
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_two: add Main.Submarine.Mode='hunt_only'
WARNING | Config data inconsistent at ":memory:" Main.Emotion: Object contains unknown field `RetireMode`
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
"""
        assert result.version.to_version == 2
        # the arg the model does not declare is gone, as a read of the row drops it
        assert row_value('Main', 'Emotion') == {}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=2, alasio_version=0)


class RequiredGroup(msgspec.Struct):
    """
    A model a row cannot be built for: the required field has no default.
    """
    Must: int


class TestData:
    """
    Broken and retired rows are handled at the end of the chain.
    """

    def test_a_broken_declared_row_is_read_as_empty(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | Main.Emotion is stored as an unreadable value, read as an empty row: {DECODE_ERROR}
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        # the value no reader could use is read as an empty row, and the row of
        # this run replaces it
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert read_version().version == 1

    def test_a_broken_declared_row_accepts_the_value_of_the_migration(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | Main.Emotion is stored as an unreadable value, read as an empty row: {DECODE_ERROR}
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: add Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    @pytest.mark.parametrize('value, type_name', [
        (1, 'int'),
        ('Mode', 'str'),
        ([1, 2], 'list'),
        (None, 'NoneType'),
    ])
    def test_a_declared_row_that_is_not_a_map_is_read_as_empty(self, monkeypatch, mod, value, type_name):
        write_mod()
        write_row('Main', 'Emotion', value)
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | Main.Emotion holds {type_name}, not a map, read as an empty row
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        # a value that is not a map cannot be a stage of any version, so it is
        # read as an empty row and the row of this run replaces it
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert read_version().version == 1

    def test_a_non_map_row_accepts_the_value_of_the_migration(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', [1, 2])
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Main.Emotion holds list, not a map, read as an empty row
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: add Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    @pytest.mark.parametrize('stored', [
        # the model needs a field the row does not hold
        {'Mode': 'ignore'},
        # the row holds a value the model refuses, and a required field has no
        # default to fall back to
        {'Must': 'many'},
    ])
    def test_a_row_the_model_cannot_default_build_is_left_as_it_is(self, monkeypatch, mod, stored):
        """A required field has no default, so there is no value to replace the row with"""
        write_mod()
        write_row('Main', 'Emotion', stored)
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })
        # the row is declared by the task index, so it is validated: the model
        # of its group is the one with a required field
        monkeypatch.setattr(mod, 'get_group_model', lambda file, cls: RequiredGroup)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Main.Emotion cannot be validated: the model has no default for a required field
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        # the row cannot be encoded, so it is left as it is rather than dropped
        assert result.rows_written == 0
        assert row_value('Main', 'Emotion') == stored
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_an_unrelated_broken_row_is_not_read(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('General', 'Retirement', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert read_row('General', 'Retirement').value == b'not msgpack'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_content_in_a_group_without_a_model_is_written_as_is(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Legacy', 'Retirement', {'RetireMode': 'old_retire'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_legacy', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement['RetireMode'] = 'enhance'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_legacy: set Legacy.Retirement.RetireMode='enhance'
WARNING | Legacy.Retirement has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert row_value('Legacy', 'Retirement') == {'RetireMode': 'enhance'}

    def test_clearing_a_group_without_a_model_writes_the_empty_map(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Legacy', 'Retirement', {'RetireMode': 'old_retire'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_legacy', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    'Legacy_Retirement.clear()'),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_legacy: del Legacy.Retirement.RetireMode
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # an undeclared row is still a row: clearing it stores the empty map
        assert read_row('Legacy', 'Retirement').value == b'\x80'
        assert result.rows_written == 1

    def test_an_explicit_default_is_normalized_to_the_empty_map(self, monkeypatch, mod):
        write_mod()
        # a writer that does not omit defaults stores every field, this row
        # holds the default of Mode and nothing else
        write_row('Main', 'Emotion', {'Mode': 'calculate'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        # the row is encoded by the model, which leaves a field at its default
        # out, so the same setting is stored in its smaller form
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert result.rows_written == 1

    def test_an_invalid_stored_value_is_normalized(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'OilLimit': 'many'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_nothing', {'Main_StopCondition': ('Main', 'StopCondition')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config data inconsistent at ":memory:" Main.StopCondition: Expected `int`, got `str` - at `$.OilLimit`
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert result.rows_written == 1
        # the row is validated and encoded by the model of the config, so a
        # value the model refuses becomes the model default
        assert row_value('Main', 'StopCondition') == {}
        assert read_version().version == 1

    def test_a_written_invalid_value_falls_back_to_the_default(self, monkeypatch, mod):
        write_mod()
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 1000})
        use_chain(monkeypatch, mod, {
            1: step('migrate_oil', {'OpsiGeneral_OpsiGeneral': ('OpsiGeneral', 'OpsiGeneral')},
                    "OpsiGeneral_OpsiGeneral['OilLimit'] = 0"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_oil: set OpsiGeneral.OpsiGeneral.OilLimit=0
WARNING | Config data inconsistent at ":memory:" OpsiGeneral.OpsiGeneral: Expected `int` >= 500 - at `$.OilLimit`
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.status == 'migrated'
        assert read_version().version == 1
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {}


class TestTransaction:
    """
    The chain runs under one exclusive transaction and writes once, at its end.
    """

    def test_the_chain_runs_under_an_exclusive_transaction(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        calls = []
        original = AlasioTable.exclusive_transaction

        def spy(self):
            calls.append(self.TABLE_NAME)
            return original(self)

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)
        monkeypatch.setattr(
            AlasioTable, 'immediate_transaction',
            lambda self: pytest.fail('a migration must take the exclusive lock'))

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert calls == ['config']

    def test_scripts_load_before_the_exclusive_lock(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        original = AlasioTable.exclusive_transaction

        def spy(self):
            events.append('lock')
            return original(self)

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert events == ['v1.py', 'lock']

    def test_a_version_advanced_before_the_lock_is_not_run_again(self, monkeypatch, mod):
        """
        Another session advanced the record after the preflight.

        The chain prepared for the preflight still holds v1, which that session
        already ran, so it is rebuilt from the version the lock reads: v1 runs
        once, by the other session, and its rows are not touched here.
        """
        write_mod()
        write_version(1)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        events = []
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "events.append('v1')", "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: step('migrate_two', {'Main_Submarine': ('Main', 'Submarine')},
                    "events.append('v2')", "Main_Submarine['Mode'] = 'hunt_only'"),
        }, context={'events': events})

        original = AlasioKeyTable.config_version_get
        reads = []

        def spy(self, _cursor_=None):
            reads.append(1)
            if len(reads) == 1:
                # the preflight reads the record before the other session commits v1
                return ConfigVersion(mod=MOD_NAME, version=0, alasio_version=0)
            return original(self, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioKeyTable, 'config_version_get', spy)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_two: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v1 -> v2
"""
        assert events == ['v2']
        assert result.status == 'migrated'
        assert result.version.from_version == 1
        assert result.version.runs == (2,)
        # v1 belongs to the other session, its row is left as that session wrote it
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=2, alasio_version=0)

    def test_a_version_restored_before_the_lock_brings_the_versions_after_it(self, monkeypatch, mod):
        """
        The record moved back after the preflight.

        The chain prepared for the preflight starts after version 2 and holds v3
        only, so it lacks v2. Rebuilding it from the version the lock reads is the
        only way v2 still runs before the record is stamped at 3.
        """
        write_mod()
        write_version(1)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')}, "events.append('v1')"),
            2: step('migrate_two', {'Main_Emotion': ('Main', 'Emotion')}, "events.append('v2')"),
            3: step('migrate_three', {'Main_Emotion': ('Main', 'Emotion')}, "events.append('v3')"),
        }, context={'events': events})

        original = AlasioKeyTable.config_version_get
        reads = []

        def spy(self, _cursor_=None):
            reads.append(1)
            if len(reads) == 1:
                # the preflight reads a record a restore has just moved back to 1
                return ConfigVersion(mod=MOD_NAME, version=2, alasio_version=0)
            return original(self, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioKeyTable, 'config_version_get', spy)

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 -> v3
""")

        assert events == ['v2', 'v3']
        assert result.version.from_version == 1
        assert result.version.runs == (2, 3)
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_every_declared_row_is_read_in_one_query(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        use_chain(monkeypatch, mod, {
            1: step('migrate_both',
                    {'Main_Emotion': ('Main', 'Emotion'), 'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'",
                    "Main_Submarine['Mode'] = 'hunt_only'"),
        })

        calls = []
        original = AlasioConfigTable.read_rows

        def spy(self, events, _cursor_=None):
            calls.append(len(events))
            return original(self, events, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioConfigTable, 'read_rows', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_both: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_both: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert calls == [2]

    def test_a_long_chain_reads_its_rows_in_chunks(self, monkeypatch, mod):
        write_mod()
        # 550 keys bind 1100 SQL variables, more than the 999 an old SQLite
        # runtime accepts per statement, so the read must not build one query
        args = {f'Main_Group{i}': ('Main', f'Group{i}') for i in range(550)}
        source = migrate_source('migrate_many', args, [
            "Main_Group0['Mode'] = 'ignore'",
            "Main_Group549['Mode'] = 'ignore'",
        ])
        use_chain(monkeypatch, mod, {1: (source, [('migrate_many', args)])})

        sizes = []
        original = AlasioConfigTable.select_by_sql

        def spy(self, sql, params=None, _cursor_=None):
            sizes.append(sql.count('?') // 2)
            return original(self, sql, params, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioConfigTable, 'select_by_sql', spy)
        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_many: add Main.Group0.Mode='ignore'
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_many: add Main.Group549.Mode='ignore'
WARNING | Main.Group0 has no model, the row is stored the way the migration wrote it
WARNING | Main.Group549 has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert sizes == [100, 100, 100, 100, 100, 50]
        assert result.version.runs == (1,)
        assert result.rows_written == 2
        assert row_value('Main', 'Group0') == {'Mode': 'ignore'}
        assert row_value('Main', 'Group549') == {'Mode': 'ignore'}

    def test_the_preflight_reads_the_state_on_one_cursor(self, monkeypatch, mod):
        write_mod()
        write_version(2)
        write_row('Main', 'Submarine', {'DistanceToBoss': 1})

        calls = []
        original = AlasioTable.cursor

        def spy(self, lazy=False):
            calls.append(self.TABLE_NAME)
            return original(self, lazy=lazy)

        monkeypatch.setattr(AlasioTable, 'cursor', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_main_submarine: set Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v2 -> v3
""")

        # the version record and the mod key of the preflight share one cursor;
        # everything after the lock reuses the cursor of the transaction
        assert calls == ['alasio']

    def test_no_write_before_the_chain_ends(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        source = migrate_source('migrate_step', {'Main_Emotion': ('Main', 'Emotion')},
                               ["events.append('step')", "Main_Emotion['Mode'] = 'calculate_ignore'"])
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_step', {'Main_Emotion': ('Main', 'Emotion')})]),
            2: (source, [('migrate_step', {'Main_Emotion': ('Main', 'Emotion')})]),
        }, context={'events': events})
        original = AlasioTable.upsert_row

        def spy(self, rows, *args, **kwargs):
            events.append('write')
            return original(self, rows, *args, **kwargs)

        monkeypatch.setattr(AlasioTable, 'upsert_row', spy)
        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_step: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v2
""")

        assert events == ['step', 'step', 'write', 'write']


class TestRollback:
    """
    A database error under the lock leaves the config as it was.

    The executor reports the error and answers a skipped pass, and the
    transaction that held the rows and the record is rolled back: a config is
    never left half migrated, and its record stays at the version the next pass
    runs from instead of being stamped past a chain that never ran.
    """

    def prepare(self, monkeypatch, mod):
        """A config one version behind a chain that changes a row it holds"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

    def test_a_record_that_cannot_be_written_rolls_the_rows_back(self, monkeypatch, mod):
        """
        The rows are written under the lock before the record is stamped, and
        both go away together when the stamp fails.
        """
        self.prepare(monkeypatch, mod)

        def fail(*args, **kwargs):
            raise sqlite3.OperationalError('database is locked')

        monkeypatch.setattr(AlasioKeyTable, 'config_version_set', fail)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
WARNING | [ConfigMigration] ":memory:": OperationalError: database is locked
"""
        assert result.status == 'skipped'
        assert result.reason == 'OperationalError: database is locked'
        assert result.version.from_version == 0
        assert result.version.to_version == 0
        assert result.version.runs == ()
        # The pass claims no write: the rows it wrote went away with the record
        assert result.rows_written == 0
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
        assert read_version() is None

    def test_a_lock_held_at_begin_runs_no_version(self, monkeypatch, mod):
        """
        Another session holds the lock when BEGIN EXCLUSIVE runs: the chain never
        starts, and nothing is read or written under a lock it does not have.
        """
        self.prepare(monkeypatch, mod)

        class Locked:
            def __enter__(self):
                raise sqlite3.OperationalError('database is locked')

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(AlasioConfigTable, 'exclusive_transaction', lambda self: Locked())

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:": OperationalError: database is locked
"""
        assert result.status == 'skipped'
        assert result.reason == 'OperationalError: database is locked'
        assert result.version.from_version == 0
        assert result.version.to_version == 0
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
        assert read_version() is None

    def test_a_commit_that_cannot_take_the_lock_rolls_the_chain_back(self, monkeypatch, mod):
        """
        COMMIT needs the lock for a moment too: when it fails, the rows and the
        record of the whole pass are undone together, not half written.
        """
        write_mod()
        write_version(1)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate'"),
            2: step('migrate_two', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        original = AlasioTable.exclusive_transaction

        def spy(self):
            transaction = original(self)

            def commit():
                raise sqlite3.OperationalError('database is locked')

            transaction.cursor.commit = commit
            return transaction

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_two: set Main.Emotion.Mode='calculate_ignore'
WARNING | [ConfigMigration] ":memory:": OperationalError: database is locked
"""
        assert result.status == 'skipped'
        assert result.reason == 'OperationalError: database is locked'
        assert result.version.from_version == 1
        assert result.version.to_version == 1
        assert result.version.runs == ()
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)


class TestOwnership:
    """
    A config that records another mod is left alone.
    """

    def test_a_config_without_a_record_runs_from_zero(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 0
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_of_another_mod_is_left_alone(self, mod):
        write_mod('other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert result.reason == 'it belongs to mod "other_mod"'
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_version_record_of_another_mod_is_left_alone(self, mod):
        write_version(1, mod='other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: its version record belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert result.reason == 'its version record belongs to mod "other_mod"'
        assert read_version().version == 1

    def test_the_version_record_may_name_the_owner_alone(self, monkeypatch, mod):
        write_version(0)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_the_mod_key_may_name_the_owner_alone(self, monkeypatch, mod):
        write_mod()
        write_version(0, mod='')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
""")

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)


class TestOldConfig:
    """
    A config created before the versions were recorded joins the chain as one of
    the mod it names, at version 0 of both chains.
    """

    def test_a_config_with_a_mod_key_and_no_record_runs_from_zero(self, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert result.status == 'migrated'
        assert result.version.from_version == 0
        # the record of the run names the mod the config already named
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_with_nothing_recorded_is_taken_as_this_mod(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        result = migrate_logged(mod, """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
""")

        assert result.status == 'migrated'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_an_old_config_without_a_chain_is_still_up_to_date(self, monkeypatch, mod):
        """No chain and no record: the config is left alone, nothing is written"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert read_version() is None

    def test_an_old_config_of_another_mod_is_left_alone(self, mod):
        """The Mod key of an old config still decides whose config it is"""
        write_mod('other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert read_version() is None


class TestMigrateConfig:
    """
    The entry a caller that must not fail on a config uses: the backend startup
    and the worker load both bring a config and never decide anything from it.
    """

    def test_a_converged_config_answers_its_result(self, mod):
        write_version(3)

        with logger.mock_capture_writer() as capture:
            result = migrate_config(mod, MEMORY)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.config == MEMORY
        assert result.mod == MOD_NAME

    def test_an_old_config_is_migrated(self, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate_config(mod, MEMORY)
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""

        assert result.status == 'migrated'
        assert result.version.runs == (1, 2, 3)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_raising_pass_is_reported_instead_of_raised(self, monkeypatch, mod):
        """A bug of a version file or of the build must not reach the caller"""

        class BrokenMigrator:
            def __init__(self, *args, **kwargs):
                raise OSError('the database is gone')

        monkeypatch.setattr('alasio.config.migrate.runner.ConfigMigrator', BrokenMigrator)

        with logger.mock_capture_writer() as capture:
            result = migrate_config(mod, MEMORY)

        assert result is None
        lines = capture.concat().splitlines()
        assert lines[0] == 'WARNING | [ConfigMigration] ":memory:": OSError: the database is gone'
        # the traceback of the unexpected error follows the message
        assert len(lines) > 1
