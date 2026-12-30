"""
Tests for alasio.config_dev.gen.gen_collection_git.
"""
import fnmatch
import re

import pytest

from alasio.config.entry.mod_entry import ModEntry
from alasio.config_dev.gen.gen_collection_git import (
    BEGIN_LINE, END_LINE, GITATTRIBUTES_BODY, GITIGNORE_BODY, IMAGE_EXTENSIONS, GenCollectionGit, merge, render
)
from alasio.ext.path.atomic import atomic_read_text
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import GitAddSpy, make_entry

IGNORE_PATTERNS = [re.compile(fnmatch.translate(line)) for line in GITIGNORE_BODY.splitlines()]


@pytest.fixture
def generator(fs):
    """
    GenCollectionGit of a test mod that has a collection folder

    Returns:
        GenCollectionGit: Generator under test
    """
    gen = GenCollectionGit(make_entry(fs))
    fs.create_dir(gen.collection_folder)
    return gen


class TestBodies:
    """The generated lines of the two rule files."""

    def test_gitignore_lists_every_extension(self):
        """One pattern per image extension, each covering both cases"""
        lines = GITIGNORE_BODY.splitlines()
        assert len(lines) == len(IMAGE_EXTENSIONS)
        assert GITIGNORE_BODY.endswith('\n')
        for extension, line in zip(IMAGE_EXTENSIONS, lines):
            expected = '*.' + ''.join(f'[{char}{char.upper()}]' for char in extension)
            assert line == expected

    @pytest.mark.parametrize(
        'name',
        [
            'a.webp', 'a.WEBP', 'a.Webp', 'A.png', 'a.PNG', 'a.jpg', 'a.JPEG', 'a.gif',
            'a.BMP', 'a.tif', 'a.TIFF', 'map/a.webp',
        ],
    )
    def test_gitignore_ignores_images_in_any_case(self, name):
        """An image file of any case is ignored by a pattern of the block"""
        assert any(pattern.match(name) for pattern in IGNORE_PATTERNS)

    @pytest.mark.parametrize(
        'name',
        ['manifest.tsv', '.gitignore', '.gitattributes', 'a.txt', 'a.webp.bak', 'a.web', 'map/manifest.tsv'],
    )
    def test_gitignore_keeps_other_files(self, name):
        """The manifests and every other file are not matched by the block"""
        assert not any(pattern.match(name) for pattern in IGNORE_PATTERNS)

    def test_gitattributes_merges_manifests(self):
        """The manifest attribute merges without conflicts and uses LF endings"""
        assert GITATTRIBUTES_BODY == 'manifest.tsv merge=union text eol=lf\n'


class TestRender:
    """Tests for render()."""

    def test_render_block(self):
        """The body is wrapped with the marker lines and LF terminated"""
        assert render('a\nb\n') == f'{BEGIN_LINE}\na\nb\n{END_LINE}\n'


class TestMerge:
    """Tests for merge()."""

    def test_merge_missing_file(self):
        """A missing file gets the generated block only"""
        assert merge(None, 'a\n') == f'{BEGIN_LINE}\na\n{END_LINE}\n'

    def test_merge_empty_file(self):
        """An empty file gets the generated block only"""
        assert merge('', 'a\n') == f'{BEGIN_LINE}\na\n{END_LINE}\n'

    def test_merge_without_block(self):
        """A file without a block keeps its rules below the block on top"""
        text = '*.log\n!keep.log\n'
        assert merge(text, 'a\n') == f'{BEGIN_LINE}\na\n{END_LINE}\n\n{text}'

    def test_merge_replaces_block(self):
        """An existing block is replaced in place, the rules around it are kept"""
        text = (
            '# my rules\n'
            f'{BEGIN_LINE}\n'
            'old\n'
            f'{END_LINE}\n'
            '*.log\n'
        )
        assert merge(text, 'a\n') == (
            '# my rules\n'
            f'{BEGIN_LINE}\n'
            'a\n'
            f'{END_LINE}\n'
            '*.log\n'
        )

    def test_merge_is_idempotent(self):
        """Merging the same body again returns the same text"""
        merged = merge('*.log\n', 'a\n')
        assert merge(merged, 'a\n') == merged

    def test_merge_crlf_markers(self):
        """Markers of a file with CRLF endings are found"""
        text = f'{BEGIN_LINE}\r\nold\r\n{END_LINE}\r\n*.log\r\n'
        assert merge(text, 'a\n') == f'{BEGIN_LINE}\na\n{END_LINE}\n*.log\r\n'

    @pytest.mark.parametrize(
        'text',
        [
            f'{BEGIN_LINE}\nold\n',
            f'old\n{END_LINE}\n',
            f'{BEGIN_LINE}\nold\n{END_LINE}\n{BEGIN_LINE}\nold\n{END_LINE}\n',
            f'{END_LINE}\nold\n{BEGIN_LINE}\n',
        ],
        ids=['begin_only', 'end_only', 'duplicated_block', 'reversed_markers'],
    )
    def test_merge_broken_markers(self, text):
        """A broken block is reported and the file is left as it is"""
        with logger.mock_capture_writer() as capture:
            merged = merge(text, 'a\n')

        assert merged is None
        assert capture.concat() == f"""\
ERROR | Broken generated block of the collection git rules, expected one "{BEGIN_LINE}" followed by one "{END_LINE}", the file is left as it is
"""

    def test_merge_broken_markers_names_the_file(self):
        """The path given to merge() is named in the error report"""
        with logger.mock_capture_writer() as capture:
            merged = merge(f'{BEGIN_LINE}\nold\n', 'a\n', file='collection/.gitignore')

        assert merged is None
        assert capture.concat() == f"""\
ERROR | Broken generated block of the collection git rules in "collection/.gitignore", expected one "{BEGIN_LINE}" followed by one "{END_LINE}", the file is left as it is
"""


