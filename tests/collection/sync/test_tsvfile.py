"""
Tests for alasio.collection.sync.tsvfile.
"""
import os

import pytest

from alasio.collection.sync.tsvfile import ImageStat, ManifestError, TsvFile
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_read_text, is_tmp_file
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

SHA1_A = 'a' * 40
SHA1_B = 'b' * 40
SHA1_C = 'c' * 40
SHA1_D = 'd' * 40
MANIFEST = PathStr('manifest.tsv')


@pytest.fixture
def root(fs):
    """
    The collection folder of a test on the in-memory filesystem

    Returns:
        PathStr: Absolute path of the collection root
    """
    path = PathStr.new(fs.root_dir.path).joinpath('collection')
    fs.create_dir(path)
    return path


def stat(file, sha1=SHA1_A, size=10):
    """
    Build an ImageStat for the tests

    Args:
        file (str): File name of the row
        sha1 (str): File content sha1
        size (int): File size in bytes

    Returns:
        ImageStat: The row metadata
    """
    return ImageStat(sha1=sha1, size=size, file=file)


class TestConstructor:
    """Tests for TsvFile path resolution and initial state"""

    def test_file(self, root):
        """A new object keeps the absolute file and has no rows"""
        file = root.joinpath('combat/manifest.tsv')
        tsv = TsvFile(file)
        assert tsv.file is file
        assert tsv.rows == {}


class TestReadText:
    """Tests for TsvFile.read_text()"""

    def test_read_text_valid_rows(self, root):
        """Valid TSV text is loaded keyed by file name"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_B}\t20\tb.png\n'
            f'{SHA1_A}\t10\ta.png\n'
        )

        with logger.mock_capture_writer() as capture:
            tsv.read_text(content)

        assert capture.concat() == ''
        assert tsv.rows == {
            'b.png': stat('b.png', SHA1_B, 20),
            'a.png': stat('a.png', SHA1_A, 10),
        }

    def test_read_text_replaces_rows(self, root):
        """Parsing text replaces the rows previously held in memory"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('old.png', stat('old.png'))

        tsv.read_text(f'{SHA1_A}\t10\ta.png\n')

        assert tsv.rows == {'a.png': stat('a.png')}

    def test_read_text_invalid_lines(self, root):
        """Invalid and duplicate lines are warned and dropped"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\ta.png\n'
            f'bad line\n'
            f'{SHA1_B}\t20\ta.png\n'
        )

        with logger.mock_capture_writer() as capture:
            tsv.read_text(content)

        assert tsv.rows == {'a.png': stat('a.png')}
        assert capture.concat() == f"""\
WARNING | Invalid line 2 in "{tsv.file}": expected 3 tab-separated columns, got 1: 'bad line'
WARNING | Duplicate file "a.png" at line 3 in "{tsv.file}", row discarded
"""

    def test_read_text_duplicate_file_by_case(self, root):
        """A row differing only by case from a previous row is warned and dropped"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\tA.webp\n'
            f'{SHA1_B}\t20\ta.webp\n'
        )

        with logger.mock_capture_writer() as capture:
            tsv.read_text(content)

        assert tsv.rows == {'A.webp': stat('A.webp')}
        assert capture.concat() == f"""\
WARNING | Duplicate file "a.webp", differs only by case from "A.webp" at line 2 in "{tsv.file}", row discarded
"""


