"""
Tests of the generator of the library itself.

The library keeps its config tree in ``alasio/config``, next to the code,
rather than in the ``module/config`` of a mod. Its migration chain is the
``migrate`` folder there, next to the executor: the base generator scans the
private ``_migrate`` folder of a mod only.
"""
import pytest

from alasio.config.entry.mod_entry import ModEntry
from alasio.config_dev.gen_alasio import Generator
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.file.jsonfile import json_dumps_custom_indent
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

NAV = """\
Campaign:
  args:
    Name: main
"""
TASKS = """\
Farming:
  groups:
    Campaign:
"""
# Two tasks of the library, to check that a row of one is not written as the other
TWO_NAV = """\
Campaign:
  args:
    Name: main
GemsCampaign:
  args:
    Name: gems
"""
TWO_TASKS = """\
Farming:
  groups:
    Campaign:
GemsFarming:
  groups:
    GemsCampaign:
"""
FUNC = """\
def migrate_campaign(Farming_Campaign: dict) -> None:
    Farming_Campaign['Name'] = 'x'
"""
INDEX = """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_campaign", "args": {"Farming_Campaign": ["Farming", "Campaign"]}}]
  }
}"""


def build(fs, nav=NAV, tasks=TASKS):
    """
    Build the generator of the library with one nav on the fake filesystem.

    The nav is declared under ``alasio/config``, the layout of the library, and
    the entry is the one of the library: the generator scans no mod and reads no
    alasio of its own.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        nav (str): Content of {nav}.args.yaml
        tasks (str): Content of {nav}.tasks.yaml

    Returns:
        Generator:
    """
    gen = Generator(ModEntry.alasio)
    folder = gen.path_config.joinpath('main')
    fs.create_file(folder.joinpath('main.args.yaml'), contents=nav)
    fs.create_file(folder.joinpath('main.tasks.yaml'), contents=tasks)
    return gen


def write_version(fs, gen, version, source=FUNC):
    """
    Create one version file of the chain of the library.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        gen (Generator): Generator of the library
        version (int): Version of the file
        source (str): Python source of the version file
    """
    fs.create_file(gen.migrate_folder.joinpath(f'v{version}.py'), contents=source)


class TestMigrateFolder:
    def test_the_chain_is_the_migrate_folder_of_a_mod(self, fs):
        """The library keeps its chain in the folder a mod uses, no override"""
        gen = build(fs)

        assert gen.migrate_folder == gen.path_config.joinpath('_migrate')

    def test_the_index_points_at_the_file_of_the_library(self, fs):
        """The file of an entry is relative to the config folder, as the runner reads it"""
        gen = build(fs)
        write_version(fs, gen, 1)

        assert json_dumps_custom_indent(gen.migrate_index_data).decode() == INDEX


class TestMigrateArgs:
    """
    The chain of the library migrates the rows of the library only.

    The tasks of the library are its own and a mod cannot declare one of them, so
    the task of an argument is the whole check: a task the library does not
    declare belongs to a mod. The groups are not checked against the current
    release, because a released script keeps the group names of the release that
    shipped it.
    """

    def test_a_row_of_the_library_is_accepted(self, fs):
        gen = build(fs)
        write_version(fs, gen, 1)

        assert json_dumps_custom_indent(gen.migrate_index_data).decode() == INDEX

    def test_a_row_of_a_mod_is_rejected(self, fs):
        """Main_Emotion is a row of a mod, never a row of the library"""
        gen = build(fs)
        write_version(fs, gen, 1, source='def migrate_mod(Main_Emotion: dict) -> None:\n    pass\n')

        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data

        assert excinfo.value.msg == (
            'Argument "Main_Emotion" of "migrate_mod" refers to "Main.Emotion", and "Main" is '
            'not a task of the library: the chain of the library migrates the rows of "Farming" only')
        assert excinfo.value.file.endswith('_migrate/v1.py')
        assert excinfo.value.keys == ['migrate_mod', 'Main_Emotion']

    def test_a_row_of_a_task_a_release_removed_is_rejected(self, fs):
        """A task outside the library is a task of a mod, whatever its name"""
        gen = build(fs)
        write_version(fs, gen, 1, source='def migrate_x(OldTask_Campaign: dict) -> None:\n    pass\n')

        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data

        assert '"OldTask" is not a task of the library' in excinfo.value.msg

    def test_a_group_a_release_removed_is_accepted(self, fs):
        """A released script keeps naming the group of the release that shipped it"""
        gen = build(fs)
        write_version(fs, gen, 1, source='def migrate_x(Farming_Retired: dict) -> None:\n    pass\n')

        assert 'Farming_Retired' in json_dumps_custom_indent(gen.migrate_index_data).decode()

    def test_a_group_of_another_task_of_the_library_is_rejected(self, fs):
        """A row is stored under the task declaring its group, not under a borrower"""
        gen = build(fs, nav=TWO_NAV, tasks=TWO_TASKS)
        write_version(fs, gen, 1, source='def migrate_x(Farming_GemsCampaign: dict) -> None:\n    pass\n')

        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data

        assert excinfo.value.msg == (
            'Argument "Farming_GemsCampaign" of "migrate_x" refers to "Farming.GemsCampaign", '
            'which is a group of "GemsFarming", not of "Farming"')

    def test_the_generation_stops_before_any_file_is_written(self, fs):
        gen = build(fs)
        write_version(fs, gen, 1, source='def migrate_mod(Main_Emotion: dict) -> None:\n    pass\n')

        with pytest.raises(DefinitionError):
            gen._generate()

        assert not gen.migrate_index_file.exists()
        assert not gen.model_index_file.exists()
        assert not gen.task_index_file.exists()


class TestGenerateMigrateIndex:
    def test_the_index_is_written(self, fs):
        gen = build(fs)
        write_version(fs, gen, 1)

        with logger.mock_capture_writer() as capture:
            gen._generate()
        assert capture.concat() == """\
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/main/main_model.py
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/main/main_i18n.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/model.index.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/main/main_config.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/task.index.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/migrate.index.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/config.index.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/nav.order.yaml
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/nav.index.json
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/config_generated.py
INFO | Write config E:/ProgramData/Pycharm/Alasio/alasio/config/_index/mod_entry.yaml
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/mod_entry.yaml
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/_index/task_entry.py
INFO | Write file E:/ProgramData/Pycharm/Alasio/alasio/config/alasio/group_export.py
"""

        assert gen.migrate_index_file.atomic_read_text() == INDEX

    def test_a_broken_chain_is_rejected_before_any_file_is_written(self, fs):
        gen = build(fs)
        write_version(fs, gen, 1)
        write_version(fs, gen, 3)

        with pytest.raises(DefinitionError) as excinfo:
            gen._generate()

        assert 'missing "v2.py"' in excinfo.value.msg
        assert not gen.migrate_index_file.exists()
        assert not gen.model_index_file.exists()
        assert not gen.task_index_file.exists()
