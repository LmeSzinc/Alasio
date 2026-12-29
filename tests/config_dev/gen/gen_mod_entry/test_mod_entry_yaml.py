"""
Tests of the declaration of a mod and its entry module
(GenModEntry.generate_mod_entry).

The declaration of a mod is maintained like config/deploy.yaml: the generator
writes it from the yaml model, so the file follows the model — the keys in the
order of the model, the comments of its ``help`` annotations, and the format
of YamlConfig. The write itself is ``ModEntry.write``, the generator only
hands it the git staging.

Next to it the generator writes ``mod_entry.py``, the one place the code of
the mod creates its entry: every module of the mod imports MOD_ENTRY from it
instead of computing the root from its own depth.
"""
import pytest

from alasio.config.entry.mod_entry import MOD_CONFIG, ModEntry, ModEntryModel
from alasio.config_dev.gen import gen_mod_entry
from alasio.config_dev.gen.gen_mod_entry import GenModEntry, get_provide_pypi_mirrors
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import GitAddSpy


def build(fs, entry=None):
    """
    Build a GenModEntry over the mod root of the fake filesystem.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        entry (ModEntry, optional): Entry to generate from, default to an
            entry of the fake root with the default values

    Returns:
        GenModEntry:
    """
    if entry is None:
        entry = ModEntry(fs.root_dir.path, data=ModEntryModel.build(name='test'))
    return GenModEntry(entry)


def write_entry(gen, **kwargs):
    """Run generate_mod_entry() and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        result = gen.generate_mod_entry(**kwargs)
    if not result:
        assert capture.concat() == ''
    elif gen.entry.path_config != MOD_CONFIG:
        assert capture.concat() == f"""\
INFO | Write config {gen.mod_entry_file}
INFO | Write file {gen.mod_entry_file}
"""
    else:
        assert capture.concat() == f"""\
INFO | Write config {gen.mod_entry_file}
INFO | Write file {gen.mod_entry_file}
INFO | Write file {gen.mod_entry_py_file}
"""
    return result


def write_entry_py(gen, **kwargs):
    """Run generate_mod_entry_py() and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        result = gen.generate_mod_entry_py(**kwargs)
    if result:
        assert capture.concat() == f"""\
INFO | Write file {gen.mod_entry_py_file}
"""
    else:
        assert capture.concat() == ''
    return result


