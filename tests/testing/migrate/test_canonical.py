"""
Assertion F: after every version, every declared row must survive one store.

A store between two releases is what differs between a user who upgrades
release by release and one who skips releases: it drops an arg the model does
not declare, drops an entry restating a default, and replaces a rejected
value. A row that is not in the form the model writes therefore reaches the
next version in two different shapes.
"""
import pytest

from alasio.config.migrate.runner import ConfigMigrator
from alasio.logger import logger
from alasio.testing.migrate import MigrateFailure, _StepObserver
from tests.config.migrate.helpers import MEMORY, step, use_alasio_chain, use_chain, write_mod, write_row

pytestmark = [
    pytest.mark.parallel,
]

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

    def test_a_default_value_written_by_the_last_version_fails(self, synthetic, monkeypatch):
        """
        No version after this one reads the row, so the two upgrade paths end
        the same: only the per-step check can see the write the chain end drops.
        """
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_default', EMOTION, "Main_Emotion['Mode'] = 'calculate'"),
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
                    "Main_StopCondition['RunCount'] = {'enable': True, 'value': 3}"),
        })

        report = synthetic.run()

        assert report.get_version() == 2
        assert report.value('Main', 'StopCondition') == {'OilLimit': 2000, 'RunCount': {'enable': True, 'value': 3}}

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


class TestChainLabel:
    """
    The two chains are numbered on their own, so the message names the chain.

    The first version of alasio and the first version of the mod both run as
    v1: a message that names only the version does not say which script left
    the row unstorable, and the author reads it as the version of the mod.

    The tool starts the chain of alasio at the target the mod declares, so a
    test of a mod never runs it; the executor is built here to run both chains,
    with the observer the tool passes to every run.
    """

    @staticmethod
    def run(monkeypatch, mod, seeds, alasio_versions, mod_versions):
        """
        Run both chains over the memory database with a step observer.

        Args:
            monkeypatch (MonkeyPatch): The test fixture
            mod (Mod): The mod whose chains run
            seeds (dict): key: (task, group), value: the setting of the seed
            alasio_versions (dict): The versions of the chain of alasio
            mod_versions (dict): The versions of the chain of the mod

        Returns:
            _StepObserver: The observer, after the run
        """
        write_mod()
        seeded = {key: write_row(*key, value) for key, value in seeds.items()}
        alasio = use_alasio_chain(monkeypatch, mod, alasio_versions)
        use_chain(monkeypatch, mod, mod_versions)
        observer = _StepObserver(seeded)
        migrator = ConfigMigrator(mod, MEMORY, on_step=observer.observe)
        # The executor reads the chain of alasio from its cached `alasio`
        migrator.__dict__['alasio'] = alasio
        with logger.mock_capture_writer():
            migrator.ensure()
        return observer

    def test_a_step_of_the_library_names_its_chain(self, mod, monkeypatch):
        observer = self.run(
            monkeypatch, mod,
            seeds={('Main', 'Emotion'): {'Mode': 'ignore'}},
            alasio_versions={
                1: step('migrate_temp', EMOTION, "Main_Emotion['Temp'] = 'hard'"),
            },
            mod_versions={
                # the chain end is clean, so only the step of the library is
                # the one that made the row unstorable
                1: step('migrate_mode', EMOTION, "Main_Emotion.pop('Temp', None)"),
            },
        )

        assert observer.unstorable_message() == """\
alasio: v1 left a declared row unstorable

  Main.Emotion
    after v1 ({'Mode': 'ignore', 'Temp': 'hard'}): Object contains unknown field `Temp`

  a store here would hand the next version a different row than a run that kept going"""

    def test_the_rows_of_both_chains_are_labelled_with_their_chain(self, mod, monkeypatch):
        observer = self.run(
            monkeypatch, mod,
            seeds={
                ('Main', 'Emotion'): {'Mode': 'ignore'},
                ('Main', 'Submarine'): {'Fleet': 2},
            },
            alasio_versions={
                1: step('migrate_temp', EMOTION, "Main_Emotion['Temp'] = 'hard'"),
            },
            mod_versions={
                1: step('migrate_legacy', SUBMARINE, "Main_Submarine['Legacy'] = 1"),
            },
        )

        # both chains ran a v1: the row of the chain the header names keeps the
        # short label, the row of the other chain carries its own
        assert observer.unstorable_message() == """\
alasio: v1 left a declared row unstorable

  Main.Emotion
    after v1 ({'Mode': 'ignore', 'Temp': 'hard'}): Object contains unknown field `Temp`
  Main.Submarine
    after example_mod v1 ({'Fleet': 2, 'Legacy': 1}): Object contains unknown field `Legacy`

  a store here would hand the next version a different row than a run that kept going"""
