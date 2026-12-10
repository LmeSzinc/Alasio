import msgspec
import pytest

from alasio.codegen.markdown.table import MarkdownTable
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

# The file of the fake filesystem the cases use, as the logger names it
PATH = '/table.md'


def make_table(fs, content, model, title=''):
    """
    Create the file of a case and open its table, without reading it.

    Args:
        fs (FakeFilesystem): The fake filesystem
        content (str): Content of the file
        model (type[msgspec.Struct]): Model class for table rows
        title (str): Heading title to locate the table. Defaults to ''

    Returns:
        MarkdownTable: The table, not read yet
    """
    fs.create_file(PATH, contents=content)
    return MarkdownTable(PATH, title, model)


def read_table(fs, content, model, title=''):
    """
    Create the file of a case and read its table.

    Args:
        fs (FakeFilesystem): The fake filesystem
        content (str): Content of the file
        model (type[msgspec.Struct]): Model class for table rows
        title (str): Heading title to locate the table. Defaults to ''

    Returns:
        MarkdownTable: The table that was read
    """
    return make_table(fs, content, model, title).read()


def read_file():
    """
    Returns:
        str: The content of the file of the case
    """
    with open(PATH, encoding='utf-8') as f:
        return f.read()


class Person(msgspec.Struct):
    """Simple model for table rows."""
    name: str
    age: int


class OptionalFields(msgspec.Struct):
    """Model with a defaulted field."""
    name: str
    value: int = 0


# -- Read tests ---------------------------------------------------------------


class TestMarkdownTableRead:

    def test_read_first_table(self, fs):
        """Read the first table in the document."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
| Bob | 25 |
"""
        table = read_table(fs, content, Person)

        assert table.headers == ["name", "age"]
        assert len(table.rows) == 2
        assert table.rows[0].name == "Alice"
        assert table.rows[0].age == 30
        assert table.rows[1].name == "Bob"
        assert table.rows[1].age == 25

    def test_read_table_after_title(self, fs):
        """Read the first table after a specific heading."""
        content = """\
# Section A

| name | age |
|------|-----|
| Alice | 30 |

# Section B

| name | age |
|------|-----|
| Bob | 25 |
"""
        table = read_table(fs, content, Person, "Section B")

        assert len(table.rows) == 1
        assert table.rows[0].name == "Bob"

    def test_read_with_heading_levels(self, fs):
        """Title matching works with different heading levels."""
        content = """\
# Config

| name | age |
|------|-----|
| Alice | 30 |

## Other
"""
        table = read_table(fs, content, Person, "Config")

        assert table.rows[0].name == "Alice"

    def test_read_empty_table(self, fs):
        """Read a table with header but no data rows."""
        content = """\
| name | age |
|------|-----|
"""
        table = read_table(fs, content, Person)

        assert table.headers == ["name", "age"]
        assert table.rows == []

    def test_read_with_unicode(self, fs):
        """Read a table with Unicode content."""

        class Item(msgspec.Struct):
            name: str
            description: str

        content = """\
| name | description |
|------|-------------|
| café | 你好世界 |
| 中国 | 北京 |
"""
        table = read_table(fs, content, Item)

        assert table.rows[0].name == "café"
        assert table.rows[0].description == "你好世界"
        assert table.rows[1].name == "中国"
        assert table.rows[1].description == "北京"

    def test_read_title_not_found_raises(self, fs):
        """Raise ValueError when title heading is not found."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = make_table(fs, content, Person, "Nonexistent")
        with pytest.raises(ValueError, match="not found"):
            table.read()

    def test_read_table_not_found_raises(self, fs):
        """Raise ValueError when no table exists in the document."""
        content = """\
Just some text

No table here
"""
        table = make_table(fs, content, Person)
        with pytest.raises(ValueError, match="No table found"):
            table.read()

    def test_read_table_not_found_after_title_raises(self, fs):
        """Raise ValueError when title exists but no table follows."""
        content = """\
# Config

