"""
Tests of the chain as a whole, the one file that names no version file.

Each version file has a test file of its own, see ``test_v1.py`` to
``test_v3.py``. What remains here does not belong to one step: whether a user
who skipped releases ends with the same settings as one who upgraded release by
release, whether an arg from a release older than the chain is reported, and
what a user who never touched the settings gets.
"""
import pytest

from alasio.testing.migrate import MigrateFailure

# Every arg an old release stored, with the oldest value each of them can hold.
# A user who skipped every release carries this row set, so running the whole
# chain over it proves that no historical arg is left unhandled.
V0_UNION = {
    ('Main', 'Emotion'): {'Mode': 'ignore'},
    ('OpsiGeneral', 'OpsiGeneral'): {'OilLimit': 0},
    ('Main', 'StopCondition'): {'RunCount': -1},
    ('Main', 'Submarine'): {'DistanceToBoss': 1},
    ('Main', 'EnemyPriority'): {'EnemyScaleBalanceWeight': 'S3_enemy_first'},
}


class TestWholeChain:
    def test_a_user_who_never_touched_the_settings_migrates(self, migrate):
        report = migrate.run()

        assert report.get_version() == 3
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate'}

    def test_any_upgrade_path_reaches_the_same_settings(self, migrate):
        for (task, group), value in V0_UNION.items():
            migrate.seed(task, group, value)

        # walks v0 -> v1 -> v2 -> v3 with a write between the releases, then
        # runs v0 -> v3 in one transaction, and requires the same settings
        report = migrate.check_upgrade_paths()

        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert report.effective('OpsiGeneral', 'OpsiGeneral')['OilLimit'] == 500
        assert report.effective('Main', 'StopCondition')['RunCount'] == 0
        assert report.effective('Main', 'Submarine')['DistanceToBoss'] == '1_grid_to_boss'
        assert report.effective('Main', 'EnemyPriority') == {
            'EnemyScaleBalanceWeight': 'default_mode'}

    def test_an_arg_no_release_declares_fails_the_run(self, migrate):
        # an arg of a release older than the chain: the strict model reports it
        # instead of dropping it silently, and the run fails on the warning
        migrate.seed('Main', 'Emotion', {'Mode': 'calculate', 'LegacyFlag': True})

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert 'example_mod: 1 warning during v0 -> v3' in str(e.value)
        assert 'Object contains unknown field `LegacyFlag`' in str(e.value)