class TestGenerateModEntry:
    def test_writes_every_key_of_the_model(self, fs):
        """A mod without a declaration gets one, with every key of the model."""
        gen = build(fs)

        assert write_entry(gen) is True

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        keys = [line.partition(':')[0] for line in text.splitlines()
                if line and not line.startswith(('#', '-', ' '))]
        assert keys == list(ModEntryModel.__struct_fields__)

    def test_comments_come_from_the_model(self, fs):
        """The help annotation of the model is the comment of the key."""
        gen = build(fs)

        write_entry(gen)

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        assert '# Name of the mod, the key the framework identifies it by' in text
        assert '# Task order of the scheduler, a task runs before the tasks after it' in text

    def test_read_back_is_the_entry(self, fs):
        """The written declaration reads back to the entry it was written from."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(
                name='test',
                gui_language=['zh-CN', 'ja-JP'],
                pack_deps=['httpx'],
                scheduler_priority='A > B > C',
            ),
        )
        gen = build(fs, entry)

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).data == entry.data

    def test_second_run_writes_nothing(self, fs):
        """The generator is idempotent: the file is written once."""
        gen = build(fs)
        assert write_entry(gen) is True

        assert write_entry(gen) is False

    def test_missing_key_is_added_with_the_default(self, fs):
        """A declaration of some keys only is completed with the model defaults."""
        gen = build(fs)
        fs.create_file(gen.mod_entry_file, contents='Mod:\n  name: test\n')

        write_entry(gen)

        entry = ModEntry(fs.root_dir.path)
        assert entry.name == 'test'
        assert entry.path_main == 'module/main.py'
        assert entry.pack_deps == ('alasio', 'msgspecerror')

    def test_declared_value_is_kept(self, fs):
        """A value the file declares survives the generation."""
        gen = build(fs, ModEntry(fs.root_dir.path, data=ModEntryModel.build(name='test', path_assets='res')))
        fs.create_file(gen.mod_entry_file, contents='Mod:\n  name: test\n  path_assets: res\n')

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).path_assets == 'res'

    def test_unknown_key_is_dropped(self, fs):
        """A key the model does not know is not written back."""
        gen = build(fs)
        fs.create_file(gen.mod_entry_file, contents='Mod:\n  name: test\nfuture_key: 1\n')

        write_entry(gen)

        assert 'future_key' not in open(gen.mod_entry_file, encoding='utf-8').read()

    def test_stages_the_file(self, fs):
        """A changed file is staged, an unchanged one is not."""
        gen = build(fs)
        gitadd = GitAddSpy()

        write_entry(gen, gitadd=gitadd)
        assert [PathStr.new(f).name for f in gitadd.files] == ['mod_entry.yaml', 'mod_entry.py']

        write_entry(gen, gitadd=gitadd)
        assert [PathStr.new(f).name for f in gitadd.files] == ['mod_entry.yaml', 'mod_entry.py']

    def test_file_of_the_entry_layout(self, fs):
        """The declaration is written under the config folder of the mod."""
        gen = build(fs)

        assert PathStr.new(gen.mod_entry_file) == \
            PathStr.new(fs.root_dir.path).joinpath(f'{MOD_CONFIG}/_index/mod_entry.yaml')

    def test_alasio_layout(self, fs):
        """The entry of the library writes its declaration under alasio/config."""
        gen = GenModEntry(ModEntry.alasio)

        file = PathStr.new(gen.mod_entry_file)
        assert file.name == 'mod_entry.yaml'
        assert file.uppath(3).name == 'alasio'

    def test_alasio_layout_writes_no_module(self, fs):
        """The entry of the library is a value of its code, no module of it."""
        gen = GenModEntry(ModEntry.alasio)

        write_entry(gen)

        assert not PathStr.new(gen.mod_entry_py_file).exists()

    def test_logs_the_write(self, fs):
        """A write is reported, a skipped one is silent."""
        gen = build(fs)

        with logger.mock_capture_writer() as capture:
            gen.generate_mod_entry()
        assert capture.fd.any_contains('Write file')

        with logger.mock_capture_writer() as capture:
            gen.generate_mod_entry()
        assert not capture.fd.any_contains('Write file')


class TestConfigVersions:
    """
    The generator writes the targets of the migration chains into the declaration.
    """

    pytestmark = [
        pytest.mark.parallel,
    ]

    def test_the_chain_of_the_mod_is_written(self, fs):
        """The target of the mod is the highest version file of its migration folder."""
        gen = build(fs)
        folder = gen.path_config.joinpath('_migrate')
        fs.create_file(f'{folder}/v1.py', contents='')
        fs.create_file(f'{folder}/v2.py', contents='')

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).data.Config.version == 2

    def test_the_chain_of_the_library_is_written(self, fs, monkeypatch):
        """The library ships the target its own version files reach."""
        gen = build(fs)
        library = '/library'
        fs.create_file(f'{library}/alasio/config/_migrate/v1.py', contents='')
        fs.create_file(f'{library}/alasio/config/_migrate/v3.py', contents='')
        fs.create_file(f'{library}/alasio/config/_migrate/v2.py', contents='')
        monkeypatch.setattr(gen_mod_entry.env, 'ALASIO_ROOT', PathStr.new(library))

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).data.Config.alasio_version == 3

    def test_a_mod_without_a_chain_declares_zero(self, fs):
        gen = build(fs)

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).data.Config.version == 0
        assert ModEntry(fs.root_dir.path).data.Config.alasio_version == 0


class TestGenerateModEntryPy:
    """The module that exposes the entry to the code of the mod."""

    def test_file_content(self, fs):
        """The module creates the entry from its own depth, 4 levels below the root."""
        gen = build(fs)

        assert write_entry_py(gen) is True

        assert open(gen.mod_entry_py_file, encoding='utf-8').read() == """\
