"""
The upgrade paths of every run: release by release, and in one transaction.

A user upgrades either release by release, with a store between the versions, or
skips releases and upgrades in one transaction. Both must end with the same
settings, so the tool walks the seed of every run both ways and compares the
settings the passes end with: a test of a version never states the check. The
store between two versions drops an entry that restates a default, refuses an arg
the model does not declare and replaces a rejected value, and a row that is not
in the form the model writes reaches the next version in two shapes.
"""
import pytest

from alasio.config.alasio.group_base import OptionalValue
from alasio.testing.migrate import MigrateFailure
from tests.config.migrate.helpers import step, use_chain

pytestmark = [
    pytest.mark.parallel,
]

EMOTION = {'Main_Emotion': ('Main', 'Emotion')}
STOP = {'Main_StopCondition': ('Main', 'StopCondition')}


class TestSamePath:
    def test_both_paths_end_with_the_same_settings(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
            2: step('migrate_runs', STOP, "Main_StopCondition['RunCount'] = {'enable': True, 'value': 3}"),
        })

        report = synthetic.run()

        assert report.get_version() == 2
        assert report.effective('Main', 'StopCondition')['OilLimit'] == 2000
        assert report.effective('Main', 'StopCondition')['RunCount'] == OptionalValue(enable=True, value=3)
        # one version per stage, then the whole chain once
        assert [(stage.version.from_version, stage.version.to_version) for stage in report.stages] == [
            (0, 1), (1, 2), (0, 2)]

    def test_the_stepwise_pass_produces_the_seed_of_the_next_stage(
            self, synthetic, monkeypatch):
        seen = []
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
            2: (
                "def migrate_runs(Main_StopCondition: dict) -> None:\n"
                "    seen.append(dict(Main_StopCondition))\n"
                "    Main_StopCondition['RunCount'] = {'enable': True, 'value': 3}\n",
                [('migrate_runs', STOP)],
            ),
        }, context={'seen': seen})

        synthetic.run()

        # the stepwise stage starts from the stored row of v1, the one-shot
        # passes what v1 left in memory; both are the same here
        assert seen == [{'OilLimit': 2000}, {'OilLimit': 2000}]

    def test_a_key_of_an_earlier_version_is_compared_too(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_mode', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = synthetic.run()

        # the last stage of the stepwise pass only ran v2, and the executor only
        # resolved the keys of v2 for it: the comparison still answers the row
        # v1 wrote, because the one-shot resolved every key of the chain
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert report.models[('Main', 'Emotion')] is not None

    def test_the_check_can_be_turned_off(self, synthetic, monkeypatch):
        """One pass, one stage entry: the flag is the way out of the extra runs"""
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_mode', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = synthetic.run(check_paths=False)

        assert report.stages == (report.result,)
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}


class TestBrokenPath:
    def test_a_row_the_store_rewrites_between_the_releases_is_reported(
            self, synthetic, monkeypatch):
        """
        Every step leaves a row a store accepts, and the paths still differ: the
        seed restates a default, the stepwise store drops it, and a version that
        asks whether the key is there answers differently.
        """
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_nothing', EMOTION),
            2: step(
                'migrate_mode', EMOTION,
                "Main_Emotion['Mode'] = 'calculate_ignore' if 'Mode' in Main_Emotion "
                "else 'ignore'",
            ),
        })
        # 'calculate' is the default of the field: a store keeps no key for it
        synthetic.seed('Main', 'Emotion', {'Mode': 'calculate'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert str(e.value) == """\
example_mod: the upgrade path changes the result

  Main.Emotion.Mode
    one shot v0 -> v2: 'calculate_ignore'
    step by step v0 -> v2: 'ignore'"""

    def test_a_test_of_the_one_shot_path_turns_the_check_off(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_nothing', EMOTION),
            2: step(
                'migrate_mode', EMOTION,
                "Main_Emotion['Mode'] = 'calculate_ignore' if 'Mode' in Main_Emotion "
                "else 'ignore'",
            ),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'calculate'})

        report = synthetic.run(check_paths=False)

        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
