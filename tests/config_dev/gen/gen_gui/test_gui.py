"""
Tests of the generator of the GUI entry of a mod
(GenGui.generate_gui_file).

The entry of a mod is ``{root}/gui.py``, the same file every mod ships: it
starts the supervisor of the library. The generator writes the content of the
template into the existing file, and leaves a mod without the file alone.
"""
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.config_dev.gen import gen_gui
from alasio.config_dev.gen.gen_gui import GenGui
from alasio.config_dev.gen_index import IndexGenerator
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_text
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import GitAddSpy, fake_root, make_entry

TEMPLATE = """\
# test template
print('hello')
"""


def build(fs, template=TEMPLATE):
    """
    Build a GenGui over the mod root of the fake filesystem.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture
        template (str): Content of the template of the generator

    Returns:
        GenGui:
    """
    entry = ModEntry(fs.root_dir.path, data=ModEntryModel.build(name='test'))
    fs.create_file(gen_gui.GUI_TEMPLATE_FILE, contents=template)
    return GenGui(entry)


class TestGenerateGuiFile:
    """The gui.py of an existing mod follows the template."""

    def test_file_is_the_gui_entry_of_the_mod_root(self, fs):
        """The entry is updated at the root of the mod, not under config."""
        gen = build(fs)

        assert gen.gui_file == PathStr.new(fs.root_dir.path).joinpath('gui.py')

    def test_written_when_the_entry_exists(self, fs):
        """An existing gui.py is replaced by the content of the template."""
        gen = build(fs)
        fs.create_file(gen.gui_file, contents='old\n')

        with logger.mock_capture_writer() as capture:
            assert gen.generate_gui_file() is True
        assert capture.concat() == f'INFO | Write file {gen.gui_file}\n'
        assert gen.gui_file.atomic_read_text() == TEMPLATE

    def test_skipped_without_the_entry(self, fs):
        """A mod without gui.py gets no entry created."""
        gen = build(fs)

        assert gen.generate_gui_file() is False
        assert not gen.gui_file.exists()

    def test_second_run_writes_nothing(self, fs):
        """The generator is idempotent: the file is written once."""
        gen = build(fs)
        fs.create_file(gen.gui_file, contents='old\n')

        with logger.mock_capture_writer() as capture:
            assert gen.generate_gui_file() is True
        assert capture.concat() == f'INFO | Write file {gen.gui_file}\n'
        assert gen.generate_gui_file() is False

    def test_crlf_entry_is_the_same_content(self, fs):
        """A CRLF checkout of the template is not rewritten."""
        gen = build(fs)
        fs.create_file(gen.gui_file, contents=TEMPLATE.replace('\n', '\r\n'))

        assert gen.generate_gui_file() is False

    def test_logs_the_write(self, fs):
        """A write is reported, a skipped one is silent."""
        gen = build(fs)
        fs.create_file(gen.gui_file, contents='old\n')

        with logger.mock_capture_writer() as capture:
            gen.generate_gui_file()
        assert capture.fd.any_contains('Write file')

        with logger.mock_capture_writer() as capture:
            gen.generate_gui_file()
        assert not capture.fd.any_contains('Write file')

    def test_gitadd(self, fs):
        """A changed file is staged, an unchanged one is not."""
        gen = build(fs)
        fs.create_file(gen.gui_file, contents='old\n')
        gitadd = GitAddSpy()

        with logger.mock_capture_writer() as capture:
            assert gen.generate_gui_file(gitadd=gitadd) is True
        assert capture.concat() == f'INFO | Write file {gen.gui_file}\n'
        assert gitadd.files == [str(gen.gui_file)]

        assert gen.generate_gui_file(gitadd=gitadd) is False
        assert gitadd.files == [str(gen.gui_file)]


class TestIndexGeneratorGui:
    """IndexGenerator generates the GUI entry with the other files."""

    def test_updates_the_gui_entry(self, fs):
        gen = IndexGenerator(make_entry(fs))
        fs.create_file(gen_gui.GUI_TEMPLATE_FILE, contents=TEMPLATE)
        fs.create_file(gen.gui_file, contents='old\n')

        with logger.mock_capture_writer() as capture:
            gen._generate()
        root = fake_root(fs)
        assert capture.concat() == f"""\
WARNING | ConfigGen path_config not exist: {root}module/config
INFO | Write file {root}module/config/_index/task.index.json
WARNING | No navigation configs found for config_generated.py
INFO | Write config {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.yaml
INFO | Write file {root}module/config/_index/mod_entry.py
INFO | Write file {root}gui.py
WARNING | Scheduler task not overridden by task entry: GotoMain, RestartDevice, RestartGame, StopDevice, StopGame
Scheduler task must be overridden by the MOD, either by an @alasio_task() entry, or by a method with the task name, otherwise the scheduler raises NotImplementedError when running the task
INFO | Write file {root}module/config/_index/task_entry.py
"""

        assert gen.gui_file.atomic_read_text() == TEMPLATE


class TestGuiTemplate:
    """The shipped template is the GUI entry of the library checkout."""

    def test_template_is_shipped_in_the_package(self):
        """The template lives under the package so the wheel carries it."""
        template = PathStr.new(gen_gui.GUI_TEMPLATE_FILE)
        assert template.name == 'gui.py'
        assert 'alasio' in template.subpath(env.ALASIO_ROOT).split('/')

    def test_template_matches_the_gui_entry(self):
        """The gui.py of the library checkout holds the template."""
        template = atomic_read_text(gen_gui.GUI_TEMPLATE_FILE)
        gui = atomic_read_text(env.ALASIO_ROOT.joinpath('gui.py'))
        assert gui == template
