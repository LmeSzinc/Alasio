"""
Assertion F: after every version, every declared row must survive one store.

A store between two releases is what differs between a user who upgrades
release by release and one who skips releases: it drops an arg the model does
not declare, drops an entry restating a default, and replaces a rejected
value. A row that is not in the form the model writes therefore reaches the
next version in two different shapes.
"""
import pytest

from alasio.testing.migrate import MigrateFailure
from tests.config.migrate.helpers import step, use_chain

EMOTION = {'Main_Emotion': ('Main', 'Emotion')}
SUBMARINE = {'Main_Submarine': ('Main', 'Submarine')}


class TestUnstorableStep:
    def test_a_temporary_arg_left_for_the_next_release_fails(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_temp', EMOTION, "Main_Emotion['Temp'] = 'hard'"),
            2: step(
                'migrate_mode', EMOTION,
                "temp = Main_Emotion.pop('Temp', None)",
                "Main_Emotion['Mode'] = 'calculate_ignore' if temp == 'hard' else 'ignore'",
            ),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert str(e.value) == """\
example_mod: v1 left a declared row unstorable

  Main.Emotion
    after v1 ({'Mode': 'ignore', 'Temp': 'hard'}): Object contains unknown field `Temp`

  a store here would hand the next version a different row than a run that kept going"""

    def test_a_default_value_left_for_the_next_release_fails(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_default', EMOTION, "Main_Emotion['Mode'] = 'calculate'"),
            2: step(
                'migrate_mode', EMOTION,
                "mode = Main_Emotion.get('Mode', 'ignore')",
                "Main_Emotion['Mode'] = 'calculate_ignore' if mode == 'calculate' else 'ignore'",
            ),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert str(e.value) == """\
example_mod: v1 left a declared row unstorable

  Main.Emotion
    after v1 ({'Mode': 'calculate'}): a store would write the row differently

  a store here would hand the next version a different row than a run that kept going"""

    def test_a_rejected_value_fixed_by_the_next_release_fails(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_typo', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore_typo'"),
            2: step('migrate_fix', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        # the chain end is clean, so no warning catches this: only the store
        # between the two releases makes the paths differ
        assert str(e.value) == """\
example_mod: v1 left a declared row unstorable

  Main.Emotion
    after v1 ({'Mode': 'calculate_ignore_typo'}): Invalid enum value \
'calculate_ignore_typo' - at `$.Mode`

  a store here would hand the next version a different row than a run that kept going"""


class TestStorableRun:
    def test_a_non_default_value_crosses_a_release_safely(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_limit', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['OilLimit'] = 2000"),
            2: step('migrate_runs', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['RunCount'] = 3"),
        })

        report = synthetic.run()

        assert report.get_version() == 2
        assert report.value('Main', 'StopCondition') == {'OilLimit': 2000, 'RunCount': 3}

    def test_old_data_of_the_seed_is_not_blamed_on_a_step(self, synthetic, monkeypatch):
        # 'calculate' is the default of the field: the seeded row is not in the
        # form a store writes, and the step that does not touch it is not the
        # one that made it so
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_nothing', EMOTION),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'calculate'})

        report = synthetic.run()

        # the chain end normalizes the row to the bytes of the model
        assert report.value('Main', 'Emotion') == {}

    def test_a_group_without_a_model_is_not_checked(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_unknown', {'NoTask_NoGroup': ('NoTask', 'NoGroup')},
                    "NoTask_NoGroup['Old'] = 1"),
        })
        synthetic.seed('NoTask', 'NoGroup', {'Old': 1})

        report = synthetic.run(check_warnings=False)

        # stored as written, because there is no model to convert it
        assert report.value('NoTask', 'NoGroup') == {'Old': 1}

    def test_an_unreadable_seed_is_not_blamed_on_a_step(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_fleet', SUBMARINE, "Main_Submarine['Fleet'] = 1"),
        })
        synthetic.seed_raw('Main', 'Submarine', b'not msgpack')

        report = synthetic.run(check_warnings=False)

        assert report.capture.count_warning() == 1
        assert report.value('Main', 'Submarine') == {'Fleet': 1}
