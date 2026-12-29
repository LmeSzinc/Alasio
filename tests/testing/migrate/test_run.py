"""
The shape of one run: generation, versions, role, sandbox and snapshot.

The chain is the one ExampleMod ships; the tests that need another history
declare it in memory, see ``tests.config.migrate.helpers.use_chain()``.
"""
import pytest

import alasio.testing.migrate as migrate_module
from alasio.config.alasio.group_base import OptionalValue
from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.config.entry.model import MigrateFileRef
from alasio.config.migrate.runner import ConfigMigrator
from alasio.config.table.key import AlasioKeyTable
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.migrate import Migrate, MigrateFailure
from tests.config.migrate.helpers import EXAMPLE_MOD, step, use_alasio_chain, use_chain, use_no_alasio_chain

pytestmark = [
    pytest.mark.parallel,
]

MEMORY = ':memory:'


class TestShippedChain:
    def test_an_old_config_is_brought_to_the_target_version(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})
        migrate.seed('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 0})
        migrate.seed('Main', 'StopCondition', {'RunCount': -1})
        migrate.seed('Main', 'Submarine', {'DistanceToBoss': 1})
        migrate.seed('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})

        report = migrate.run()

        assert report.capture.concat() == """\
INFO | [ConfigMigration] ":memory:" example_mod v1 migrate: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_opsi_general: set OpsiGeneral.OpsiGeneral.OilLimit=500
INFO | [ConfigMigration] ":memory:" example_mod v2 migrate_main_stop_condition: del Main.StopCondition.RunCount
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_main_submarine: set Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" example_mod v3 migrate_main_enemy_priority: del Main.EnemyPriority.EnemyScaleBalanceWeight
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert report.result.status == 'migrated'
        assert report.result.version.runs == (1, 2, 3)
        assert report.get_version() == 3
        assert report.get_alasio_version() == migrate.mod.alasio_config_version
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert report.effective('OpsiGeneral', 'OpsiGeneral')['OilLimit'] == 500
        assert report.effective('Main', 'StopCondition')['RunCount'] == OptionalValue(enable=False, value=10)
        assert report.effective('Main', 'Submarine')['DistanceToBoss'] == '1_grid_to_boss'
        assert report.value('Main', 'EnemyPriority') == {}

    def test_a_start_version_equal_to_the_target_fails(self, migrate):
        migrate.at_version(3)

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            'example_mod: nothing to run: the start version equals the target 3; '
            'use at_version(2) or lower')

    def test_a_library_chain_with_work_does_not_unlock_a_run(self, mod, synthetic, monkeypatch):
        """A chain of alasio alone is tested by alasio, not by the tool of a mod"""
        use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        assert mod.alasio_config_version == 1
        synthetic.at_version(3, alasio_version=0)

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert str(e.value) == (
            'example_mod: nothing to run: the start version equals the target 3; '
            'use at_version(2) or lower')

    def test_a_start_version_ahead_of_the_chain_fails(self, migrate):
        migrate.at_version(4)

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            'example_mod: the start version 4 is ahead of the chain at 3, nothing can run')

    def test_a_start_alasio_version_ahead_of_the_chain_fails(self, migrate):
        ahead = migrate.mod.alasio_config_version + 1
        migrate.at_version(2, alasio_version=ahead)

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            f'example_mod: the start alasio version {ahead} is ahead of the chain of alasio at '
            f'{migrate.mod.alasio_config_version}, nothing can run')

    def test_a_stale_declaration_is_reported_before_the_run(self, migrate):
        # a v4.py exists but the generator was not run: mod_entry.yaml still
        # declares 3
        migrate.declared_target = 4

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            'the generated config of "example_mod" is stale: the migration folder holds v3, '
            'mod_entry.yaml declares v4; run the config generator of the mod '
            '(e.g. python -m module.config.gen)')

    def test_an_index_missing_a_declared_version_is_stale(self, mod, migrate, monkeypatch):
        index = mod.migrate_index_data()
        monkeypatch.setattr(mod, 'migrate_index_data', lambda: {
            key: ref for key, ref in index.items() if key != '3'})

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            'migrate.index.json of "example_mod" is stale: missing [3]; '
            'run the config generator of the mod')

    def test_an_index_missing_a_function_of_a_version_is_stale(self, mod, migrate, monkeypatch):
        """A function added to a released file is not in the index until regenerated"""
        index = mod.migrate_index_data()
        entry = index['3']
        monkeypatch.setattr(mod, 'migrate_index_data', lambda: {
            **index, '3': MigrateFileRef(file=entry.file, func=entry.func[:1])})

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            'migrate.index.json of "example_mod" is stale: _migrate/v3.py declares '
            '[migrate_main_submarine(Main_Submarine), migrate_main_enemy_priority(Main_EnemyPriority)] '
            'but the index lists [migrate_main_submarine(Main_Submarine)]; '
            'run the config generator of the mod')

    def test_a_library_chain_ahead_of_the_declaration_is_stale(self, mod, migrate, monkeypatch):
        """A library release that ships a version file needs the mod regenerated"""
        original = migrate_module.discover_versions
        library = env.ALASIO_ROOT.joinpath('alasio/config/_migrate')
        ahead = mod.alasio_config_version + 1

        def spy(folder):
            if PathStr.new(folder) == library:
                return ahead, ()
            return original(folder)

        monkeypatch.setattr(migrate_module, 'discover_versions', spy)

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == (
            f'the generated config of "example_mod" is stale: alasio ships the config migration '
            f'chain at v{ahead}, mod_entry.yaml declares alasio v{mod.alasio_config_version}; '
            f'run the config generator of the mod (e.g. python -m module.config.gen)')

    def test_the_generation_is_checked_once_per_mod(self, mod, monkeypatch):
        """The answer is kept per mod, not per tool: a new Mod of the root reuses it"""
        calls = []
        original = migrate_module.discover_versions

        def spy(folder):
            calls.append(PathStr.new(folder).name)
            return original(folder)

        monkeypatch.setattr(migrate_module, 'discover_versions', spy)

        Migrate(mod).run()
        Migrate(Mod(ModEntry.create(EXAMPLE_MOD, uppath=0))).run()

        # one check reads the chain of the mod and the chain of alasio, the
        # second tool of the same mod reads nothing
        assert calls == ['_migrate', '_migrate']

    def test_a_declared_version_that_changed_is_checked_again(self, mod):
        """The answer names the declaration it passed at, a new one is checked"""
        Migrate(mod).run()

        tool = Migrate(mod)
        tool.declared_target = 4

        with pytest.raises(MigrateFailure) as e:
            tool.run()

        assert str(e.value).startswith(
            'the generated config of "example_mod" is stale: the migration folder holds v3')

    def test_one_tool_runs_the_same_seed_twice(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        first = migrate.run()
        second = migrate.run()

        assert first.result.version.runs == (1, 2, 3)
        assert second.result.version.runs == (1, 2, 3)
        assert first.get_version() == second.get_version() == 3
        assert second.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_the_memory_database_is_dropped_after_the_run(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        # the database the run used is gone; a fresh connection finds no record
        assert AlasioKeyTable(MEMORY).config_version_get() is None
        # the report was snapshotted, so it still answers
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_the_role_is_restored_after_the_run(self, mod, synthetic, monkeypatch):
        # the mod is not on sys.path here: without a package the worker loader
        # falls back to loadpy() instead of reporting the import it cannot make
        monkeypatch.setattr(mod, 'package_name', '')
        seen = []
        use_chain(monkeypatch, mod, {
            1: (
                "def migrate_one(Main_Emotion: dict) -> None:\n"
                "    seen.append(env.PROCESS_ROLE)\n"
                "    Main_Emotion['Mode'] = 'calculate_ignore'\n",
                [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
        }, context={'env': env, 'seen': seen})
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        synthetic.run(role='worker')

        # the one-shot pass and the stepwise stage both load the version file
        assert seen == ['worker', 'worker']
        assert env.PROCESS_ROLE == 'backend'

    def test_an_unknown_role_is_refused(self, migrate):
        with pytest.raises(MigrateFailure) as e:
            migrate.run(role='server')

        assert str(e.value) == 'the role must be "backend" or "worker", got \'server\''

    def test_for_root_builds_the_tool_of_the_mod(self):
        with Migrate.for_root(EXAMPLE_MOD) as migrate:
            assert migrate.mod.name == 'example_mod'
            assert migrate.declared_target == 3

    def test_for_file_walks_up_to_the_mod_root(self):
        with Migrate.for_file(EXAMPLE_MOD.joinpath('module/config/config.py'), uppath=3) as migrate:
            assert migrate.mod.name == 'example_mod'
            assert migrate.declared_target == 3


class TestSyntheticChain:
    def test_a_function_that_returns_a_value_fails_the_run(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: ("def migrate_one(Main_Emotion: dict) -> dict:\n    return {'Mode': 'ignore'}\n",
                [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert 'migrate_one() returned dict, the value is ignored' in str(e.value)

    def test_a_function_that_raises_fails_the_run(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: ("def migrate_one(Main_Emotion: dict) -> None:\n    raise RuntimeError('boom')\n",
                [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with pytest.raises(MigrateFailure) as e:
            synthetic.run()

        assert 'migrate_one() raised: RuntimeError: boom' in str(e.value)
        assert e.value.report.result.version.runs == ()

    def test_an_incomplete_chain_is_accepted_on_request(self, synthetic, monkeypatch):
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: ("def migrate_two(Main_Emotion: dict) -> None:\n    raise RuntimeError('boom')\n",
                [('migrate_two', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = synthetic.run(check_warnings=False, allow_incomplete=True)

        assert report.result.version.runs == (1,)
        # a version that failed does not hold the record back: the target is
        # stamped, so the next pass does not run the failed version again
        assert report.result.version.to_version == 2
        assert report.get_version() == 2
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_an_incomplete_chain_fails_the_run_without_the_warning_check(self, synthetic, monkeypatch):
        """The versions check is what catches a skipped version on its own"""
        use_chain(monkeypatch, synthetic.mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: ("def migrate_two(Main_Emotion: dict) -> None:\n    raise RuntimeError('boom')\n",
                [('migrate_two', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        synthetic.seed('Main', 'Emotion', {'Mode': 'ignore'})

        with pytest.raises(MigrateFailure) as e:
            synthetic.run(check_warnings=False)

        assert str(e.value) == (
            'example_mod: the run ended at v2 instead of v2 '
            '(the chain ran [1] of [1, 2], missing [2]): '
            'the version failed or could not load, the reason is in the log')
        # the record still names the target: the failed version is not retried
        assert e.value.report.result.version.to_version == 2
        assert e.value.report.get_version() == 2


class TestOnStep:
    def test_the_executor_has_no_observer_by_default(self, mod):
        assert ConfigMigrator(mod, MEMORY).on_step is None

    def test_the_observer_sees_every_version(self, mod, monkeypatch):
        # the executor is built here instead of through the tool, so the chain
        # of the library is declared empty: the test is about the observer of
        # the chain of the mod
        use_no_alasio_chain(monkeypatch, mod)
        use_chain(monkeypatch, mod, {
            1: ("def migrate_one(Main_Emotion: dict) -> None:\n    pass\n",
                [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
            2: ("def migrate_two(Main_Emotion: dict) -> None:\n    pass\n",
                [('migrate_two', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        calls = []

        with logger.mock_capture_writer():
            result = ConfigMigrator(
                mod, MEMORY,
                on_step=lambda chain, version, values, models: calls.append(
                    (chain, version, sorted(values), sorted(models, key=str))),
            ).ensure()

        assert result.version.runs == (1, 2)
        assert [(chain, version) for chain, version, _values, _models in calls] == [
            ('example_mod', 1), ('example_mod', 2)]
        assert calls[0][2] == [('Main', 'Emotion')]

    def test_the_observer_names_the_chain_of_every_version(self, mod, monkeypatch):
        # the two chains are numbered on their own: the first version of alasio
        # and the first version of the mod both run as v1, and only the name of
        # the chain tells the observer which script it just saw
        alasio = use_alasio_chain(monkeypatch, mod, {
            1: step('migrate_alasio', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        use_chain(monkeypatch, mod, {
            1: step('migrate_mod', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'ignore'"),
        })
        calls = []

        migrator = ConfigMigrator(
            mod, MEMORY,
            on_step=lambda chain, version, values, models: calls.append((chain, version)))
        # the executor reads the chain of alasio from its cached `alasio`
        migrator.__dict__['alasio'] = alasio
        with logger.mock_capture_writer():
            migrator.ensure()

        assert calls == [('alasio', 1), ('example_mod', 1)]


class TestLibraryChain:
    """
    A test of a mod assumes the library is the release in use.

    The chain of alasio of the installation converts the rows of the library,
    and a mod test states the data its own scripts receive: the run starts at
    the target the mod declares for the library, so a release of the library
    changes no seed, no log and no expectation of a mod test.
    """

    def test_a_run_starts_with_the_library_at_its_declared_target(self, migrate):
        assert migrate.alasio_version == migrate.mod.alasio_config_version
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        # no line of the chain of alasio: only the chain of the mod ran
        assert 'alasio v' not in report.capture.concat()
        assert report.get_alasio_version() == migrate.mod.alasio_config_version

    def test_a_test_that_needs_the_library_chain_states_its_start(self, migrate):
        """A version the test names replaces the default, a mod version does not"""
        migrate.at_version(2)
        assert migrate.alasio_version == migrate.mod.alasio_config_version

        migrate.at_version(2, alasio_version=0)
        assert migrate.alasio_version == 0