Just some text, no table here.
"""
        table = make_table(fs, content, Person, "Config")
        with pytest.raises(ValueError, match="No table found"):
            table.read()

    def test_read_headers_must_match_model(self, fs):
        """Raise TypeError when a table header has no matching field."""
        content = """\
| name | age | Extra |
|------|-----|-------|
| Alice | 30 | ignore |
"""
        table = make_table(fs, content, Person)
        with pytest.raises(TypeError, match="Extra"):
            table.read()

    def test_read_exact_header_matching(self, fs):
        """Headers must match encode names exactly."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)

        assert table.headers == ["name", "age"]
        assert table.rows[0].name == "Alice"
        assert table.rows[0].age == 30

    def test_read_before_after_content(self, fs):
        """Verify _before and _after capture surrounding text."""

        class XY(msgspec.Struct):
            x: str
            y: str

        content = """\
# Header

intro

| x | y |
|---|---|
| a | b |

footer
"""
        table = read_table(fs, content, XY)

        assert any("Header" in line for line in table._before)
        assert any("intro" in line for line in table._before)
        assert any("footer" in line for line in table._after)

    def test_read_before_after_no_trailing_newline(self, fs):
        """When the whole file is just a table, before/after are empty."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)

        assert table._before == []
        assert table._after == [""]


# -- Title scoping tests ------------------------------------------------------


class TestMarkdownTableScope:

    def test_title_scoped(self, fs):
        """Scope includes sub-headings of the matched title."""
        content = """\
# Main

## Section A

### Sub Section

| name | age |
|------|-----|
| Alice | 30 |

## Section B

| name | age |
|------|-----|
| Bob | 25 |
"""
        table = read_table(fs, content, Person, "Section A")

        assert len(table.rows) == 1
        assert table.rows[0].name == "Alice"

    def test_title_scope_excludes_next_same_level(self, fs):
        """Scope stops at the next heading of the same level."""
        content = """\
## Config

| name | age |
|------|-----|
| Alice | 30 |

## Other

