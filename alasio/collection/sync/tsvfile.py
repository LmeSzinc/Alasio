"""
Tab-separated index file of the collection images.

A TsvFile indexes the direct files of one directory: one line per file with
the sha1, the file size and the file name separated by tabs, without a header.
Reading validates the rows with the msgspec constraints of ImageStat and the
project filename rules, logs invalid lines as warnings and drops them. Strict
reading raises ManifestError instead, the gate of the CI that refuses a broken
manifest. Writing sorts the rows by file name and writes LF terminated UTF-8
lines atomically.
"""
import msgspec
from typing_extensions import Annotated

from alasio.ext.path.atomic import atomic_read_text, atomic_write
from alasio.ext.path.calc import get_suffix
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger

# Lowercase hexadecimal SHA-1 of the file content
SHA1_PATTERN = r'^[0-9a-f]{40}$'
# A row holds exactly sha1, size and file name separated by tabs
COLUMN_COUNT = 3
# Extension of the file names a manifest indexes: the sync encodes every image
# as lossless WebP, so a row naming another format is not a generated image
WEBP_EXTENSION = '.webp'


class ManifestError(ValueError):
    """
    A manifest.tsv the strict reader refuses.

    Attributes:
        file (PathStr): Absolute path of the TSV file
        line (int): 1-based line number of the offending line
        reason (str): Why the line is refused
    """

    def __init__(self, file, line, reason):
        """
        Args:
            file (PathStr): Absolute path of the TSV file
            line (int): 1-based line number of the offending line
            reason (str): Why the line is refused
        """
        self.file = file
        self.line = line
        self.reason = reason
        super().__init__(f'Invalid line {line} in "{file}": {reason}')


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
        file (PathStr): Absolute path of the TSV file
        rows (dict): ImageStat rows keyed by file name
    """

    def __init__(self, file):
        """
        Args:
            file (PathStr): Absolute path of the TSV file
        """
        self.file = file
        self.rows = {}

    def read(self, strict=False):
        """
        Read the TSV file into rows, replacing the rows in memory.

        A missing file gives empty rows, other contents are parsed by
        read_text().

        Args:
            strict (bool): Passed through to read_text()

        Raises:
            ManifestError: If strict is True and a line is invalid or duplicated
            IsADirectoryError: If the TSV path is a directory
            UnicodeDecodeError: If the file is not valid UTF-8
        """
        try:
            content = atomic_read_text(self.file, encoding='utf-8')
        except FileNotFoundError:
            self.rows = {}
            return
        self.read_text(content, strict=strict)

    def read_text(self, content, strict=False):
        """
        Parse TSV text into rows, replacing the rows in memory.

        Every non-empty line must have three tab-separated columns: sha1, size
        and file name. The sha1 and size constraints of ImageStat validate the
        first two columns with msgspec and validate_filename() validates the
        file name. Invalid lines and duplicate file names are logged as
        warnings and dropped, keeping the first row of a duplicated file name.
        This allows loading a manifest from git or another source without a
        temporary file.

        Strict reading is the gate of the CI, which refuses a broken manifest
        instead of repairing it: an invalid or duplicated line raises
        ManifestError, and the file name must carry the lowercase `.webp`
        extension the sync writes. A lenient reader keeps accepting a file name
        of another extension, only the CI gate refuses it.

        File names are compared ignoring case: two rows naming the same file
        with a different case (`A.webp` and `a.webp`) would collide on a
        case-insensitive file system, so the later row is a duplicate.

        Args:
            content (str): TSV text
            strict (bool): True to raise ManifestError on an invalid or
                duplicated line, and to require the lowercase `.webp` extension
                of the file names

        Raises:
            ManifestError: If strict is True and a line is invalid or duplicated
        """
        rows = {}
        seen = {}
        for line_number, line in enumerate(content.splitlines(), 1):
            if not line:
                continue
            stat = self._parse_line(line, line_number, strict)
            if stat is None:
                continue
            lower = stat.file.lower()
            first = seen.get(lower)
            if first is not None:
                reason = f'Duplicate file "{stat.file}"'
                if first != stat.file:
                    reason += f', differs only by case from "{first}"'
                if strict:
                    raise ManifestError(self.file, line_number, reason)
                logger.warning(f'{reason} at line {line_number} in "{self.file}", row discarded')
                continue
            seen[lower] = stat.file
            rows[stat.file] = stat
        self.rows = rows

    def _parse_line(self, line, line_number, strict):
        """
        Parse one non-empty line of the manifest.

        Args:
            line (str): Line of the TSV text without the line terminator
            line_number (int): 1-based line number of the line, for the error
                and the warning
            strict (bool): True to require the lowercase `.webp` extension

        Returns:
            ImageStat | None: Row of a valid line, None when the line is invalid
                and strict is False

        Raises:
            ManifestError: If the line is invalid and strict is True
        """
        try:
            parts = line.split('\t')
            if len(parts) != COLUMN_COUNT:
                raise ValueError(
                    f'expected {COLUMN_COUNT} tab-separated columns, got {len(parts)}'
                )
            sha1, size, file = parts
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
            if strict and get_suffix(stat.file) != WEBP_EXTENSION:
                raise ValueError(
                    f'file extension must be "{WEBP_EXTENSION}", got "{stat.file}"'
                )
        except (ValueError, msgspec.ValidationError) as e:
            # msgspec.ValidationError is a ValueError only since a later release,
            # 0.18.6 is the oldest version that supports python 3.8
            if strict:
                raise ManifestError(self.file, line_number, str(e)) from None
            logger.warning(f'Invalid line {line_number} in "{self.file}": {e}: {line!r}')
            return None
        return stat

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
        atomic_write(self.file, ''.join(lines))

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
