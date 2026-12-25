"""
Zip archive writer of the collection pack.

The images of the collection tree are WebP files, the content is already
compressed: the archive stores the entries instead of deflating them, which
keeps the pack fast and the archive close to the sum of the image sizes.
"""
import threading
import zipfile

from alasio.ext.cache import cached_property_threadsafe
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, file_remove
from alasio.ext.path.validate import validate_filepath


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
    Context manager writing a zip archive of stored files.

    Files are added by add_file() inside the context, with the path they keep
    inside the archive; add_file() is thread safe, several threads can add
    files to the same writer. The archive is written into a tmp file next to
    the target and the tmp file replaces the target only when the context
    exits without an exception: a failed pack leaves neither a broken archive
    nor a tmp file behind. The archive is opened by the first added file, a
    context that adds nothing writes no file and leaves the previous target
    untouched.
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
        The zip archive of the tmp file, opened by the first added file.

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

    def add_file(self, source, arcname=None):
        """
        Add one file of the disk to the archive, thread safe.

        The entry keeps the relative path of arcname, so the directory
        structure of the repository is preserved in the archive. Several
        threads may add to one writer: the source is read outside the write
        lock, so the files are read concurrently and the entries are written
        to the archive one at a time.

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
        if '\\' in arcname:
            raise ValueError(f'Archive entry must use "/" separators: "{arcname}"')
        validate_filepath(arcname)
        info = zipfile.ZipInfo.from_file(source, arcname)
        info.compress_type = zipfile.ZIP_STORED
        data = atomic_read_bytes(source)
        with self.lock:
            if arcname in self.arcnames:
                raise ValueError(f'Duplicate archive entry: "{arcname}"')
            self.arcnames.add(arcname)
            self.archive.writestr(info, data)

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
