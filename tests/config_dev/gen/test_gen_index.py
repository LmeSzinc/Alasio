"""
Tests of IndexGenerator._generate() as the orchestrator of the generators.

The generated files are covered by the subdirectories, this file only checks
the order of the steps that belongs to IndexGenerator itself.
"""
import pytest

from alasio.config_dev.gen_index import IndexGenerator
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.path.calc import joinpath
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import fake_root, make_entry, nav_dir


def build(fs, navs):
    """
    Build an IndexGenerator over a mod of the fake filesystem.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        navs (dict[str, str]): key: nav name, value of {nav}.args.yaml

    Returns:
        IndexGenerator:
    """
    entry = make_entry(fs)
    for nav, yaml in navs.items():
        fs.create_file(joinpath(nav_dir(fs, nav), f'{nav}.args.yaml'), contents=yaml)
    gen = IndexGenerator(entry)
    gen._generate()
    return gen


class TestValidateTaskIndex:
    """
    A row is stored as (ref.task, group), two tasks can point at the same row.

    The generator never produces a row with two models: a cross task group
    inherits the model of the task that owns it, see build_group_mro(). The check
    is the guard of that rule, for a hand-written index and for a change of the
    generator.
    """

    @staticmethod
    def index_of(groups):
        """A task.index.json shape, only the groups matter for the check"""
        return {task: {'group': data, 'config': {'task': [], 'group': []}}
                for task, data in groups.items()}

    def test_one_row_with_two_models_is_rejected(self, fs):
        gen = IndexGenerator(make_entry(fs))
        gen.task_index_data = self.index_of({
            'Main': {'Shared': {'file': 'main/main_model.py', 'cls': 'One', 'task': 'Main'}},
            'Alas': {'Shared': {'file': 'gems/gems_model.py', 'cls': 'Two', 'task': 'Main'}},
        })
        with pytest.raises(DefinitionError) as e:
            gen.validate_task_index()
        assert e.value.msg == (
            '"Shared" of task "Main" is declared with different models '
            '"main/main_model.py:One" and "gems/gems_model.py:Two"')
        assert e.value.file == gen.task_index_file

    def test_one_row_with_one_model_is_accepted(self, fs):
        """A global bind group is declared by its task and by _global_bind"""
        gen = IndexGenerator(make_entry(fs))
        gen.task_index_data = self.index_of({
            '_global_bind': {'Global': {'file': 'main/main_model.py', 'cls': 'Global', 'task': 'Main'}},
            'Main': {'Global': {'file': 'main/main_model.py', 'cls': 'Global', 'task': 'Main'}},
        })
        gen.validate_task_index()

    def test_an_index_without_a_task_is_accepted(self, fs):
        """A mod without a task declares no row, so there is no binding to check"""
        gen = IndexGenerator(make_entry(fs))
        gen.task_index_data = self.index_of({'_global_bind': {}})
        gen.validate_task_index()


