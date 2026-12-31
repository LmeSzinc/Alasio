"""
Tests for alasio.collection.pack.writer.
"""
import os
import time
import zipfile

import pytest

from alasio.collection.pack.writer import ZipWriter
from alasio.ext.concurrent.threadpool import ThreadPool
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture
def root(fs):
    """
    Root folder of the test files on the fake filesystem

    Returns:
        PathStr: Absolute path of the root folder
    """
    path = PathStr.new(fs.root_dir.path).joinpath('project')
    fs.create_dir(path)
    return path


def make_source(fs, root, name, content):
    """
    Create a source file on the fake filesystem

    Args:
        fs: Fake filesystem fixture
        root (PathStr): Folder of the file
        name (str): File name, subdirectories are created
        content (bytes): File content

    Returns:
        PathStr: Absolute path of the created file
    """
    file = root.joinpath(name)
    fs.create_file(file, contents=content)
    return file


class TestZipWriter:
    """Tests for ZipWriter archive writing"""

    def test_add_files_keeps_directory_structure(self, fs, root):
        """Added files are stored with their arcname and kept uncompressed"""
        image_a = make_source(fs, root, 'src/a.webp', b'webp-a')
        image_b = make_source(fs, root, 'src/b/c.webp', b'webp-b')
        output = root.joinpath('out/assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(image_a, 'collection/combat/a.webp')
            writer.add_file(image_b, 'collection/combat/boss/c.webp')

        with zipfile.ZipFile(output) as archive:
            infos = {info.filename: info for info in archive.infolist()}
            assert list(infos) == [
                'collection/combat/a.webp',
                'collection/combat/boss/c.webp',
            ]
            assert archive.read('collection/combat/a.webp') == b'webp-a'
            assert archive.read('collection/combat/boss/c.webp') == b'webp-b'
            assert all(info.compress_type == zipfile.ZIP_STORED for info in infos.values())

    def test_default_arcname_is_file_name(self, fs, root):
        """An omitted arcname keeps the file name of the source"""
        source = make_source(fs, root, 'src/a.webp', b'webp-a')
        output = root.joinpath('assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(source)

        with zipfile.ZipFile(output) as archive:
            assert archive.namelist() == ['a.webp']
            assert archive.read('a.webp') == b'webp-a'

    def test_creates_missing_output_folder(self, fs, root):
        """The folder of the archive is created when missing"""
        source = make_source(fs, root, 'a.webp', b'webp-a')
        output = root.joinpath('deep/dir/assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(source, 'collection/a.webp')

        assert output.isfile()

    def test_empty_context_writes_no_file(self, fs, root):
        """A context that adds nothing writes no archive and no tmp file"""
        output = root.joinpath('assets.zip')

        with ZipWriter(output):
            pass

        assert not output.exists()
        assert os.listdir(root) == []

    def test_empty_context_keeps_existing_target(self, fs, root):
        """A context that adds nothing leaves the previous archive untouched"""
        output = root.joinpath('assets.zip')
        fs.create_file(output, contents=b'old')

        with ZipWriter(output):
            pass

        assert atomic_read_bytes(output) == b'old'
        assert os.listdir(root) == ['assets.zip']

    def test_replaces_existing_target(self, fs, root):
        """A successful pack replaces the previous archive atomically"""
        source = make_source(fs, root, 'a.webp', b'webp-a')
        output = root.joinpath('assets.zip')
        fs.create_file(output, contents=b'old')

        with ZipWriter(output) as writer:
            writer.add_file(source, 'collection/a.webp')

        with zipfile.ZipFile(output) as archive:
            assert archive.namelist() == ['collection/a.webp']
        assert sorted(os.listdir(root)) == ['a.webp', 'assets.zip']

    def test_error_keeps_existing_target(self, fs, root):
        """An exception in the context discards the tmp archive"""
        source = make_source(fs, root, 'a.webp', b'webp-a')
        output = root.joinpath('assets.zip')
        fs.create_file(output, contents=b'old')

        with pytest.raises(RuntimeError):
            with ZipWriter(output) as writer:
                writer.add_file(source, 'collection/a.webp')
                raise RuntimeError('pack failed')

        assert atomic_read_bytes(output) == b'old'
        assert sorted(os.listdir(root)) == ['a.webp', 'assets.zip']

    def test_missing_source_writes_nothing(self, fs, root):
        """A missing source aborts the write and leaves no archive behind"""
        output = root.joinpath('assets.zip')

        with pytest.raises(FileNotFoundError):
            with ZipWriter(output) as writer:
                writer.add_file(root.joinpath('missing.webp'), 'collection/a.webp')

        assert not output.exists()
        assert os.listdir(root) == []

    def test_duplicate_arcname(self, fs, root):
        """The same arcname can not be added twice"""
        source_a = make_source(fs, root, 'a.webp', b'webp-a')
        source_b = make_source(fs, root, 'b.webp', b'webp-b')
        output = root.joinpath('assets.zip')

        with pytest.raises(ValueError, match='Duplicate archive entry'):
            with ZipWriter(output) as writer:
                writer.add_file(source_a, 'collection/a.webp')
                writer.add_file(source_b, 'collection/a.webp')

        assert not output.exists()

    @pytest.mark.parametrize('arcname', [
        '',
        '/abs.webp',
        '../parent.webp',
        'collection/../../escape.webp',
        'collection\\backslash.webp',
        'collection/./dot.webp',
    ])
    def test_invalid_arcname(self, fs, root, arcname):
        """An unsafe arcname is refused before anything is written"""
        source = make_source(fs, root, 'a.webp', b'webp-a')
        output = root.joinpath('assets.zip')

        with pytest.raises(ValueError):
            with ZipWriter(output) as writer:
                writer.add_file(source, arcname)

        assert not output.exists()
        assert os.listdir(root) == ['a.webp']

    def test_add_files_from_threads(self, fs, root):
        """Several threads can add files to the same writer"""
        sources = [
            (
                f'collection/{index}.webp',
                make_source(fs, root, f'src/{index}.webp', f'webp-{index}'.encode()),
            )
            for index in range(8)
        ]
        output = root.joinpath('assets.zip')
        pool = ThreadPool(pool_size=4)

        with ZipWriter(output) as writer:
            jobs = [
                pool.start_thread_soon(writer.add_file, source, arcname)
                for arcname, source in sources
            ]
            for job in jobs:
                job.get()

        with zipfile.ZipFile(output) as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
            assert all(
                info.compress_type == zipfile.ZIP_STORED
                for info in archive.infolist()
            )
        assert contents == {
            arcname: f'webp-{index}'.encode()
            for index, (arcname, _) in enumerate(sources)
        }

    def test_local_file_attributes_are_not_packed(self, fs, root):
        """Only the content is packed, the source mode and mtime stay out"""
        source = make_source(fs, root, 'src/a.webp', b'webp-a')
        os.chmod(source, 0o600)
        os.utime(source, (946684800, 946684800))
        output = root.joinpath('assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(source, 'collection/a.webp')

        with zipfile.ZipFile(output) as archive:
            info = archive.infolist()[0]
            assert archive.read('collection/a.webp') == b'webp-a'
        assert info.compress_type == zipfile.ZIP_STORED
        assert info.create_system == 3
        assert info.external_attr >> 16 == 0o644
        assert info.date_time != time.localtime(946684800)[:6]

    def test_local_file_and_bytes_entries_share_metadata(self, fs, root):
        """add_file() and add_bytes() write the same fixed metadata"""
        source = make_source(fs, root, 'src/a.webp', b'webp-a')
        os.utime(source, (946684800, 946684800))
        output = root.joinpath('assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(source, 'collection/file.webp')
            writer.add_bytes('collection/bytes.webp', b'webp-a')

        with zipfile.ZipFile(output) as archive:
            file_info, bytes_info = archive.infolist()
        old_time = time.localtime(946684800)[:6]
        assert file_info.compress_type == bytes_info.compress_type == zipfile.ZIP_STORED
        assert file_info.create_system == bytes_info.create_system == 3
        assert file_info.external_attr == bytes_info.external_attr == 0o644 << 16
        assert file_info.date_time != old_time
        assert bytes_info.date_time != old_time


class TestZipWriterAddBytes:
    """Tests for ZipWriter.add_bytes()"""

    def test_stores_content_under_arcname(self, fs, root):
        """Bytes added by add_bytes() are stored uncompressed under their arcname"""
        output = root.joinpath('out/assets.zip')

        with ZipWriter(output) as writer:
            writer.add_bytes('collection/combat/a.webp', b'webp-a')
            writer.add_bytes('collection/combat/boss/b.webp', b'webp-b')

        with zipfile.ZipFile(output) as archive:
            infos = {info.filename: info for info in archive.infolist()}
            assert list(infos) == [
                'collection/combat/a.webp',
                'collection/combat/boss/b.webp',
            ]
            assert archive.read('collection/combat/a.webp') == b'webp-a'
            assert archive.read('collection/combat/boss/b.webp') == b'webp-b'
            assert all(info.compress_type == zipfile.ZIP_STORED for info in infos.values())

    def test_entry_carries_a_readable_mode(self, fs, root):
        """An entry from memory carries a posix mode extractors can read"""
        output = root.joinpath('assets.zip')

        with ZipWriter(output) as writer:
            writer.add_bytes('collection/a.webp', b'webp-a')

        with zipfile.ZipFile(output) as archive:
            info = archive.infolist()[0]
            assert info.compress_type == zipfile.ZIP_STORED
            assert info.create_system == 3
            assert info.external_attr >> 16 == 0o644

    def test_mixes_with_add_file(self, fs, root):
        """add_bytes() and add_file() fill the same archive"""
        source = make_source(fs, root, 'src/a.webp', b'webp-a')
        output = root.joinpath('assets.zip')

        with ZipWriter(output) as writer:
            writer.add_file(source, 'collection/a.webp')
            writer.add_bytes('collection/b.webp', b'webp-b')

        with zipfile.ZipFile(output) as archive:
            assert list(archive.namelist()) == ['collection/a.webp', 'collection/b.webp']
            assert archive.read('collection/a.webp') == b'webp-a'
            assert archive.read('collection/b.webp') == b'webp-b'

    def test_creates_missing_output_folder(self, fs, root):
        """The folder of the archive is created by the first added entry"""
        output = root.joinpath('deep/dir/assets.zip')

        with ZipWriter(output) as writer:
            writer.add_bytes('collection/a.webp', b'webp-a')

        assert output.isfile()

    def test_empty_context_writes_no_file(self, fs, root):
        """A context that adds nothing writes no archive and no tmp file"""
        output = root.joinpath('assets.zip')

        with ZipWriter(output):
            pass

        assert not output.exists()
        assert os.listdir(root) == []

    def test_error_keeps_existing_target(self, fs, root):
        """An exception in the context discards the tmp archive"""
        output = root.joinpath('assets.zip')
        fs.create_file(output, contents=b'old')

        with pytest.raises(RuntimeError):
            with ZipWriter(output) as writer:
                writer.add_bytes('collection/a.webp', b'webp-a')
                raise RuntimeError('pack failed')

        assert atomic_read_bytes(output) == b'old'
        assert os.listdir(root) == ['assets.zip']

    def test_duplicate_arcname(self, fs, root):
        """The same arcname can not be added twice"""
        output = root.joinpath('assets.zip')

        with pytest.raises(ValueError, match='Duplicate archive entry'):
            with ZipWriter(output) as writer:
                writer.add_bytes('collection/a.webp', b'webp-a')
                writer.add_bytes('collection/a.webp', b'webp-b')

        assert not output.exists()
        assert os.listdir(root) == []

    def test_duplicate_arcname_with_add_file(self, fs, root):
        """An arcname already added by add_file() is refused"""
        source = make_source(fs, root, 'src/a.webp', b'webp-a')
        output = root.joinpath('assets.zip')

        with pytest.raises(ValueError, match='Duplicate archive entry'):
            with ZipWriter(output) as writer:
                writer.add_file(source, 'collection/a.webp')
                writer.add_bytes('collection/a.webp', b'webp-b')

        assert not output.exists()
        assert os.listdir(root) == ['src']

    @pytest.mark.parametrize('arcname', [
        '',
        '/abs.webp',
        '../parent.webp',
        'collection/../../escape.webp',
        'collection\\backslash.webp',
        'collection/./dot.webp',
    ])
    def test_invalid_arcname(self, fs, root, arcname):
        """An unsafe arcname is refused before anything is written"""
        output = root.joinpath('assets.zip')

        with pytest.raises(ValueError):
            with ZipWriter(output) as writer:
                writer.add_bytes(arcname, b'webp-a')

        assert not output.exists()
        assert os.listdir(root) == []

    def test_add_bytes_from_threads(self, fs, root):
        """Several threads can add entries to the same writer"""
        output = root.joinpath('assets.zip')
        pool = ThreadPool(pool_size=4)
        entries = {
            f'collection/{index}.webp': f'webp-{index}'.encode()
            for index in range(8)
        }

        with ZipWriter(output) as writer:
            jobs = [
                pool.start_thread_soon(writer.add_bytes, arcname, data)
                for arcname, data in entries.items()
            ]
            for job in jobs:
                job.get()

        with zipfile.ZipFile(output) as archive:
            assert all(
                info.compress_type == zipfile.ZIP_STORED
                for info in archive.infolist()
            )
            contents = {name: archive.read(name) for name in archive.namelist()}
        assert contents == entries
