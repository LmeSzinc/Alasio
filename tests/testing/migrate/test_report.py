"""
Reading a report: the version record, rows, stored values and effective values.
"""
import msgspec
import pytest

from alasio.config.alasio.group_base import OptionalValue
from alasio.config.table.config import ConfigRow
from alasio.testing.migrate import MigrateFailure, MigrateReport

pytestmark = [
    pytest.mark.parallel,
]


class TestVersion:
    def test_a_run_records_both_versions(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.record.mod == 'example_mod'
        assert report.get_version() == 3
        # the declared target of the library is what the record has to reach
        assert report.get_alasio_version() == migrate.mod.alasio_config_version

    def test_a_report_without_a_record_answers_none(self, mod):
        report = MigrateReport(mod, None, (), None, None, {}, {})

        assert report.get_version() is None
        assert report.get_alasio_version() is None


class TestRows:
    def test_a_row_that_never_existed_is_none(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.row('Main', 'Fleet3') is None
        assert report.value('Main', 'Fleet3') is None

    def test_an_emptied_group_is_stored_as_the_empty_map(self, migrate):
        migrate.seed('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})

        report = migrate.run()

        # the executor never deletes a row: an emptied group is b'\x80'
        assert report.row('Main', 'EnemyPriority').value == b'\x80'
        assert report.value('Main', 'EnemyPriority') == {}

    def test_values_decodes_every_row(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.values() == {
            key: msgspec.msgpack.decode(row.value) for key, row in report.rows.items()
        }
        assert ('Main', 'Emotion') in report.values()

    def test_a_payload_this_tool_cannot_decode_names_the_raw_row(self, mod):
        report = MigrateReport(
            mod, None, (), None, None,
            {('Main', 'Emotion'): ConfigRow(task='Main', group='Emotion', value=b'not msgpack')},
            {})

        with pytest.raises(MigrateFailure) as e:
            report.value('Main', 'Emotion')

        assert str(e.value) == (
            'Main.Emotion is stored as bytes that are not readable: '
            'MessagePack data is malformed: trailing characters (byte 1); '
            "read report.row('Main', 'Emotion').value for the raw payload")


class TestEffective:
    @pytest.mark.parametrize('seed, expected', [
        # the user touched the setting
        ({'Mode': 'ignore'}, {'Mode': 'calculate_ignore'}),
        # the row exists and holds every default
        ({}, {'Mode': 'calculate'}),
    ])
    def test_effective_fills_the_model_defaults(self, migrate, seed, expected):
        migrate.seed('Main', 'Emotion', seed)

        report = migrate.run()

        assert report.effective('Main', 'Emotion') == expected

    def test_a_missing_row_is_every_default(self, migrate):
        report = migrate.run()

        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate'}
        assert report.effective('Main', 'StopCondition') == {
            'OilLimit': 1000,
            'RunCount': OptionalValue(enable=False, value=10),
            'MapAchievement': 'non_stop',
            'StageIncrease': False,
            'GetNewShip': False,
            'ReachLevel': 0,
        }

    def test_a_row_the_model_rejects_is_an_error_not_a_default(self, mod):
        model = mod.get_group_model(file='main/main_model.py', cls='Emotion')
        report = MigrateReport(
            mod, None, (), None, None,
            {('Main', 'Emotion'): ConfigRow(
                task='Main', group='Emotion', value=msgspec.msgpack.encode({'Mode': 'typo'}))},
            {('Main', 'Emotion'): model})

        with pytest.raises(MigrateFailure) as e:
            report.effective('Main', 'Emotion')

        assert str(e.value) == (
            'Main.Emotion holds a value "Emotion" rejects: '
            "Invalid enum value 'typo' - at `$.Mode`")

    def test_a_key_the_run_does_not_declare_is_an_error(self, mod):
        report = MigrateReport(mod, None, (), None, None, {}, {})

        with pytest.raises(MigrateFailure) as e:
            report.effective('NoTask', 'NoGroup')

        assert str(e.value) == (
            'NoTask.NoGroup is not declared by the versions this run ran, so no model of it '
            'reads the row')

    def test_a_key_of_a_group_a_release_removed_is_an_error(self, mod):
        # the executor answers no model for a key whose group left the index
        report = MigrateReport(mod, None, (), None, None, {}, {('Main', 'Emotion'): None})

        with pytest.raises(MigrateFailure) as e:
            report.effective('Main', 'Emotion')

        assert str(e.value) == (
            'Main.Emotion is declared by a version of this run, but the task index of '
            '"example_mod" no longer holds a group for it: a release removed the group, '
            'and its row is a leftover')
