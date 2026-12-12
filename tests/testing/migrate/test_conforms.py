"""
The sweep scan of the tool: what the migration owns and what old data is.

The tool does not write a second opinion about whether a row is valid: it runs
one pass of ConfigSweep over the snapshot and reads its counts. A row the
chain declared must be clean; a row it never declared is user data the runtime
sweep owns, and a leftover is deleted in the sandbox without failing the run.
"""
import pytest
from msgspecerror import ErrorCtx, ErrorInfo, ErrorType

from alasio.config.sweep.core import ConfigSweep
from alasio.config.sweep.model import ConfigSweepEvent
from alasio.testing.migrate import MigrateFailure, MigrateReport
from tests.config.migrate.helpers import step, use_chain

pytestmark = [
    pytest.mark.parallel,
]

EMOTION = ('Main', 'Emotion')


class TestRealScan:
    def test_a_clean_run_conforms(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.sweep.failed == 0
        assert report.sweep.validated == 0
        report.assert_conforms()

    def test_a_validated_row_the_chain_never_declared_is_old_data(self, migrate):
        # the chain never declares Main.Campaign: the row is user data the
        # runtime sweep owns
        migrate.seed('Main', 'Campaign', {'Mode': 'typo'})

        report = migrate.run()

        assert report.sweep.validated == 1
        validated = [event for event in report.sweep.events if event.is_validation]
        assert [(event.task, event.group) for event in validated] == [('Main', 'Campaign')]
        report.assert_conforms()

    def test_a_leftover_is_deleted_after_the_snapshot(self, migrate):
        migrate.seed('Legacy', 'Retired', {'Flag': True})

        report = migrate.run()

        # the snapshot still holds the row, the scan deleted it in the sandbox
        assert report.value('Legacy', 'Retired') == {'Flag': True}
        assert report.sweep.removed == 1
        assert [event.removed for event in report.sweep.events if event.removed] == [True]
        report.assert_conforms()


class TestRemovedGroup:
    """
    A version file keeps the group names of the release that shipped it, and a
    later release may remove the group.

    The key then has no model, no reader can reach its row, and the sweep scan
    deletes the row as a leftover. The checks must not hold the migration
    responsible for it: the key it declares is not a row it owns any more.
    """

    RETIRED = {'Retired_Group': ('Retired', 'Group')}

    def test_a_group_the_index_removed_is_not_a_row_the_chain_owns(
            self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_retired', self.RETIRED, 'Retired_Group.clear()'),
        })
        synthetic.seed('Retired', 'Group', {'Old': 1})

        report = synthetic.run()

        # the executor resolved the key of a group the index no longer holds to
        # no model: the row is not one the chain owns
        assert report.models == {('Retired', 'Group'): None}
        # the script cleared the group: the row is stored as the empty map, and
        # the scan deletes it because no group of the index declares the key
        assert report.value('Retired', 'Group') == {}
        assert report.sweep.removed == 1
        assert report.sweep.failed == 0
        report.assert_conforms()

    def test_only_the_groups_the_index_still_declares_are_held(
            self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step(
                'migrate_both',
                dict(self.RETIRED, Main_Emotion=EMOTION),
                "Main_Emotion['Mode'] = 'calculate_ignore'",
                'Retired_Group.clear()',
            ),
        })
        synthetic.seed('Retired', 'Group', {'Old': 1})
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = synthetic.run()

        assert set(report.models) == {EMOTION, ('Retired', 'Group')}
        assert report.models[('Retired', 'Group')] is None
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        report.assert_conforms()

    def test_a_row_left_in_a_removed_group_is_a_warning(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_retired', self.RETIRED, "Retired_Group['Old'] = 2"),
        })
        synthetic.seed('Retired', 'Group', {'Old': 1})

        # the row holds a value no model can validate: the executor stores it as
        # written and says so, the same way it would for a real user
        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert 'Retired.Group has no model, the row is stored the way the migration wrote it' \
            in str(e.value)

        report = synthetic.run(check_warnings=False)

        assert report.capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate_retired: set Retired.Group.Old=2