class TestGenerateCollectionGit:
    """Tests for writing the git rules of the collection folder."""

    def test_writes_missing_rules(self, generator):
        """Both rule files are written with the generated block and staged"""
        gitadd = GitAddSpy()
        gitignore = generator.collection_folder.joinpath('.gitignore')
        attributes = generator.collection_folder.joinpath('.gitattributes')

        with logger.mock_capture_writer() as capture:
            written = generator.generate_collection_git(gitadd=gitadd)

        assert written is True
        assert atomic_read_text(gitignore) == f'{BEGIN_LINE}\n{GITIGNORE_BODY}{END_LINE}\n'
        assert atomic_read_text(attributes) == f'{BEGIN_LINE}\n{GITATTRIBUTES_BODY}{END_LINE}\n'
        assert capture.concat() == f"""\
INFO | Write file {gitignore}
INFO | Write file {attributes}
"""
        assert gitadd.files == [str(gitignore), str(attributes)]

    def test_second_run_writes_nothing(self, generator):
        """A second generation over the written rules touches no file"""
        with logger.mock_capture_writer():
            assert generator.generate_collection_git() is True
        gitadd = GitAddSpy()

        with logger.mock_capture_writer() as capture:
            written = generator.generate_collection_git(gitadd=gitadd)

        assert written is False
        assert capture.concat() == ''
        assert gitadd.files == []

    def test_missing_collection_folder_is_not_created(self, fs):
        """A mod without a collection folder gets no rule files"""
        gen = GenCollectionGit(make_entry(fs))
        assert not gen.collection_folder.isdir()

        with logger.mock_capture_writer() as capture:
            written = gen.generate_collection_git()

        assert written is False
        assert not gen.collection_folder.exists()
        assert capture.concat() == ''

    def test_keeps_custom_rules(self, fs, generator):
        """Rules a mod added outside of the block are kept"""
        gitignore = generator.collection_folder.joinpath('.gitignore')
        fs.create_file(gitignore, contents='*.log\n!keep.log\n')

        with logger.mock_capture_writer():
            generator.generate_collection_git()

        assert atomic_read_text(gitignore) == merge('*.log\n!keep.log\n', GITIGNORE_BODY)

    def test_replaces_the_generated_block(self, fs, generator):
        """A stale block is replaced in place, the rules below stay"""
        gitignore = generator.collection_folder.joinpath('.gitignore')
        fs.create_file(gitignore, contents=merge('*.log\n', '*.old\n'))

        with logger.mock_capture_writer():
            generator.generate_collection_git()

        assert atomic_read_text(gitignore) == merge('*.log\n', GITIGNORE_BODY)

    def test_broken_markers_leave_the_file(self, fs, generator):
        """A file with broken block markers is reported and left as it is"""
        gitignore = generator.collection_folder.joinpath('.gitignore')
        attributes = generator.collection_folder.joinpath('.gitattributes')
        content = f'{BEGIN_LINE}\n*.log\n'
        fs.create_file(gitignore, contents=content)

        with logger.mock_capture_writer() as capture:
            written = generator.generate_collection_git()

        # the other rule file is still written, the broken one is left as it is
        assert written is True
        assert atomic_read_text(gitignore) == content
        assert capture.concat() == f"""\
ERROR | Broken generated block of the collection git rules in "{gitignore}", expected one "{BEGIN_LINE}" followed by one "{END_LINE}", the file is left as it is
INFO | Write file {attributes}
"""

    def test_not_utf8_rule_file_is_skipped(self, fs, generator):
        """A rule file of another encoding is reported and left as it is"""
        gitignore = generator.collection_folder.joinpath('.gitignore')
        attributes = generator.collection_folder.joinpath('.gitattributes')
        fs.create_file(gitignore, contents=b'\xff\xfe')

        with logger.mock_capture_writer() as capture:
            written = generator.generate_collection_git()

        assert written is True
        assert capture.concat() == f"""\
WARNING | Skip {gitignore}, not a UTF-8 text
INFO | Write file {attributes}
"""

    def test_library_is_skipped(self, fs):
        """The library is not a mod and has no collection folder"""
        gen = GenCollectionGit(ModEntry.alasio)

        with logger.mock_capture_writer() as capture:
            written = gen.generate_collection_git()

        assert written is False
        assert capture.concat() == ''
