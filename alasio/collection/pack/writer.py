"""
Zip archive writer of the collection pack.

The images of the collection tree are WebP files, the content is already
compressed: the archive stores the entries instead of deflating them, which
keeps the pack fast and the archive close to the sum of the image sizes.

Every entry is written with the same fixed metadata: the attributes of the
local files are not packed, only their content and their paths are.
"""
import threading
import time
import zipfile

from alasio.ext.cache import cached_property_threadsafe
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, file_remove
from alasio.ext.path.validate import validate_filepath

# UNIX, so external_attr is read as a posix mode by the extractors
CREATE_SYSTEM_UNIX = 3
# Mode of every entry: the attributes of the local files are not packed,
# only their content is
FILE_MODE = 0o644


def _remove_tmp_file(file):
    """
    Remove the tmp file of a failed write, best effort.

    Args:
        file (str): Temporary file path
    """
    try:
        file_remove(file)
    except OSError:
        pass


class ZipWriter:
    """
    Context manager writing a zip archive of stored entries.

    Entries are added by add_file() and add_bytes() inside the context, with
    the path they keep inside the archive; both are thread safe, several
    threads can add entries to the same writer. The archive is written into a
    tmp file next to the target and the tmp file replaces the target only
    when the context exits without an exception: a failed pack leaves neither
    a broken archive nor a tmp file behind. The archive is opened by the first
    added entry, a context that adds nothing writes no file and leaves the
    previous target untouched.
    """

    def __init__(self, file):
        """
        Args:
            file (str): Path of the zip archive to write
        """
        self.file = PathStr.new(file)
        self.tmp = self.file.to_tmp_file()
        self.arcnames = set()
        # Serializes the archive writes, the source files are read before it
        self.lock = threading.Lock()

    def __enter__(self):
        """
        Returns:
            ZipWriter: This writer
        """
        return self

    @cached_property_threadsafe
    def archive(self):
        """
        The zip archive of the tmp file, opened by the first added entry.

        The folder of the target is created on the open failure only, so a
        write into an existing folder pays no mkdir call.

        Returns:
            zipfile.ZipFile: Archive written to the tmp file
        """
        try:
            return zipfile.ZipFile(self.tmp, mode='w', compression=zipfile.ZIP_STORED)
        except FileNotFoundError:
            pass
        folder = self.tmp.uppath()
        if folder:
            folder.makedirs(exist_ok=True)
        return zipfile.ZipFile(self.tmp, mode='w', compression=zipfile.ZIP_STORED)

    @staticmethod
    def _check_arcname(arcname):
        """
        Validate the path of one archive entry.

        Args:
            arcname (str): Path of the entry inside the archive, `/` separated
                relative path

        Raises:
            ValueError: If arcname is not a safe relative path using `/`
                separators
        """
        if '\\' in arcname:
            raise ValueError(f'Archive entry must use "/" separators: "{arcname}"')
        validate_filepath(arcname)

    @staticmethod
    def _entry_info(arcname):
        """
        Build the header of one archive entry.

        Every entry carries the same metadata whatever its content comes
        from, so the size, the mode and the timestamp of a local file never
        reach the archive: the entry is stored uncompressed because the
        collection images are already compressed, dated at pack time and
        given a posix file mode every extractor can read.

        Args:
            arcname (str): Path of the entry inside the archive

        Returns:
            zipfile.ZipInfo: Header of the entry
        """
        info = zipfile.ZipInfo(filename=arcname, date_time=time.localtime(time.time())[:6])
        info.compress_type = zipfile.ZIP_STORED
        info.create_system = CREATE_SYSTEM_UNIX
        info.external_attr = FILE_MODE << 16
        return info

    def _write_entry(self, arcname, info, data):
        """
        Write one prepared entry into the archive, thread safe.

        Args:
            arcname (str): Path of the entry inside the archive
            info (zipfile.ZipInfo): Header of the entry
            data (bytes): Content of the entry

        Raises:
            ValueError: If arcname is already in the archive
        """
        with self.lock:
            if arcname in self.arcnames:
                raise ValueError(f'Duplicate archive entry: "{arcname}"')
            self.arcnames.add(arcname)
            self.archive.writestr(info, data)

    def add_file(self, source, arcname=None):
        """
        Add one file of the disk to the archive, thread safe.

        The entry keeps the relative path of arcname, so the directory
        structure of the repository is preserved in the archive. Only the
        content of the file is packed: the entry carries the header of
        add_bytes(), the size, the mode and the timestamp of the local file
        stay out of the archive. The file is read outside the write lock and
        written by add_bytes(), so several threads may add to one writer: the
        files are read concurrently and the entries are written to the archive
        one at a time.

        Args:
            source (str): Path of the file to pack
            arcname (str, optional): Path of the entry inside the archive,
                `/` separated relative path. Defaults to None, the file name
                of the source

        Raises:
            ValueError: If arcname is not a safe relative path using `/`
                separators, or is already in the archive
            FileNotFoundError: If the source file does not exist
        """
        if arcname is None:
            arcname = PathStr.new(source).name
        self._check_arcname(arcname)
        data = atomic_read_bytes(source)
        self.add_bytes(arcname, data)

    def add_bytes(self, arcname, data):
        """
        Add one entry of in-memory content to the archive, thread safe.

        The entry is written exactly like the entry of add_file(): stored
        uncompressed because the collection images are already compressed,
        dated at pack time and given a posix file mode extractors can read.

        Args:
            arcname (str): Path of the entry inside the archive, `/` separated
                relative path
            data (bytes): Content of the entry

        Raises:
            ValueError: If arcname is not a safe relative path using `/`
                separators, or is already in the archive
        """
        self._check_arcname(arcname)
        self._write_entry(arcname, self._entry_info(arcname), data)

    def __exit__(self, exc_type, exc_val, exc_tb):
        archive = cached_property_threadsafe.pop(self, 'archive')
        if archive is None:
            # the archive was never opened, so no tmp file was created
            return False
        try:
            # write the central directory of the tmp archive
            archive.close()
        except BaseException:
            _remove_tmp_file(self.tmp)
            raise
        if exc_type is not None:
            # the pack failed, the target keeps its previous content
            _remove_tmp_file(self.tmp)
            return False
        self.tmp.atomic_replace(self.file)
        return False
