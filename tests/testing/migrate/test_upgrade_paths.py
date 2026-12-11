"""
``check_upgrade_paths()``: the same seed, release by release and in one shot.

A user upgrades either release by release, with a write between the versions,
or in one transaction when releases were skipped. Both must end with the same
settings; a step that leaves a row the next store rewrites breaks that.
"""
import pytest

from alasio.testing.migrate import MigrateFailure
from tests.config.migrate.helpers import step, use_chain

EMOTION = {'Main_Emotion': ('Main', 'Emotion')}
STOP = {'Main_StopCondition': ('Main', 'StopCondition')}


class TestBrokenPath:
    def test_a_temporary_arg_is_reported_at_the_step_that_left_it(
            self, synthetic, monkeypatch):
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
            synthetic.check_upgrade_paths()

        # the first stepwise stage stores the row at v1, and the model refuses
        # the temporary arg there: the stage fails before the two results are
        # even compared
        assert str(e.value).startswith('example_mod: 1 warning during v0 -> v1')
        assert 'Object contains unknown field `Temp`' in str(e.value)

    def test_a_default_value_is_reported_at_the_step_that_wrote_it(
            self, synthetic, monkeypatch):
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
            synthetic.check_upgrade_paths()

        # reported at v1, not by comparing the two final results
        assert str(e.value).startswith('example_mod: v1 left a declared row unstorable')


class TestSamePath:
    def test_both_paths_end_with_the_same_settings(self, synthetic, monkeypatch):
        v1_calls = []
        v2_calls = []
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
            2: step('migrate_runs', STOP, "Main_StopCondition['RunCount'] = 3"),
        }, context={'v1_calls': v1_calls, 'v2_calls': v2_calls})

        report = synthetic.check_upgrade_paths()

        assert report.get_version() == 2
        assert report.effective('Main', 'StopCondition')['OilLimit'] == 2000
        assert report.effective('Main', 'StopCondition')['RunCount'] == 3
        # one version per stage, then the whole chain once
        assert len(report.stages) == 3
        assert [(stage.from_version, stage.to_version) for stage in report.stages] == [
            (0, 1), (1, 2), (0, 2)]

    def test_the_stepwise_pass_produces_the_seed_of_the_next_stage(
            self, synthetic, monkeypatch):
        seen = []
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
            2: (
                "def migrate_runs(Main_StopCondition: dict) -> None:\n"
                "    seen.append(dict(Main_StopCondition))\n"
                "    Main_StopCondition['RunCount'] = 3\n",
                [('migrate_runs', STOP)],
            ),
        }, context={'seen': seen})

        synthetic.check_upgrade_paths()

        # the stepwise stage starts from the stored row of v1, the one-shot
        # passes what v1 left in memory; both are the same here
        assert seen == [{'OilLimit': 2000}, {'OilLimit': 2000}]

    def test_a_key_of_an_earlier_version_is_compared_too(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_mode', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: step('migrate_limit', STOP, "Main_StopCondition['OilLimit'] = 2000"),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = synthetic.check_upgrade_paths()

        # the last stage of the stepwise pass only ran v2, and the executor only
        # resolved the keys of v2 for it: the report still answers the row v1
        # wrote, because the stages hand their models over as they run
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert report.models[('Main', 'Emotion')] is not None

    def test_a_stage_that_does_not_reach_its_target_fails(
            self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_one', EMOTION, "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: ("def migrate_two(Main_Emotion: dict) -> None:\n    raise RuntimeError('boom')\n",
                [('migrate_two', EMOTION)]),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.check_upgrade_paths()

        assert 'warning' in str(e.value)
        assert 'boom' in str(e.value)