class TestStrictReadText:
    """Tests for TsvFile.read_text() in strict mode"""

    def test_strict_valid_rows(self, root):
        """Valid WebP rows are loaded without warnings"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_B}\t20\tb.webp\n'
            f'{SHA1_A}\t10\ta.webp\n'
        )

        with logger.mock_capture_writer() as capture:
            tsv.read_text(content, strict=True)

        assert capture.concat() == ''
        assert tsv.rows == {
            'b.webp': stat('b.webp', SHA1_B, 20),
            'a.webp': stat('a.webp', SHA1_A, 10),
        }

    def test_strict_blank_lines(self, root):
        """Blank lines are skipped in strict mode too"""
        tsv = TsvFile(root.joinpath(MANIFEST))

        tsv.read_text(f'\n{SHA1_A}\t10\ta.webp\n\n', strict=True)

        assert tsv.rows == {'a.webp': stat('a.webp', SHA1_A, 10)}

    @pytest.mark.parametrize('name', ['a.WEBP', 'a.Webp', 'a.WEBp'])
    def test_strict_uppercase_extension(self, root, name):
        """A file name without the lowercase `.webp` suffix is refused"""
        tsv = TsvFile(root.joinpath(MANIFEST))

        with pytest.raises(ManifestError) as e:
            tsv.read_text(f'{SHA1_A}\t10\t{name}\n', strict=True)

        assert e.value.line == 1
        assert e.value.reason == f'file extension must be ".webp", got "{name}"'
        assert tsv.rows == {}

    def test_lenient_keeps_uppercase_extension(self, root):
        """A lenient reader keeps a `.WEBP` row without a warning"""
        tsv = TsvFile(root.joinpath(MANIFEST))

        with logger.mock_capture_writer() as capture:
            tsv.read_text(f'{SHA1_A}\t10\ta.WEBP\n')

        assert capture.concat() == ''
        assert tsv.rows == {'a.WEBP': stat('a.WEBP')}

    def test_lenient_keeps_other_extension(self, root):
        """A lenient reader keeps a row of another extension without a warning"""
        tsv = TsvFile(root.joinpath(MANIFEST))

        with logger.mock_capture_writer() as capture:
            tsv.read_text(f'{SHA1_A}\t10\ta.png\n')

        assert capture.concat() == ''
        assert tsv.rows == {'a.png': stat('a.png')}

    @pytest.mark.parametrize(
        'line, reason',
        [
            (
                f'{SHA1_A}\t10',
                'expected 3 tab-separated columns, got 2',
            ),
            (
                f'{SHA1_A}\t10\ta.webp\textra',
                'expected 3 tab-separated columns, got 4',
            ),
            (
                f'{"g" * 40}\t10\ta.webp',
                "Expected `str` matching regex '^[0-9a-f]{40}$' - at `$.sha1`",
            ),
            (
                f'{SHA1_A.upper()}\t10\ta.webp',
                "Expected `str` matching regex '^[0-9a-f]{40}$' - at `$.sha1`",
            ),
            (
                f'{SHA1_A}\t-1\ta.webp',
                'Expected `int` >= 0 - at `$.size`',
            ),
            (
                f'{SHA1_A}\t10\t',
                'Filename cannot be empty',
            ),
            (
                f'{SHA1_A}\t10\tdir/a.webp',
                'Filename should not contain character: "/"',
            ),
            (
                f'{SHA1_A}\t10\tCON',
                'Filename cannot be reserved system name: CON',
            ),
            (
                f'{SHA1_A}\t10\ta.',
                'Filename cannot end with a <dot>',
            ),
            (
                f'{SHA1_A}\t10\ta.png',
                'file extension must be ".webp", got "a.png"',
            ),
            (
                f'{SHA1_A}\t10\ta',
                'file extension must be ".webp", got "a"',
            ),
        ],
        ids=[
            'missing_column', 'extra_column', 'bad_sha1', 'uppercase_sha1', 'negative_size',
            'empty_name', 'subdirectory', 'reserved_name', 'trailing_dot', 'png_extension',
            'no_extension',
        ],
    )
    def test_strict_invalid_line(self, root, line, reason):
        """An invalid line raises ManifestError with the file, the line number and the reason"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        previous = stat('old.webp')
        tsv.set_file('old.webp', previous)
        content = (
            f'{SHA1_C}\t30\tc.webp\n'
            f'{line}\n'
            f'{SHA1_B}\t20\tb.webp\n'
        )

        with logger.mock_capture_writer() as capture:
            with pytest.raises(ManifestError) as e:
                tsv.read_text(content, strict=True)

        assert e.value.file == tsv.file
        assert e.value.line == 2
        assert e.value.reason == reason
        assert str(e.value) == f'Invalid line 2 in "{tsv.file}": {reason}'
        # the rows in memory are left as they were
        assert tsv.rows == {'old.webp': previous}
        assert capture.concat() == ''

    def test_strict_duplicate_file(self, root):
        """A duplicated file name raises ManifestError instead of keeping the first row"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\ta.webp\n'
            f'{SHA1_B}\t20\ta.webp\n'
        )

        with pytest.raises(ManifestError) as e:
            tsv.read_text(content, strict=True)

        assert e.value.line == 2
        assert e.value.reason == 'Duplicate file "a.webp"'
        assert str(e.value) == f'Invalid line 2 in "{tsv.file}": Duplicate file "a.webp"'
        assert tsv.rows == {}

    def test_strict_duplicate_file_by_case(self, root):
        """Two rows naming the same file with a different case raise ManifestError"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\tA.webp\n'
            f'{SHA1_B}\t20\ta.webp\n'
        )

        with pytest.raises(ManifestError) as e:
            tsv.read_text(content, strict=True)

        assert e.value.line == 2
        assert e.value.reason == 'Duplicate file "a.webp", differs only by case from "A.webp"'
        assert tsv.rows == {}


