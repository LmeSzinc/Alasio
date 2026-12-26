"""
Tests of the config versions a mod declares, ModBase.config_version.

The versions are not derived at run time: the generation reads the version files
of the update folders and writes the targets into ``mod_entry.yaml``, so the
runtime answers them from the declaration it already loads. A config that is
created later starts at the versions the declaration names, and the migration
runs the chain up to the same numbers.
"""
import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.mod_entry import ALASIO_CONFIG, ModEntry, ModEntryError, ModEntryModel
from alasio.config_dev.migrate.discover import MIGRATE_FOLDER, discover_versions
from alasio.ext import env
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

# The mod of the repository, whose declaration is generated
EXAMPLE_MOD = 'ExampleMod'


def make_mod(fs, version=0, alasio_version=0):
    """
    Build a mod whose declaration names the given versions.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        version (int): Config version of the mod
        alasio_version (int): Config version of the library

    Returns:
        ModBase:
    """
    entry = ModEntry(
        fs.root_dir.path,
        data=ModEntryModel.build(name='test_mod', version=version, alasio_version=alasio_version),
    )
    return ModBase(entry)


class TestDeclaredVersions:
    def test_the_declaration_answers_both_versions(self, fs):
        """Both targets come from the declaration, without reading a folder."""
        mod = make_mod(fs, version=3, alasio_version=2)

        assert mod.config_version == 3
        assert mod.alasio_config_version == 2

    def test_a_mod_without_a_chain_declares_zero(self, fs):
        mod = make_mod(fs)

        assert mod.config_version == 0
        assert mod.alasio_config_version == 0

    def test_the_shipped_mod_declares_its_chain(self):
        """ExampleMod ships v1..v3, the generation wrote the target into its declaration."""
        mod = Mod(ModEntry(env.ALASIO_ROOT.joinpath(EXAMPLE_MOD)))

        assert mod.config_version == 3
        # the declared target of the library is the chain the library ships, so
        # the test follows the release instead of restating its version
        assert mod.alasio_config_version == discover_versions(
            env.ALASIO_ROOT.joinpath(f'{ALASIO_CONFIG}/{MIGRATE_FOLDER}'))[0]


class TestDeclarationModel:
    def test_the_section_has_a_default(self):
        entry = ModEntryModel.build(name='test_mod')

        assert entry.Config.version == 0
        assert entry.Config.alasio_version == 0

    @pytest.mark.parametrize('field', ['version', 'alasio_version'])
    def test_a_negative_version_is_refused(self, fs, field):
        fs.create_file(
            '/mod/module/config/_index/mod_entry.yaml',
            contents=f'Mod:\n  name: m\nConfig:\n  {field}: -1\n')

        with pytest.raises(ModEntryError, match='Expected `int` >= 0'):
            _ = ModEntry('/mod').data

    def test_a_version_is_written_and_read_back(self, fs):
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test_mod', version=2, alasio_version=1),
        )
        with logger.mock_capture_writer() as capture:
            entry.write()
        assert capture.concat() == f"""\
INFO | Write config {entry.file}
INFO | Write file {entry.file}
"""

        assert ModEntry(fs.root_dir.path).data.Config.version == 2
        assert ModEntry(fs.root_dir.path).data.Config.alasio_version == 1