WARNING | Retired.Group has no model, the row is stored the way the migration wrote it
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert report.value('Retired', 'Group') == {'Old': 2}


class TestCompactedRow:
    """
    A declared row the chain end compacts is not a failure of the sweep scan.

    The scan reads the snapshot the chain left, and the chain end has already
    written the row the model writes, so the form that was compacted is the one
    the scan sees. The per-step observer is what catches a version whose write
    the chain end then drops, because that write exists only while the chain
    runs.
    """

    def test_a_row_the_chain_end_compacts_is_not_a_sweep_failure(
            self, synthetic, monkeypatch):
        # 'calculate' is the default of Main.Emotion.Mode: a writer keeps no key
        # for it, so the chain end rewrites the seeded row as the empty map
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_nothing', {'Main_Emotion': EMOTION}),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'calculate'})

        report = synthetic.run()

        assert report.value('Main', 'Emotion') == {}
        # the compacted form is already stored, so there is nothing left for the
        # scan to plan: the event that would name this row never exists
        assert report.sweep.failed == 0
        assert report.sweep.events == []
        report.assert_conforms()

    def test_a_row_a_version_creates_with_only_the_default_is_not_a_failure(
            self, synthetic, monkeypatch):
        # no seed row: every arg is at its default already, so the version
        # writes a value a reader answered before it ran
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_default', {'Main_Emotion': EMOTION},
                    "Main_Emotion['Mode'] = 'calculate'"),
        })

        report = synthetic.run()

        # the row equals the bytes of a missing row, so it is not written at all
        assert report.value('Main', 'Emotion') is None
        assert report.sweep.failed == 0
        assert report.sweep.events == []
        report.assert_conforms()


class TestAssertion:
    def _report(self, mod, sweep, models):
        report = MigrateReport(mod, None, (), None, None, {}, models)
        report.sweep = sweep
        return report

    @staticmethod
    def _models(mod):
        """
        The models map of a run whose chain declares Main.Emotion, and only it.
        """
        model = mod.get_group_model(file='main/main_model.py', cls='Emotion')
        return {EMOTION: model}

    def test_a_failed_row_fails_the_assertion(self, mod):
        sweep = ConfigSweep(mod, ':memory:')
        sweep.failed = 1
        sweep.events = [ConfigSweepEvent(
            task='Main', group='Emotion',
            errors=(ErrorInfo(
                msg='DataInconsistent: the row is declared with different models',
                type=ErrorType.INPUT_REJECTED, loc=(), ctx=ErrorCtx()),))]

        with pytest.raises(MigrateFailure) as e:
            self._report(mod, sweep, self._models(mod)).assert_conforms()

        assert str(e.value) == (
            'example_mod: the sweep scan failed on 1 row(s): Main.Emotion')

    def test_a_validated_declared_row_fails_the_assertion(self, mod):
        sweep = ConfigSweep(mod, ':memory:')
        sweep.failed = 0
        sweep.events = [ConfigSweepEvent(
            task='Main', group='Emotion', new=b'\x80',
            errors=(ErrorInfo(
                msg='Expected `int`, got `str` - at `$.Mode`',
                type=ErrorType.TYPE_MISMATCH, loc=('Mode',), ctx=ErrorCtx()),))]

        with pytest.raises(MigrateFailure) as e:
            self._report(mod, sweep, self._models(mod)).assert_conforms()

        assert str(e.value) == """\
example_mod: the chain wrote a value the model rejects

  Config data validated at ":memory:" Main.Emotion: Expected `int`, got `str` - at `$.Mode`"""

    def test_a_validated_row_outside_the_declared_keys_is_not_a_failure(self, mod):
        sweep = ConfigSweep(mod, ':memory:')
        sweep.failed = 0
        sweep.events = [ConfigSweepEvent(
            task='Main', group='Campaign', new=b'\x80',
            errors=(ErrorInfo(
                msg='Expected `int`, got `str` - at `$.Mode`',
                type=ErrorType.TYPE_MISMATCH, loc=('Mode',), ctx=ErrorCtx()),))]

        self._report(mod, sweep, self._models(mod)).assert_conforms()