class TestRead:
    """Tests for TsvFile.read()"""

    def test_read_valid_rows(self, fs, root):
        """Valid rows are loaded keyed by file name"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_B}\t20\tb.png\n'
            f'{SHA1_A}\t10\ta.png\n'
        )
        fs.create_file(tsv.file, contents=content)

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {
            'b.png': stat('b.png', SHA1_B, 20),
            'a.png': stat('a.png', SHA1_A, 10),
        }
        assert list(tsv.rows) == ['b.png', 'a.png']

    def test_read_replaces_rows(self, fs, root):
        """Reading again replaces the rows changed in memory"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'{SHA1_A}\t10\ta.png\n')
        tsv.read()
        tsv.set_file('b.png', stat('b.png', SHA1_B, 20))

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {'a.png': stat('a.png')}

    def test_read_missing_file(self, root):
        """A missing TSV file leaves an empty rows dict"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('old.png', stat('old.png'))

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {}

    def test_read_empty_file(self, fs, root):
        """An empty TSV file leaves an empty rows dict without warnings"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents='')

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {}

    def test_read_blank_lines(self, fs, root):
        """Blank lines are ignored without warnings"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'\n\n{SHA1_A}\t10\ta.png\n\n')

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {'a.png': stat('a.png')}

    def test_read_crlf(self, fs, root):
        """CRLF input is read line by line"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'{SHA1_A}\t10\ta.png\r\n{SHA1_B}\t20\tb.png\r\n')

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert capture.concat() == ''
        assert tsv.rows == {
            'a.png': stat('a.png'),
            'b.png': stat('b.png', SHA1_B, 20),
        }

    def test_read_non_utf8(self, fs, root):
        """A file that is not valid UTF-8 is an error"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=b'\xff\xfe')

        with pytest.raises(UnicodeDecodeError):
            tsv.read()

    @pytest.mark.parametrize(
        'line',
        [
            f'{SHA1_A}\t10',
            f'{SHA1_A}\t10\ta.png\textra',
            f'{SHA1_A} 10 a.png',
            '\t',
        ],
        ids=['missing_column', 'extra_column', 'spaces', 'empty_columns'],
    )
    def test_invalid_column_count(self, fs, root, line):
        """A line without three tab-separated columns is warned and dropped"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'{line}\n{SHA1_B}\t20\tb.png\n')

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert tsv.rows == {'b.png': stat('b.png', SHA1_B, 20)}
        assert capture.concat() == f"""\
WARNING | Invalid line 1 in "{tsv.file}": expected 3 tab-separated columns, got {len(line.split(chr(9)))}: {line!r}
"""

    @pytest.mark.parametrize(
        'line, error',
        [
            (
                f'{"g" * 40}\t10\ta.png',
                "Expected `str` matching regex '^[0-9a-f]{40}$' - at `$.sha1`",
            ),
            (
                f'{SHA1_A.upper()}\t10\ta.png',
                "Expected `str` matching regex '^[0-9a-f]{40}$' - at `$.sha1`",
            ),
            (
                f'{SHA1_A}\t-1\ta.png',
                'Expected `int` >= 0 - at `$.size`',
            ),
            (
                f'{SHA1_A}\tabc\ta.png',
                'Expected `int`, got `str` - at `$.size`',
            ),
            (
                f'{SHA1_A}\t10\t',
                'Filename cannot be empty',
            ),
            (
                f'{SHA1_A}\t10\tdir/a.png',
                'Filename should not contain character: "/"',
            ),
            (
                f'{SHA1_A}\t10\tCON',
                'Filename cannot be reserved system name: CON',
            ),
            (
                f'{SHA1_A}\t10\ta.',
                'Filename cannot end with a <dot>',
            ),
        ],
        ids=[
            'bad_sha1', 'uppercase_sha1', 'negative_size', 'bad_size', 'empty_name',
            'subdirectory', 'reserved_name', 'trailing_dot',
        ],
    )
    def test_invalid_fields(self, fs, root, line, error):
        """Lines failing the msgspec constraints or filename validation are warned and dropped"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'{line}\n{SHA1_B}\t20\tb.png\n')

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert tsv.rows == {'b.png': stat('b.png', SHA1_B, 20)}
        assert capture.concat() == f"""\
