"""
Tests for alasio.collection.pack.reader.
"""
import zipfile

import pytest

from alasio.collection.pack.reader import ZipReader
from alasio.ext.path import PathStr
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


def make_archive(fs, root, entries):
    """
    Create a zip archive holding the given entries

    Args:
        fs: Fake filesystem fixture
        root (PathStr): Folder to create the archive in
        entries (dict[str, bytes]): Entry name -> content

    Returns:
        PathStr: Absolute path of the archive
    """
    file = root.joinpath('assets.zip')
    with zipfile.ZipFile(file, mode='w', compression=zipfile.ZIP_STORED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return file


class TestZipReader:
    """Tests for ZipReader archive reading"""

    def test_iter_files_and_read(self, fs, root):
        """Every file member is listed and its content is read"""
        file = make_archive(fs, root, {
            'a.bin': b'hello',
            'b.bin': b'world!',
        })

        with ZipReader(file) as reader:
            members = list(reader.iter_files())
            assert [member.name for member in members] == ['a.bin', 'b.bin']
            assert [member.size for member in members] == [5, 6]
            assert members[0].encrypted is False
            assert members[0].read() == b'hello'
            assert members[1].read() == b'world!'

    def test_iter_files_skips_directories(self, fs, root):
        """Directory entries are not yielded"""
        file = make_archive(fs, root, {
            'folder/': b'',
            'a.bin': b'hello',
        })

        with ZipReader(file) as reader:
            assert [member.name for member in reader.iter_files()] == ['a.bin']

    def test_member_read_refuses_content_larger_than_limit(self, fs, root):
        """A member holding more bytes than the limit is refused"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        with ZipReader(file) as reader:
            member = next(reader.iter_files())
            assert member.read(4) is None

    def test_member_read_refuses_when_budget_too_small(self, fs, root):
        """A member that does not fit the remaining budget is not read"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        with ZipReader(file, budget=4) as reader:
            member = next(reader.iter_files())
            assert member.read() is None
            assert reader.budget == 0
            assert reader.exhausted is True

    def test_member_read_charges_budget(self, fs, root):
        """The bytes read are subtracted from the budget"""
        file = make_archive(fs, root, {
            'a.bin': b'hello',
            'b.bin': b'world!',
        })

        with ZipReader(file, budget=12) as reader:
            members = list(reader.iter_files())
            assert members[0].read() == b'hello'
            assert reader.budget == 7
            assert reader.exhausted is False
            assert members[1].read() == b'world!'
            assert reader.budget == 1

    def test_member_read_charges_budget_when_oversized(self, fs, root):
        """A member refused for its size still spends the bytes decompressed"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        with ZipReader(file, budget=10) as reader:
            member = next(reader.iter_files())
            assert member.read(4) is None
            assert reader.budget == 5
            assert reader.exhausted is False

    def test_exhausted_without_budget(self, fs, root):
        """A reader without a budget is never exhausted"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        reader = ZipReader(file)
        assert reader.exhausted is False

    def test_iter_files_requires_open_archive(self, fs, root):
        """Iterating outside the context raises RuntimeError"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        reader = ZipReader(file)
        with pytest.raises(RuntimeError, match='is not open'):
            list(reader.iter_files())

    def test_archive_closed_after_context(self, fs, root):
        """The archive is closed when the context exits"""
        file = make_archive(fs, root, {'a.bin': b'hello'})

        reader = ZipReader(file)
        with reader:
            assert reader.archive is not None
        assert reader.archive is None

    def test_missing_archive(self, fs, root):
        """A missing archive raises FileNotFoundError"""
        with pytest.raises(FileNotFoundError):
            with ZipReader(root.joinpath('missing.zip')):
                pass

    def test_invalid_archive(self, fs, root):
        """A file that is not a zip archive raises BadZipFile"""
        file = root.joinpath('not-a-zip.zip')
        fs.create_file(file, contents=b'not a zip archive')

        with pytest.raises(zipfile.BadZipFile):
            with ZipReader(file):
                pass