class TestMigrateIndex:
    """
    migrate.index.json is built from `_migrate` and validated before any write.
    """

    pytestmark = [
        pytest.mark.parallel,
    ]

    @staticmethod
    def build(fs):
        """A mod with one task and one group, the migration folder left to the test"""
        entry = make_entry(fs)
        folder = nav_dir(fs, 'main')
        fs.create_file(joinpath(folder, 'main.args.yaml'), contents='Campaign:\n  args:\n    Name: main\n')
        fs.create_file(joinpath(folder, 'main.tasks.yaml'), contents='Farming:\n  groups:\n    Campaign:\n')
        return IndexGenerator(entry)

    def test_written(self, fs):
        gen = self.build(fs)
        fs.create_file(
            joinpath(gen.path_config, '_migrate/v1.py'),
            contents='def migrate_campaign(Farming_Campaign: dict) -> None:\n    pass\n')

        with logger.mock_capture_writer() as capture:
            gen._generate()
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Write file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/main/main_config.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Write file {root}module/config/_index/migrate.index.json
INFO | Write file {root}module/config/_index/config.index.json
INFO | Write file {root}module/config/_index/nav.order.yaml
INFO | Write file {root}module/config/_index/nav.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""

        assert gen.migrate_index_file.atomic_read_text() == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_campaign", "args": {"Farming_Campaign": ["Farming", "Campaign"]}}]
  }
}"""

    def test_not_written_without_a_rule(self, fs):
        gen = self.build(fs)

        with logger.mock_capture_writer() as capture:
            gen._generate()
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Write file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/main/main_config.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Write file {root}module/config/_index/config.index.json
INFO | Write file {root}module/config/_index/nav.order.yaml
INFO | Write file {root}module/config/_index/nav.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""

        assert not gen.migrate_index_file.exists()

    def test_stale_file_is_removed(self, fs):
        gen = self.build(fs)
        fs.create_file(gen.migrate_index_file, contents='{"1": {"file": "_migrate/v1.py", "func": []}}')

        with logger.mock_capture_writer() as capture:
            gen._generate()
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Write file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/main/main_config.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Delete file {root}module/config/_index/migrate.index.json
INFO | Write file {root}module/config/_index/config.index.json
INFO | Write file {root}module/config/_index/nav.order.yaml
INFO | Write file {root}module/config/_index/nav.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""

        assert not gen.migrate_index_file.exists()

    def test_a_broken_chain_is_rejected_before_any_file_is_written(self, fs):
        gen = self.build(fs)
        for version in (1, 3):
            fs.create_file(
                joinpath(gen.path_config, f'_migrate/v{version}.py'),
                contents=f'def migrate_{version}(Farming_Campaign: dict) -> None:\n    pass\n')

        with pytest.raises(DefinitionError) as excinfo:
            gen._generate()

        assert 'missing "v2.py"' in excinfo.value.msg
        # nothing of the generation landed, the migration folder is checked first
        assert not gen.model_index_file.exists()
        assert not gen.task_index_file.exists()
        assert not gen.config_index_file.exists()
        assert not gen.migrate_index_file.exists()

    def test_a_file_without_a_migration_function_is_rejected_before_any_file_is_written(self, fs):
        gen = self.build(fs)
        fs.create_file(
            joinpath(gen.path_config, '_migrate/v1.py'),
            contents='def helper(value):\n    return value\n')

        with pytest.raises(DefinitionError) as excinfo:
            gen._generate()

        assert 'No migration function' in excinfo.value.msg
        # the migration folder is validated before the first write
        assert not gen.model_index_file.exists()
        assert not gen.task_index_file.exists()
        assert not gen.config_index_file.exists()
        assert not gen.migrate_index_file.exists()


class TestModelIndex:
    def test_written_without_any_task(self, fs):
        """A mod without a task still gets the plan of its model files."""
        with logger.mock_capture_writer() as capture:
            gen = build(fs, {
                'main': 'Campaign:\n  args:\n    Name: main\n',
                'gems': 'GemsCampaign:\n  parent: Campaign\n  args:\n    Name: gems\n',
            })
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main.tasks.yaml
INFO | Write file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Write file {root}module/config/gems/gems.tasks.yaml
INFO | Write file {root}module/config/gems/gems_model.py
INFO | Write file {root}module/config/gems/gems_i18n.json
INFO | Write file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""
        assert gen.model_index_file.atomic_read_text() == """\
{
  "main/main_model.py": {},
  "gems/gems_model.py": {
    "main/main_model.py": ["Campaign"]
  }
}"""

    def test_written_after_the_model_files(self, fs):
        """The plan lists a model file the same run has just generated."""
        with logger.mock_capture_writer() as capture:
            gen = build(fs, {'main': 'Campaign:\n  args:\n    Name: main\n'})
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main.tasks.yaml
INFO | Write file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Write file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""
        assert gen.dict_nav_config['main'].model_file.exists()
        assert list(gen.model_index_data) == ['main/main_model.py']

    def test_removed_nav_leaves_the_plan(self, fs):
        """A nav whose groups are all removed leaves the plan with its model.

        The files of a previous generation are written by hand here: a stale
        model file, its i18n and the plan that listed it.
        """
        folder = nav_dir(fs, 'main')
        fs.create_file(joinpath(folder, 'main.args.yaml'), contents='Info:\n')
        fs.create_file(joinpath(folder, 'main_model.py'), contents='class Removed:\n    pass\n')
        fs.create_file(joinpath(folder, 'main_i18n.json'), contents='{"Removed": {"_info": {}}}')
        gen = IndexGenerator(make_entry(fs))
        fs.create_file(gen.model_index_file, contents='{"main/main_model.py": {}}')

        with logger.mock_capture_writer() as capture:
            gen._generate()
        root = fake_root(fs)
        assert capture.concat() == f"""\
INFO | Write file {root}module/config/main/main.tasks.yaml
INFO | Delete file {root}module/config/main/main_model.py
INFO | Write file {root}module/config/main/main_i18n.json
INFO | Delete file {root}module/config/_index/model.index.json
INFO | Write file {root}module/config/_index/task.index.json
INFO | Write file {root}module/config/_index/config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""

        # the model of a nav without a class is stale, so the plan has no entry
        # left either: a plan listing a deleted file would be a broken import
        assert not gen.dict_nav_config['main'].model_file.exists()
        assert not gen.model_index_file.exists()
