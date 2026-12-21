"""
Tab-separated index file of the collection images.

A TsvFile indexes the direct files of one directory: one line per file with
the sha1, the file size and the file name separated by tabs, without a header.
Reading validates the rows with the msgspec constraints of ImageStat and the
project filename rules, logs invalid lines as warnings and drops them. Writing
sorts the rows by file name and writes LF terminated UTF-8 lines atomically.
"""
import msgspec
from typing_extensions import Annotated

from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_text, atomic_write
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger

# Lowercase hexadecimal SHA-1 of the file content
SHA1_PATTERN = r'^[0-9a-f]{40}$'
# A row holds exactly sha1, size and file name separated by tabs
COLUMN_COUNT = 3


class ImageStat(msgspec.Struct):
    """
    Size and content hash of one image file.

    Attributes:
        sha1 (str): Lowercase 40-character hexadecimal SHA-1 of the file
        size (int): File size in bytes, non-negative
        file (str): File name in the indexed directory, no subdirectories
    """
    sha1: Annotated[str, msgspec.Meta(pattern=SHA1_PATTERN)]
    size: Annotated[int, msgspec.Meta(ge=0)]
    file: str


class TsvFile:
    """
    One TSV index of the direct files of one directory.

    Attributes:
        root (PathStr): Base directory of the TSV path
        file (PathStr): TSV path relative to root, `/` separated
        path (PathStr): Full path of the TSV file
        rows (dict): ImageStat rows keyed by file name
    """

    def __init__(self, root, file):
        """
        Args:
            root (PathStr): Base directory of the TSV path
            file (PathStr): TSV path relative to root

        Raises:
            TypeError: If root or file is not a PathStr
        """
        if not isinstance(root, PathStr):
            raise TypeError(f'root must be a PathStr, got {type(root).__name__}')
        if not isinstance(file, PathStr):
            raise TypeError(f'file must be a PathStr, got {type(file).__name__}')
        self.root = root
        self.file = file
        self.path = self.root.joinpath(self.file)
        self.rows = {}

    def read(self):
        """
        Read the TSV file into rows, replacing the rows in memory.

        A missing file gives empty rows. Every other line must have three
        tab-separated columns: sha1, size and file name. The sha1 and size
        constraints of ImageStat validate the first two columns with msgspec
        and validate_filename() validates the file name. Invalid lines and
        duplicate file names are logged as warnings and dropped, keeping the
        first row of a duplicated file name.

        Raises:
            IsADirectoryError: If the TSV path is a directory
            UnicodeDecodeError: If the file is not valid UTF-8
        """
        try:
            content = atomic_read_text(self.path, encoding='utf-8')
        except FileNotFoundError:
            self.rows = {}
            return

        rows = {}
        for line_number, line in enumerate(content.splitlines(), 1):
            if not line:
                continue
            parts = line.split('\t')
            if len(parts) != COLUMN_COUNT:
                logger.warning(
                    f'Invalid line {line_number} in "{self.path}": '
                    f'expected {COLUMN_COUNT} tab-separated columns, got {len(parts)}: {line!r}'
                )
                continue
            sha1, size, file = parts
            try:
                stat = msgspec.convert(
                    {
                        'sha1': sha1,
                        'size': size,
                        'file': file,
                    },
                    type=ImageStat,
                    strict=False,
                )
                validate_filename(stat.file)
            except (msgspec.ValidationError, ValueError) as e:
                logger.warning(f'Invalid line {line_number} in "{self.path}": {e}: {line!r}')
                continue
            if stat.file in rows:
                logger.warning(
                    f'Duplicate file "{stat.file}" at line {line_number} in "{self.path}", row discarded'
                )
                continue
            rows[stat.file] = stat
        self.rows = rows

    def write(self):
        """
        Write rows to the TSV file atomically, sorted by file name.

        No header is written, the first line is the first row. Each line is
        `<sha1>\\t<size>\\t<file>` with LF line endings in UTF-8; an empty rows
        dict writes an empty file. atomic_write() writes a temporary file next
        to the target and moves it into place, so an interrupted write leaves
        neither a partial file nor a temporary file behind.
        """
        lines = [
            f'{stat.sha1}\t{stat.size}\t{stat.file}\n'
            for _, stat in sorted(self.rows.items())
        ]
        atomic_write(self.path, ''.join(lines))

    def set_file(self, file, stat):
        """
        Set one row in memory, adding it or replacing the existing row.

        This only changes the rows dict, the TSV file is not written until
        write() is called.

        Args:
            file (str): File name key of the row, validated with validate_filename()
            stat (ImageStat): Row metadata to store

        Raises:
            ValueError: If the file name fails validate_filename()
        """
        validate_filename(file)
        self.rows[file] = stat

    def del_file(self, file):
        """
        Delete one row from memory, if present.

        This only changes the rows dict, the TSV file is not written until
        write() is called.

        Args:
            file (str): File name key of the row

        Returns:
            ImageStat | None: The removed row, or None when the file is not in rows
        """
        return self.rows.pop(file, None)