WARNING | Invalid line 1 in "{tsv.file}": {error}: {line!r}
"""

    def test_duplicate_file_keeps_first(self, fs, root):
        """A duplicated file name is warned and the later row is dropped"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\ta.png\n'
            f'{SHA1_B}\t20\ta.png\n'
            f'{SHA1_C}\t30\tc.png\n'
        )
        fs.create_file(tsv.file, contents=content)

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert tsv.rows == {
            'a.png': stat('a.png'),
            'c.png': stat('c.png', SHA1_C, 30),
        }
        assert capture.concat() == f"""\
WARNING | Duplicate file "a.png" at line 2 in "{tsv.file}", row discarded
"""

    def test_multiple_invalid_lines(self, fs, root):
        """Invalid lines are reported in file order while valid lines are kept"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = (
            f'{SHA1_A}\t10\ta.png\n'
            f'bad line\n'
            f'{"g" * 40}\t20\tb.png\n'
            f'{SHA1_C}\t30\tc.png\n'
            f'{SHA1_D}\t40\tc.png\n'
        )
        fs.create_file(tsv.file, contents=content)

        with logger.mock_capture_writer() as capture:
            tsv.read()

        assert tsv.rows == {
            'a.png': stat('a.png'),
            'c.png': stat('c.png', SHA1_C, 30),
        }
        assert capture.concat() == f"""\
WARNING | Invalid line 2 in "{tsv.file}": expected 3 tab-separated columns, got 1: 'bad line'
WARNING | Invalid line 3 in "{tsv.file}": Expected `str` matching regex '^[0-9a-f]{{40}}$' - at `$.sha1`: '{"g" * 40}\\t20\\tb.png'
WARNING | Duplicate file "c.png" at line 5 in "{tsv.file}", row discarded
"""


class TestStrictRead:
    """Tests for TsvFile.read() in strict mode"""

    def test_read_strict_valid_rows(self, fs, root):
        """Valid rows are loaded from the file without warnings"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'{SHA1_A}\t10\ta.webp\n')

        with logger.mock_capture_writer() as capture:
            tsv.read(strict=True)

        assert capture.concat() == ''
        assert tsv.rows == {'a.webp': stat('a.webp')}

    def test_read_strict_invalid_line(self, fs, root):
        """strict is passed through to read_text(), a broken file raises"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        fs.create_file(tsv.file, contents=f'bad line\n{SHA1_A}\t10\ta.webp\n')

        with pytest.raises(ManifestError) as e:
            tsv.read(strict=True)

        assert e.value.line == 1
        assert e.value.reason == 'expected 3 tab-separated columns, got 1'

    def test_read_strict_missing_file(self, root):
        """A missing file has no manifest to refuse, strict read gives empty rows"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('old.webp', stat('old.webp'))

        tsv.read(strict=True)

        assert tsv.rows == {}


