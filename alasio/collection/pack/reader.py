"""
Zip archive reader of the collection unpack.

The archive may come from an untrusted source, so every member read is
bounded: a member never yields more bytes than the size its header declares,
and all reads together never yield more bytes than the budget of the reader. A
zip bomb whose members lie about their size is cut off at the limit instead of
being decompressed into memory.
"""
import zipfile

from alasio.ext.path import PathStr

# General purpose bit flag of an encrypted member of a zip archive
ENCRYPTED_FLAG = 0x1


class ZipMember:
    """
    One file member of a zip archive.

    Attributes:
        name (str): Path of the member inside the archive
        size (int): Uncompressed size the member header declares
        encrypted (bool): True when the member is encrypted
    """

    def __init__(self, reader, info):
        """
        Args:
            reader (ZipReader): Reader holding the archive of the member
            info (zipfile.ZipInfo): Header of the member
        """
        self._reader = reader
        self._info = info
        self.name = info.filename
        self.size = info.file_size
        self.encrypted = bool(info.flag_bits & ENCRYPTED_FLAG)

    def read(self, limit=None):
        """
        Read the content of the member, refusing content past the limit.

        The member is decompressed at most limit + 1 bytes, so a member whose
        header lies about its size can not expand past the limit. Every byte
        that comes out of the stream is charged to the budget, the refused
        oversized content included, so repeated bombs drain the budget. A
        member whose declared size and the byte that detects an oversized
        content do not fit the remaining budget is refused without being
        read, and the budget is marked used up.

        Args:
            limit (int, optional): Maximum number of bytes the content may
                hold. Defaults to None, the size declared by the header.

        Returns:
            bytes | None: Content of the member, None when the content is
                larger than limit, the member is encrypted or unreadable, or
                the budget can not hold the member
        """
        if self.encrypted:
            return None
        reader = self._reader
        if limit is None:
            limit = self.size
        budget = reader.budget
        if budget is not None and budget < limit + 1:
            # the member and the byte that detects oversized content do not
            # fit the budget: refuse it without decompressing anything
            reader.budget = 0
            return None
        try:
            with reader.archive.open(self._info, mode='r') as stream:
                data = stream.read(limit + 1)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
            return None
        if budget is not None:
            reader.budget = max(0, budget - len(data))
        if len(data) > limit:
            return None
        return data


class ZipReader:
    """
    Context manager reading a zip archive.

    Attributes:
        file (PathStr): Path of the zip archive to read
        archive (zipfile.ZipFile): Opened archive, None outside the context
        budget (int | None): Bytes that may still be read from the archive,
            None when the reader has no budget
    """

    def __init__(self, file, budget=None):
        """
        Args:
            file (str): Path of the zip archive to read
            budget (int, optional): Maximum number of decompressed bytes that
                may be read from the archive in total, None for no limit.
                Defaults to None.
        """
        self.file = PathStr.new(file)
        self.archive = None
        self.budget = budget

    def __enter__(self):
        """
        Open the archive.

        Returns:
            ZipReader: This reader

        Raises:
            FileNotFoundError: If the archive does not exist
            zipfile.BadZipFile: If the file is not a zip archive
        """
        self.archive = zipfile.ZipFile(self.file, mode='r')
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        archive = self.archive
        self.archive = None
        if archive is not None:
            archive.close()
        return False

    def iter_files(self):
        """
        Iterate every file member of the archive, directory entries skipped.

        Yields:
            ZipMember: File members of the archive, in archive order

        Raises:
            RuntimeError: If the archive is not open
        """
        archive = self.archive
        if archive is None:
            raise RuntimeError(f'Archive "{self.file}" is not open')
        for info in archive.infolist():
            if info.is_dir():
                continue
            yield ZipMember(self, info)

    @property
    def exhausted(self):
        """
        Check whether the read budget is used up.

        Returns:
            bool: True when the reader has a budget and no byte is left
        """
        return self.budget is not None and self.budget <= 0