| name | age |
|------|-----|
| Bob | 25 |
"""
        table = read_table(fs, content, Person, "Config")

        assert len(table.rows) == 1
        assert table.rows[0].name == "Alice"

    def test_title_scope_higher_level_ends_section(self, fs):
        """A heading of higher level (fewer #) ends the scope."""
        content = """\
## Section

| name | age |
|------|-----|
| Alice | 30 |

# Main Title

| name | age |
|------|-----|
| Bob | 25 |
"""
        table = read_table(fs, content, Person, "Section")

        assert len(table.rows) == 1
        assert table.rows[0].name == "Alice"

    def test_empty_title_whole_document(self, fs):
        """Empty title searches the whole document without scoping."""
        content = """\
# Top

| name | age |
|------|-----|
| Alice | 30 |

## Middle

| name | age |
|------|-----|
| Bob | 25 |
"""
        table = read_table(fs, content, Person)

        # First table in the document
        assert table.rows[0].name == "Alice"


# -- Write tests --------------------------------------------------------------


class TestMarkdownTableWrite:

    def test_write_preserves_surrounding(self, fs):
        """Content before and after the table is preserved."""
        content = """\
# Header

Some intro text

| name | age |
|------|-----|
| Alice | 30 |
| Bob | 25 |

Some footer text
"""
        table = read_table(fs, content, Person)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
# Header

Some intro text

| name  | age |
| ----- | --- |
| Alice | 30  |
| Bob   | 25  |

Some footer text
"""

    def test_write_headers_preserved(self, fs):
        """Original markdown headers are kept on write."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name  | age |
| ----- | --- |
| Alice | 30  |
"""

    def test_write_modified_rows(self, fs):
        """Modify self.rows, write them back."""
        content = """\
Before

| name | age |
|------|-----|
| Alice | 30 |

After
"""
        table = read_table(fs, content, Person)

        table.rows[0].name = "Alice Modified"
        table.rows[0].age = 31
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
Before

| name           | age |
| -------------- | --- |
| Alice Modified | 31  |

After
"""

    def test_write_added_rows(self, fs):
        """Append rows and write."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)

        table.rows.append(Person(name="Bob", age=25))
        table.rows.append(Person(name="Charlie", age=35))
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name    | age |
| ------- | --- |
| Alice   | 30  |
| Bob     | 25  |
| Charlie | 35  |
"""

    def test_write_removed_rows(self, fs):
        """Remove rows and write."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
| Bob | 25 |
| Charlie | 35 |
"""
        table = read_table(fs, content, Person)

        del table.rows[2]
        del table.rows[1]
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name  | age |
| ----- | --- |
| Alice | 30  |
"""

    def test_write_empty_rows(self, fs):
        """Clear all rows and write."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)

        table.rows.clear()
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name | age |
| ---- | --- |
"""

    def test_write_with_title_preserves_surrounding(self, fs):
        """Write after a title-scoped read preserves all surrounding content."""
        content = """\
# Config

| name | age |
|------|-----|
| Alice | 30 |

# Other

Some text
"""
        table = read_table(fs, content, Person, "Config")

        table.rows[0].age = 31
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
# Config

| name  | age |
| ----- | --- |
| Alice | 31  |

# Other

Some text
"""

    def test_write_without_read_raises(self, fs):
        """Calling write() without prior read() raises RuntimeError."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        fs.create_file(PATH, contents=content)
        table = MarkdownTable(PATH, "", Person)
        with pytest.raises(RuntimeError, match=r"Must call read\(\)"):
            table.write()

    def test_read_write_roundtrip(self, fs):
        """After read-modify-write, reading again returns modified rows."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
| Bob | 25 |
"""
        table = read_table(fs, content, Person)

        table.rows[0].age = 100
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        table2 = MarkdownTable(PATH, "", Person).read()

        assert len(table2.rows) == 2
        assert table2.rows[0].name == "Alice"
        assert table2.rows[0].age == 100
        assert table2.rows[1].name == "Bob"
        assert table2.rows[1].age == 25

    def test_write_idempotent(self, fs):
        """Multiple writes without changes produce identical output."""
        content = """\
Before

| name | age |
|------|-----|
| Alice | 30 |

After
"""
        table = read_table(fs, content, Person)

        with logger.mock_capture_writer() as capture1:
            table.write()
        first = capture1.concat()
        assert first == f'INFO | Write file {PATH}\n'
        snapshot = read_file()

        with logger.mock_capture_writer() as capture2:
            table.write()
        # A write that changes nothing writes nothing and logs nothing
        assert capture2.concat() == ''
        assert read_file() == snapshot

    def test_write_model_uses_correct_fields(self, fs):
        """Model field values are written under the matching header."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)

        table.rows[0].name = "Bob"
        table.rows[0].age = 25
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name | age |
| ---- | --- |
| Bob  | 25  |
"""


class TestMarkdownTableWriteBehavior:
    """Tests for write() skip-on-no-change, logging, and chaining."""

    def test_write_returns_self(self, fs):
        """write() returns self for chaining."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)
        with logger.mock_capture_writer() as capture:
            result = table.write()
        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert result is table

    def test_write_unchanged_skips_write_and_log(self, fs):
        """Second write with no changes should not produce log output."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)
        # First write: formats table -> content changes -> logs
        with logger.mock_capture_writer() as capture_first:
            table.write()
        assert capture_first.concat() == f'INFO | Write file {PATH}\n'

        with logger.mock_capture_writer() as capture:
            table.write()
        # No log should be emitted since content is unchanged
        assert capture.concat() == ''

    def test_write_changed_logs(self, fs):
        """Write after row modification should log the write."""
        content = """\
| name | age |
|------|-----|
| Alice | 30 |
"""
        table = read_table(fs, content, Person)
        table.rows[0].name = "Bob"

        with logger.mock_capture_writer() as capture:
            table.write()
        assert capture.concat() == f'INFO | Write file {PATH}\n'