class TestWrite:
    """Tests for TsvFile.write()"""

    def test_write_sorted_without_header(self, root):
        """Rows are written sorted by file name, first line is content and lines end with LF"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('b.png', stat('b.png', SHA1_B, 20))
        tsv.set_file('a.png', stat('a.png', SHA1_A, 10))
        tsv.set_file('C.png', stat('C.png', SHA1_C, 30))

        tsv.write()

        assert atomic_read_bytes(tsv.file) == (
            f'{SHA1_C}\t30\tC.png\n'
            f'{SHA1_A}\t10\ta.png\n'
            f'{SHA1_B}\t20\tb.png\n'
        ).encode('utf-8')
        assert sorted(os.listdir(root)) == ['manifest.tsv']
        assert not any(is_tmp_file(name) for name in os.listdir(root))

    def test_write_empty_rows(self, root):
        """An empty rows dict writes an empty file"""
        tsv = TsvFile(root.joinpath(MANIFEST))

        tsv.write()

        assert atomic_read_bytes(tsv.file) == b''
        assert sorted(os.listdir(root)) == ['manifest.tsv']

    def test_write_creates_parent_directory(self, root):
        """Writing creates the directory of the TSV file when missing"""
        tsv = TsvFile(root.joinpath('sub/manifest.tsv'))
        tsv.set_file('a.png', stat('a.png'))

        tsv.write()

        assert atomic_read_text(tsv.file) == f'{SHA1_A}\t10\ta.png\n'

    def test_write_utf8(self, root):
        """File names are written as UTF-8"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('技能.png', stat('技能.png'))

        tsv.write()

        assert atomic_read_bytes(tsv.file) == f'{SHA1_A}\t10\t技能.png\n'.encode('utf-8')

    def test_round_trip(self, root):
        """Reading a written file restores the same rows"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        rows = {
            'b.png': stat('b.png', SHA1_B, 20),
            '技能.png': stat('技能.png', SHA1_C, 30),
            'a.png': stat('a.png', SHA1_A, 10),
        }
        for name, value in rows.items():
            tsv.set_file(name, value)
        tsv.write()

        loaded = TsvFile(root.joinpath(MANIFEST))
        with logger.mock_capture_writer() as capture:
            loaded.read()

        assert capture.concat() == ''
        assert loaded.rows == rows


class TestRows:
    """Tests for TsvFile.set_file() and TsvFile.del_file()"""

    def test_set_file_adds_and_replaces_in_memory(self, root):
        """set_file adds a new row and replaces an existing row without writing the file"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        first = stat('a.png')
        tsv.set_file('a.png', first)

        assert tsv.rows == {'a.png': first}
        assert tsv.rows['a.png'] is first
        assert os.path.exists(tsv.file) is False

        second = stat('a.png', SHA1_B, 20)
        tsv.set_file('a.png', second)

        assert tsv.rows == {'a.png': second}
        assert tsv.rows['a.png'] is second
        assert len(tsv.rows) == 1
        assert os.path.exists(tsv.file) is False

    @pytest.mark.parametrize(
        'file, error',
        [
            ('', 'Filename cannot be empty'),
            ('dir/a.png', 'Filename should not contain character: "/"'),
            ('dir\\a.png', 'Filename should not contain character: "\\"'),
            ('a\tb.png', 'Filename should not contain control character (ASCII: 9)'),
            ('a\nb.png', 'Filename should not contain control character (ASCII: 10)'),
            ('CON', 'Filename cannot be reserved system name: CON'),
            ('a.', 'Filename cannot end with a <dot>'),
            (None, 'Filename should be a string'),
        ],
        ids=[
            'empty', 'slash', 'backslash', 'tab', 'newline', 'reserved', 'trailing_dot', 'none',
        ],
    )
    def test_set_file_invalid_name(self, root, file, error):
        """set_file validates the file name with validate_filename and keeps rows unchanged"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        existing = stat('a.png')
        tsv.set_file('a.png', existing)

        with pytest.raises(ValueError) as e:
            tsv.set_file(file, stat('b.png', SHA1_B, 20))

        assert str(e.value) == error
        assert tsv.rows == {'a.png': existing}

    def test_del_file_in_memory(self, root):
        """del_file removes a row and returns it without writing the file"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        first = stat('a.png')
        tsv.set_file('a.png', first)
        tsv.set_file('b.png', stat('b.png', SHA1_B, 20))

        removed = tsv.del_file('a.png')

        assert removed is first
        assert tsv.rows == {'b.png': stat('b.png', SHA1_B, 20)}
        assert os.path.exists(tsv.file) is False

    def test_del_file_missing(self, root):
        """Deleting a missing file name is a no-op and returns None"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        tsv.set_file('a.png', stat('a.png'))

        removed = tsv.del_file('b.png')

        assert removed is None
        assert tsv.rows == {'a.png': stat('a.png')}

    def test_set_and_del_file_do_not_modify_disk(self, fs, root):
        """In-memory changes leave an existing TSV file untouched until write()"""
        tsv = TsvFile(root.joinpath(MANIFEST))
        content = f'{SHA1_A}\t10\ta.png\n'
        fs.create_file(tsv.file, contents=content)

        tsv.set_file('b.png', stat('b.png', SHA1_B, 20))
        tsv.del_file('a.png')

        assert atomic_read_text(tsv.file) == content
