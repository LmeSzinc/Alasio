import msgspec
import pytest
from msgspec import Meta
from typing_extensions import Annotated

from alasio.codegen.markdown.table import MarkdownTable
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

# The file of the fake filesystem every case formats, as the logger names it
PATH = '/table.md'


def write_table(fs, content, model, title=''):
    """
    Create the file of a case, read its table.

    Args:
        fs (FakeFilesystem): The fake filesystem
        content (str): Content of the file
        model (type[msgspec.Struct]): Model class for table rows
        title (str): Heading title to locate the table. Defaults to ''

    Returns:
        MarkdownTable: The table that was read
    """
    fs.create_file(PATH, contents=content)
    return MarkdownTable(PATH, title, model).read()


def read_file():
    """
    Returns:
        str: The content of the file of the case
    """
    with open(PATH, encoding='utf-8') as f:
        return f.read()


class TestMarkdownTableFormat:

    def test_default_format_unset_auto(self, fs):
        """Default formatting: no alignment marker, auto width."""

        class Model(msgspec.Struct):
            name: str
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| Alice | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name  | age |
| ----- | --- |
| Alice | 30  |
"""

    def test_fixed_width(self, fs):
        """Fixed width makes column wider than auto."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"width": 20})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| Alice | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name                 | age |
| -------------------- | --- |
| Alice                | 30  |
"""

    def test_fixed_width_content_longer_extends(self, fs):
        """Content wider than fixed width overflows, creating misalignment."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"width": 3})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| LongLongLongName | 30 |
| A | 25 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name | age |
| --- | --- |
| LongLongLongName | 30  |
| A   | 25  |
"""

    def test_center_alignment(self, fs):
        """Center-aligned column."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"align": "center"})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| Alice | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| name  | age |
| :---: | --- |
| Alice | 30  |
"""

    def test_right_alignment(self, fs):
        """Right-aligned column."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"align": "right"})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| Alice | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
|  name | age |
| ----: | --- |
| Alice | 30  |
"""

    def test_mixed_alignment(self, fs):
        """Different alignments per column, including unset."""

        class Model(msgspec.Struct):
            unset: Annotated[str, Meta(extra={"align": "unset"})]
            left: Annotated[str, Meta(extra={"align": "left"})]
            center: Annotated[str, Meta(extra={"align": "center"})]
            right: Annotated[str, Meta(extra={"align": "right"})]

        table = write_table(fs, """\
| unset | left | center | right |
|-------|------|--------|-------|
| a | b | c | d |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
| unset | left | center | right |
| ----- | :--- | :----: | ----: |
| a     | b    |   c    |     d |
"""

    def test_fixed_width_with_center_alignment(self, fs):
        """Fixed width combined with center alignment."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"width": 16, "align": "center"})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| Alice | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == """\
|       name       | age |
| :--------------: | --- |
|      Alice       | 30  |
"""

    def test_display_width_cjk_auto_width(self, fs):
        """CJK chars count as 2 display units for auto-width."""

        class Model(msgspec.Struct):
            name: str
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| 你好世界 | 30 |
| a | 25 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # Column width = max(4, 8, 1) = 8 -> ljust pads CJK (len=4) to 8
        assert read_file() == """\
| name     | age |
| -------- | --- |
| 你好世界 | 30  |
| a        | 25  |
"""

    def test_display_width_cjk_fixed_width(self, fs):
        """CJK content with fixed width — padding based on display width."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"width": 10})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| 你好 | 30 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # "你好" display width = 4, fixed width = 10 -> padding = 6
        assert read_file() == """\
| name       | age |
| ---------- | --- |
| 你好       | 30  |
"""

    def test_display_width_cjk_overflows_fixed(self, fs):
        """CJK content wider than fixed width overflows."""

        class Model(msgspec.Struct):
            name: Annotated[str, Meta(extra={"width": 4})]
            age: int

        table = write_table(fs, """\
| name | age |
|------|-----|
| 你好世界 | 30 |
| a | 25 |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # "你好世界" display width = 8 > 4 -> overflow
        # "a" display width = 1 < 4 -> padded to 4
        # "name" display width = 4 = width -> exact fit
        assert read_file() == """\
| name | age |
| ---- | --- |
| 你好世界 | 30  |
| a    | 25  |
"""

    def test_display_width_mixed_content(self, fs):
        """Mixed ASCII + CJK content aligns correctly."""

        class Model(msgspec.Struct):
            mixed: Annotated[str, Meta(extra={"width": 12})]

        table = write_table(fs, """\
| mixed |
|-------|
| hello你好 |
| abc |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # "hello你好" = 5 + 4 = 9 display width, padding = 3
        # "abc" = 3 display width, padding = 9
        assert read_file() == """\
| mixed        |
| ------------ |
| hello你好    |
| abc          |
"""


class TestMarkdownTableMinWidth:

    def test_fixed_width_below_minimum_raises_to_3(self, fs):
        """A fixed width below 3 is clamped to 3 for valid separator."""

        class Model(msgspec.Struct):
            x: Annotated[str, Meta(extra={"width": 1})]

        table = write_table(fs, """\
| x |
|---|
| a |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # width=1 -> clamped to 3; separator = ' --- '
        assert read_file() == """\
| x   |
| --- |
| a   |
"""

    def test_auto_width_short_content_clamped_to_3(self, fs):
        """Auto-width from short content is clamped to 3."""

        class Model(msgspec.Struct):
            x: str

        table = write_table(fs, """\
| x |
|---|
| a |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        # auto max=1 -> clamped to 3; separator = ' --- '
        assert read_file() == """\
| x   |
| --- |
| a   |
"""

    @pytest.mark.parametrize("align, header, sep, body", [
        # left/right need width 4 to fit ':---' / '---:'
        ("left", "| x    |", "| :--- |", "| a    |"),
        ("right", "|    x |", "| ---: |", "|    a |"),
        # center needs width 5 to fit ':---:'
        ("center", "|   x   |", "| :---: |", "|   a   |"),
    ])
    def test_alignment_marker_minimum_width(self, fs, align, header, sep, body):
        """Alignment columns are widened to keep at least 3 hyphens."""

        class Model(msgspec.Struct):
            x: Annotated[str, Meta(extra={"align": align})]

        table = write_table(fs, """\
| x |
|---|
| a |
""", Model)
        with logger.mock_capture_writer() as capture:
            table.write()

        assert capture.concat() == f'INFO | Write file {PATH}\n'
        assert read_file() == f"{header}\n{sep}\n{body}\n"
