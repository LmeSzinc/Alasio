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
from alasio.testing.filesystem import fs  # noqa: F401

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
FUNC = """\
def migrate_campaign(Farming_Campaign: dict) -> None:
    Farming_Campaign['Name'] = 'x'
"""
INDEX = """\
{
  "1": {
    "file": "migrate/v1.py",
    "func": [{"name": "migrate_campaign", "args": {"Farming_Campaign": ["Farming", "Campaign"]}}]
  }
}"""


def build(fs):
    """
    Build the generator of the library with one nav on the fake filesystem.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture

    Returns:
        Generator:
    """
    gen = Generator(ModEntry.alasio)
    folder = gen.path_config.joinpath('main')
    fs.create_file(folder.joinpath('main.args.yaml'), contents=NAV)
    fs.create_file(folder.joinpath('main.tasks.yaml'), contents=TASKS)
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
    def test_the_chain_is_the_migrate_folder(self, fs):
        """The version files live in alasio/config/migrate, not in _migrate"""
        gen = build(fs)

        assert gen.migrate_folder == gen.path_config.joinpath('migrate')

    def test_the_index_points_at_the_file_of_the_library(self, fs):
        """The file of an entry is relative to the config folder, as the runner reads it"""
        gen = build(fs)
        write_version(fs, gen, 1)

        assert json_dumps_custom_indent(gen.migrate_index_data).decode() == INDEX


class TestGenerateMigrateIndex:
    def test_the_index_is_written(self, fs):
        gen = build(fs)
        write_version(fs, gen, 1)

        gen._generate()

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