from alasio.config.entry.mod_entry import ModEntry

# This file was auto-generated, do not modify it manually. To generate:
# ``` python -m module.config.gen ```

MOD_ENTRY = ModEntry.create(__file__, uppath=4)
"""

    def test_next_to_the_declaration(self, fs):
        """The module lives next to mod_entry.yaml, in the _index folder."""
        gen = build(fs)

        assert PathStr.new(gen.mod_entry_py_file) == \
            PathStr.new(fs.root_dir.path).joinpath(f'{MOD_CONFIG}/_index/mod_entry.py')
        assert PathStr.new(gen.mod_entry_py_file).uppath(1) == \
            PathStr.new(gen.mod_entry_file).uppath(1)

    def test_second_run_writes_nothing(self, fs):
        """The generator is idempotent: the module is written once."""
        gen = build(fs)

        assert write_entry_py(gen) is True
        assert write_entry_py(gen) is False


class TestModEntryBlockScalar:
    def test_multiline_priority_stays_a_block(self, fs):
        """A multi-line order is written as a block scalar, not escaped."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test', scheduler_priority='A > B\n> C'),
        )
        gen = build(fs, entry)

        write_entry(gen)

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        assert '  scheduler_priority: |-\n    A > B\n    > C\n' in text
        assert ModEntry(fs.root_dir.path).scheduler_priority == 'A > B\n> C'

    def test_single_line_priority_is_plain(self, fs):
        """A single-line order is a plain scalar, the file stays readable."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test', scheduler_priority='A > B'),
        )
        gen = build(fs, entry)

        write_entry(gen)

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        assert '  scheduler_priority: A > B\n' in text


class TestProvideMirrors:
    """The provide pypi mirrors are derived from the update source mirrors."""

    @pytest.mark.parametrize('mirrors, expected', [
        # no update source: no provide mirrors
        ('', ''),
        # a single url: the wheel index is the sibling of the pack repo
        (
            'https://pack.example/alas/LmeSzinc_Alasio_master/packrepo',
            {'mirror_default': 'https://pack.example/alas/LmeSzinc_Alasio_master/wheel'},
        ),
        # trailing slashes are tolerated
        (
            'https://pack.example/alas/packrepo///',
            {'mirror_default': 'https://pack.example/alas/wheel'},
        ),
        # a url without the packrepo segment has no sibling wheel index
        ('https://pypi.example/simple', ''),
        # flat mirrors: name to url, each mirror is a group of its own
        (
            {'cn': 'https://cn.example/alas/packrepo', 'global': 'https://global.example/alas/packrepo'},
            {'mirror_cn': 'https://cn.example/alas/wheel', 'mirror_global': 'https://global.example/alas/wheel'},
        ),
        # nested mirrors: only the members whose url ends with packrepo derive
        (
            {'cn': {'tsinghua': 'https://tsinghua.example/alas/packrepo',
                    'aliyun': 'https://aliyun.example/simple'},
             'global': {'pypi': 'https://pypi.example/alas/packrepo'}},
            {'mirror_tsinghua': 'https://tsinghua.example/alas/wheel',
             'mirror_pypi': 'https://pypi.example/alas/wheel'},
        ),
        # the flat and nested forms mixed per group
        (
            {'cn': {'self': 'https://self.example/alas/packrepo'},
             'global': 'https://global.example/alas/packrepo'},
            {'mirror_self': 'https://self.example/alas/wheel',
             'mirror_global': 'https://global.example/alas/wheel'},
        ),
        # every url lacks the packrepo segment: no provide mirrors
        (
            {'cn': {'a': 'https://a.example/simple'}, 'global': 'https://b.example/simple'},
            '',
        ),
        # a malformed source derives nothing instead of stopping the generation
        ('not-a-url', ''),
    ])
    def test_derivation(self, mirrors, expected):
        """The wheel index mirrors are derived from the update source mirrors."""
        assert get_provide_pypi_mirrors(mirrors) == expected

    def test_declared_order_is_kept(self):
        """The derived mirrors keep the group and member order of the source."""
        derived = get_provide_pypi_mirrors({
            'cn': {
                'tsinghua': 'https://tsinghua.example/alas/packrepo',
                'aliyun': 'https://aliyun.example/alas/packrepo',
            },
            'global': {'pypi': 'https://pypi.example/alas/packrepo'},
        })

        assert list(derived) == ['mirror_tsinghua', 'mirror_aliyun', 'mirror_pypi']

    def test_derived_from_the_mirrors(self, fs):
        """Every packrepo mirror of the source derives its sibling wheel index."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(
                name='test',
                mirrors={'cn': {'self': 'https://cn.example/alas/packrepo'},
                         'global': 'https://global.example/alas/packrepo'},
            ),
        )
        gen = build(fs, entry)

        write_entry(gen)

        written = ModEntry(fs.root_dir.path)
        assert written.data.Update.provide_pypi_mirrors == {
            'mirror_self': 'https://cn.example/alas/wheel',
            'mirror_global': 'https://global.example/alas/wheel',
        }
        assert written.provide_pypi_mirrors.urls == {
            'mirror_self': 'https://cn.example/alas/wheel',
            'mirror_global': 'https://global.example/alas/wheel',
        }
        assert written.pypi_record_name_provide == 'test.provide'

    def test_single_url_derives_mirror_default(self, fs):
        """A single update source derives the wheel index named mirror_default."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test', mirrors='https://pack.example/alas/packrepo'),
        )
        gen = build(fs, entry)

        write_entry(gen)

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        assert '  provide_pypi_mirrors:\n    mirror_default: https://pack.example/alas/wheel\n' in text
        assert ModEntry(fs.root_dir.path).provide_pypi_mirrors.urls == {
            'mirror_default': 'https://pack.example/alas/wheel',
        }

    def test_empty_mirrors_writes_empty(self, fs):
        """A mod without an update source declares no provide mirrors."""
        gen = build(fs)

        write_entry(gen)

        text = open(gen.mod_entry_file, encoding='utf-8').read()
        assert "  provide_pypi_mirrors: ''\n" in text
        written = ModEntry(fs.root_dir.path)
        assert written.data.Update.provide_pypi_mirrors == ''
        assert written.provide_pypi_mirrors is None
        assert written.pypi_record_name_provide == ''

    def test_non_packrepo_source_writes_empty(self, fs):
        """A source whose urls have no packrepo segment has no wheel index."""
        entry = ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test', mirrors='https://example.com/alas/simple'),
        )
        gen = build(fs, entry)

        write_entry(gen)

        assert ModEntry(fs.root_dir.path).data.Update.provide_pypi_mirrors == ''

    def test_hand_edit_is_overwritten(self, fs):
        """The generated field is overwritten at every run: a hand edit does not survive."""
        gen = build(fs, ModEntry(
            fs.root_dir.path,
            data=ModEntryModel.build(name='test', mirrors='https://pack.example/alas/packrepo'),
        ))
        write_entry(gen)
        text = open(gen.mod_entry_file, encoding='utf-8').read()
        with open(gen.mod_entry_file, 'w', encoding='utf-8') as file:
            file.write(text.replace('https://pack.example/alas/wheel', 'https://stale.example/wheel'))

        gen = GenModEntry(ModEntry(fs.root_dir.path))
        with logger.mock_capture_writer() as capture:
            assert gen.generate_mod_entry() is True
        assert capture.concat() == f"""\
INFO | Write config {gen.mod_entry_file}
INFO | Write file {gen.mod_entry_file}
"""
        assert 'https://stale.example/wheel' not in open(gen.mod_entry_file, encoding='utf-8').read()
        assert ModEntry(fs.root_dir.path).data.Update.provide_pypi_mirrors == {
            'mirror_default': 'https://pack.example/alas/wheel',
        }
