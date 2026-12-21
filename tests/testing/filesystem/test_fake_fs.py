"""
Tests for alasio/testing/filesystem/fake_fs.py.

The FakeFilesystem class and the mocked os / builtins functions.
"""
import _io
import builtins
import errno
import io
import os
import stat as statmod
import subprocess
import sys

import pytest

from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_read_bytes
from alasio.testing.filesystem import FakeDir, FakeFile, FakeFilesystem, fs  # noqa: F401
from alasio.testing.filesystem.base import IS_WINDOWS as FS_IS_WINDOWS
from alasio.testing.filesystem.fake_fs import FD_BASE
from tests.testing.filesystem.conftest import join

FILE = os.path.abspath(__file__)


class TestCreateFile:
    """create_file(), create_dir() and the get_object family."""

    def test_create_file_str_contents(self, fs):
        """str contents should be encoded with the encoding."""
        file = fs.create_file(join(fs, 'a.txt'), contents='你好', encoding='utf-8')
        assert file.content == '你好'.encode('utf-8')

    def test_create_file_default_encoding(self, fs):
        """str contents should default to utf-8."""
        file = fs.create_file(join(fs, 'a.txt'), contents='hello')
        assert file.content == b'hello'

    def test_create_file_auto_parents(self, fs):
        """Parent directories should be created automatically."""
        fs.create_file(join(fs, 'a', 'b', 'c.txt'))
        assert fs.isdir(join(fs, 'a'))
        assert fs.isdir(join(fs, 'a', 'b'))
        assert fs.isfile(join(fs, 'a', 'b', 'c.txt'))

    def test_create_file_exists(self, fs):
        """Creating an existing file should raise FileExistsError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(FileExistsError):
            fs.create_file(join(fs, 'a.txt'))

    def test_create_file_over_dir(self, fs):
        """Creating a file over a directory should raise IsADirectoryError."""
        fs.create_dir(join(fs, 'folder'))
        with pytest.raises(IsADirectoryError):
            fs.create_file(join(fs, 'folder'))

    def test_create_file_parent_is_file(self, fs):
        """A file parent should raise NotADirectoryError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            fs.create_file(join(fs, 'a.txt', 'b.txt'))

    def test_create_file_bad_contents(self, fs):
        """Non str / bytes contents should raise TypeError."""
        with pytest.raises(TypeError):
            fs.create_file(join(fs, 'a.txt'), contents=123)

    def test_create_dir(self, fs):
        """create_dir() should create the directory and its parents."""
        folder = fs.create_dir(join(fs, 'a', 'b'))
        assert folder.path == join(fs, 'a', 'b')
        assert fs.isdir(join(fs, 'a', 'b'))

    def test_create_dir_exists(self, fs):
        """Creating an existing directory should raise FileExistsError."""
        fs.create_dir(join(fs, 'folder'))
        with pytest.raises(FileExistsError):
            fs.create_dir(join(fs, 'folder'))

    def test_get_object(self, fs):
        """get_object() should return the record of a file or directory."""
        fs.create_file(join(fs, 'a.txt'))
        fs.create_dir(join(fs, 'folder'))
        assert isinstance(fs.get_object(join(fs, 'a.txt')), FakeFile)
        assert isinstance(fs.get_object(join(fs, 'folder')), FakeDir)
        with pytest.raises(FileNotFoundError):
            fs.get_object(join(fs, 'missing'))

    def test_get_file_get_dir(self, fs):
        """get_file() / get_dir() should type check the path."""
        fs.create_file(join(fs, 'a.txt'))
        fs.create_dir(join(fs, 'folder'))
        assert isinstance(fs.get_file(join(fs, 'a.txt')), FakeFile)
        assert isinstance(fs.get_dir(join(fs, 'folder')), FakeDir)
        with pytest.raises(FileNotFoundError):
            fs.get_file(join(fs, 'folder'))
        with pytest.raises(FileNotFoundError):
            fs.get_dir(join(fs, 'a.txt'))

    def test_remove_file(self, fs):
        """remove() should delete a file."""
        fs.create_file(join(fs, 'a.txt'))
        fs.remove(join(fs, 'a.txt'))
        assert not fs.exists(join(fs, 'a.txt'))

    def test_remove_empty_dir(self, fs):
        """remove() should delete an empty directory."""
        fs.create_dir(join(fs, 'folder'))
        fs.remove(join(fs, 'folder'))
        assert not fs.exists(join(fs, 'folder'))

    def test_remove_nonempty_dir(self, fs):
        """remove() of a non-empty directory should raise OSError."""
        fs.create_file(join(fs, 'folder', 'a.txt'))
        with pytest.raises(OSError):
            fs.remove(join(fs, 'folder'))

    def test_remove_missing(self, fs):
        """remove() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            fs.remove(join(fs, 'missing'))

    def test_rmtree(self, fs):
        """rmtree() should recursively remove a directory."""
        fs.create_file(join(fs, 'folder', 'a', 'b.txt'))
        fs.create_file(join(fs, 'folder', 'c.txt'))
        fs.rmtree(join(fs, 'folder'))
        assert not fs.exists(join(fs, 'folder'))
        assert 'folder' not in fs.listdir(fs.root_dir.path)

    def test_rmtree_file(self, fs):
        """rmtree() should remove a single file too."""
        fs.create_file(join(fs, 'a.txt'))
        fs.rmtree(join(fs, 'a.txt'))
        assert not fs.exists(join(fs, 'a.txt'))

    def test_rmtree_removes_symlinks(self, fs):
        """rmtree() should remove the symlinks under the directory."""
        fs.create_file(join(fs, 'target.txt'), contents='data')
        fs.create_file(join(fs, 'folder', 'a.txt'))
        fs.create_symlink(join(fs, 'folder', 'link'), join(fs, 'target.txt'))
        fs.create_symlink(join(fs, 'folder', 'dangling'), join(fs, 'missing.txt'))
        fs.create_symlink(join(fs, 'folder', 'sub', 'link'), join(fs, 'target.txt'))
        fs.rmtree(join(fs, 'folder'))
        assert not fs.exists(join(fs, 'folder'))
        assert not os.path.lexists(join(fs, 'folder', 'link'))
        assert not os.path.lexists(join(fs, 'folder', 'dangling'))
        assert not os.path.lexists(join(fs, 'folder', 'sub', 'link'))
        assert list(fs._symlinks) == []
        # the link targets outside the folder are untouched
        assert open(join(fs, 'target.txt')).read() == 'data'

    def test_rmtree_does_not_remove_links_outside(self, fs):
        """rmtree() should keep a symlink to the removed folder."""
        fs.create_file(join(fs, 'folder', 'a.txt'))
        fs.create_symlink(join(fs, 'link'), join(fs, 'folder'))
        fs.rmtree(join(fs, 'folder'))
        assert os.path.islink(join(fs, 'link'))
        assert os.readlink(join(fs, 'link')) == join(fs, 'folder')


class TestOpenModes:
    """The open() mode handling."""

    def test_read_default(self, fs):
        """open() should default to text read mode."""
        fs.create_file(join(fs, 'a.txt'), contents='hello')
        with open(join(fs, 'a.txt')) as f:
            assert f.read() == 'hello'
            assert f.mode == 'r'

    def test_read_missing(self, fs):
        """Reading a missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            open(join(fs, 'missing.txt'))

    def test_write_creates(self, fs):
        """Write mode should create the file in an existing directory."""
        fs.create_dir(join(fs, 'a'))
        with open(join(fs, 'a', 'b.txt'), 'w') as f:
            f.write('data')
        assert file_read_bytes(join(fs, 'a', 'b.txt')) == b'data'

    def test_write_missing_parent(self, fs):
        """Write mode without a parent directory should raise, like the real os."""
        with pytest.raises(FileNotFoundError):
            open(join(fs, 'a', 'b.txt'), 'w')
        assert not fs.exists(join(fs, 'a'))

    def test_append_missing_parent(self, fs):
        """Append mode without a parent directory should raise."""
        with pytest.raises(FileNotFoundError):
            open(join(fs, 'a', 'b.txt'), 'a')

    def test_exclusive_missing_parent(self, fs):
        """Exclusive mode without a parent directory should raise."""
        with pytest.raises(FileNotFoundError):
            open(join(fs, 'a', 'b.txt'), 'x')

    def test_write_parent_is_file(self, fs):
        """A parent path that is a file should raise like the real os."""
        fs.create_file(join(fs, 'a.txt'))
        # Windows reports a path through a file as a missing path
        with pytest.raises(NotADirectoryError):
            open(join(fs, 'a.txt', 'b.txt'), 'w')
        with pytest.raises(NotADirectoryError):
            open(join(fs, 'a.txt', 'b.txt'), 'x')

    def test_write_file_in_middle(self, fs):
        """A file in the middle of the path should raise like the real os."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            open(join(fs, 'a.txt', 'missing', 'b.txt'), 'w')

    def test_write_truncates(self, fs):
        """Write mode should truncate the existing file at open."""
        fs.create_file(join(fs, 'a.txt'), contents='old')
        with open(join(fs, 'a.txt'), 'w') as f:
            f.write('new')
        assert open(join(fs, 'a.txt')).read() == 'new'

    def test_write_truncates_updates_mtime(self, fs):
        """Write mode truncating a non-empty file should update mtime."""
        fs.create_file(join(fs, 'a.txt'), contents='old')
        os.utime(join(fs, 'a.txt'), (111.0, 222.0))
        with open(join(fs, 'a.txt'), 'w') as f:
            pass
        assert os.stat(join(fs, 'a.txt')).st_mtime > 222.0

    def test_write_truncates_empty_file_keeps_mtime(self, fs):
        """Write mode on an already empty file should leave mtime unchanged."""
        fs.create_file(join(fs, 'a.txt'), contents='')
        os.utime(join(fs, 'a.txt'), (111.0, 222.0))
        with open(join(fs, 'a.txt'), 'w') as f:
            pass
        assert os.stat(join(fs, 'a.txt')).st_mtime == 222.0

    def test_append_does_not_update_mtime_on_open(self, fs):
        """Opening an existing file in append mode should not update mtime."""
        fs.create_file(join(fs, 'a.txt'), contents='old')
        os.utime(join(fs, 'a.txt'), (111.0, 222.0))
        with open(join(fs, 'a.txt'), 'a'):
            pass
        assert os.stat(join(fs, 'a.txt')).st_mtime == 222.0

    def test_append(self, fs):
        """Append mode should write at the end."""
        fs.create_file(join(fs, 'a.txt'), contents='line1\n')
        with open(join(fs, 'a.txt'), 'a') as f:
            f.write('line2\n')
        assert open(join(fs, 'a.txt')).read() == 'line1\nline2\n'

    def test_append_creates(self, fs):
        """Append mode should create a missing file."""
        with open(join(fs, 'a.txt'), 'a') as f:
            f.write('data')
        assert open(join(fs, 'a.txt')).read() == 'data'

    def test_exclusive_creates(self, fs):
        """Exclusive mode should create a missing file."""
        with open(join(fs, 'a.txt'), 'x') as f:
            f.write('data')
        assert open(join(fs, 'a.txt')).read() == 'data'

    def test_exclusive_exists(self, fs):
        """Exclusive mode on an existing file should raise FileExistsError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(FileExistsError):
            open(join(fs, 'a.txt'), 'x')

    def test_read_write_plus(self, fs):
        """r+ should read and write at the position."""
        fs.create_file(join(fs, 'a.txt'), contents='hello')
        with open(join(fs, 'a.txt'), 'r+') as f:
            assert f.read() == 'hello'
        with open(join(fs, 'a.txt'), 'r+') as f:
            f.write('X')
            f.seek(0)
            assert f.read() == 'Xello'

    def test_write_read_plus(self, fs):
        """w+ should truncate and allow reading back."""
        with open(join(fs, 'a.txt'), 'w+') as f:
            f.write('data')
            f.seek(0)
            assert f.read() == 'data'

    def test_binary_mode(self, fs):
        """Binary mode should read and write bytes."""
        with open(join(fs, 'a.bin'), 'wb') as f:
            f.write(b'\x00\x01\xff')
        with open(join(fs, 'a.bin'), 'rb') as f:
            assert f.read() == b'\x00\x01\xff'
            assert f.encoding is None

    def test_buffering_ignored(self, fs):
        """buffering=0 should be accepted like file_read_bytes uses."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        with open(join(fs, 'a.bin'), 'rb', buffering=0) as f:
            assert f.read() == b'data'

    def test_open_dir(self, fs):
        """Opening a directory should raise IsADirectoryError."""
        fs.create_dir(join(fs, 'folder'))
        with pytest.raises(IsADirectoryError):
            open(join(fs, 'folder'))
        with pytest.raises(IsADirectoryError):
            open(join(fs, 'folder'), 'rb')

    def test_invalid_mode(self, fs):
        """An invalid mode should raise ValueError."""
        with pytest.raises(ValueError):
            open(join(fs, 'a.txt'), 'q')
        with pytest.raises(ValueError):
            open(join(fs, 'a.txt'), '')

    def test_pathstr_path(self, fs):
        """PathStr paths should be accepted by open()."""
        fs.create_file(join(fs, 'a.txt'), contents='hello')
        path = PathStr.new(join(fs, 'a.txt'))
        with open(path) as f:
            assert f.read() == 'hello'

    def test_closefd_false_with_path(self, fs):
        """closefd=False with a path should raise ValueError like the real os."""
        fs.create_file(join(fs, 'a.txt'), contents='x')
        with pytest.raises(ValueError):
            open(join(fs, 'a.txt'), 'rb', closefd=False)


class TestOsPath:
    """The mocked os.path functions."""

    def test_exists(self, fs):
        """os.path.exists() should work for files and directories."""
        fs.create_file(join(fs, 'a.txt'))
        fs.create_dir(join(fs, 'folder'))
        assert os.path.exists(join(fs, 'a.txt'))
        assert os.path.exists(join(fs, 'folder'))
        assert not os.path.exists(join(fs, 'missing'))

    def test_isfile_isdir(self, fs):
        """os.path.isfile() and isdir() should distinguish the types."""
        fs.create_file(join(fs, 'a.txt'))
        fs.create_dir(join(fs, 'folder'))
        assert os.path.isfile(join(fs, 'a.txt'))
        assert not os.path.isdir(join(fs, 'a.txt'))
        assert os.path.isdir(join(fs, 'folder'))
        assert not os.path.isfile(join(fs, 'folder'))
        assert not os.path.isfile(join(fs, 'missing'))
        assert not os.path.isdir(join(fs, 'missing'))

    def test_islink(self, fs):
        """os.path.islink() should be False for files and missing paths."""
        fs.create_file(join(fs, 'a.txt'))
        assert not os.path.islink(join(fs, 'a.txt'))
        assert not os.path.islink(join(fs, 'missing'))

    def test_lexists(self, fs):
        """os.path.lexists() should match exists() without links."""
        fs.create_file(join(fs, 'a.txt'))
        assert os.path.lexists(join(fs, 'a.txt'))
        assert not os.path.lexists(join(fs, 'missing'))

    def test_getsize(self, fs):
        """os.path.getsize() should return the content length."""
        fs.create_file(join(fs, 'a.txt'), contents='hello')
        assert os.path.getsize(join(fs, 'a.txt')) == 5
        with pytest.raises(FileNotFoundError):
            os.path.getsize(join(fs, 'missing'))

    def test_stat(self, fs):
        """os.stat() should return the record stat."""
        fs.create_file(join(fs, 'a.txt'), contents='hello', st_mode=0o100600)
        st = os.stat(join(fs, 'a.txt'))
        assert statmod.S_ISREG(st.st_mode)
        assert st.st_size == 5
        assert st.st_mode & 0o7777 == 0o600

    def test_stat_dir(self, fs):
        """os.stat() of a directory should report a directory."""
        fs.create_dir(join(fs, 'folder'))
        assert statmod.S_ISDIR(os.stat(join(fs, 'folder')).st_mode)

    def test_stat_missing(self, fs):
        """os.stat() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.stat(join(fs, 'missing'))

    def test_relative_paths(self, fs):
        """Relative paths should be resolved against the fake cwd."""
        folder = join(fs, 'cwd')
        os.makedirs(folder, exist_ok=True)
        os.chdir(folder)
        fs.create_file('a.txt', contents='x')
        assert os.path.exists('a.txt')
        assert os.path.isfile('a.txt')
        assert os.path.exists(join(fs, 'cwd', 'a.txt'))
        assert os.path.isdir('.')
        assert os.path.exists('..')


class TestSymlink:
    """Tests for symbolic link support."""

    def test_create_and_islink(self, fs):
        """create_symlink() should create a link reported by islink()."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        fs.create_symlink(join(fs, 'link'), join(fs, 'a.txt'))
        assert os.path.islink(join(fs, 'link'))
        assert not os.path.islink(join(fs, 'a.txt'))

    def test_os_symlink(self, fs):
        """os.symlink() should create a link and os.readlink() read it."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        assert os.path.islink(join(fs, 'link'))
        assert os.readlink(join(fs, 'link')) == join(fs, 'a.txt')

    def test_symlink_relative_target(self, fs):
        """Relative targets should be stored as-is, like the real os."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink('a.txt', join(fs, 'link'))
        assert os.readlink(join(fs, 'link')) == 'a.txt'

    def test_symlink_exists(self, fs):
        """os.symlink() on an existing path should raise FileExistsError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(FileExistsError):
            os.symlink(join(fs, 'a.txt'), join(fs, 'a.txt'))

    def test_symlink_missing_parent(self, fs):
        """os.symlink() without a parent directory should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.symlink(join(fs, 'a.txt'), join(fs, 'missing', 'link'))

    def test_symlink_parent_is_file(self, fs):
        """os.symlink() through a file should raise like the real os."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.symlink(join(fs, 'a.txt'), join(fs, 'a.txt', 'link'))

    def test_readlink_not_link(self, fs):
        """os.readlink() on a regular file should raise OSError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(OSError):
            os.readlink(join(fs, 'a.txt'))

    def test_readlink_missing(self, fs):
        """os.readlink() on a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.readlink(join(fs, 'missing'))

    def test_exists_follows(self, fs):
        """exists() should follow the link to the target."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        assert os.path.exists(join(fs, 'link'))
        assert os.path.isfile(join(fs, 'link'))
        assert not os.path.isdir(join(fs, 'link'))

    def test_exists_dangling(self, fs):
        """exists() of a dangling link should be False, lexists() True."""
        os.symlink(join(fs, 'missing.txt'), join(fs, 'link'))
        assert not os.path.exists(join(fs, 'link'))
        assert not os.path.isfile(join(fs, 'link'))
        assert os.path.lexists(join(fs, 'link'))

    def test_link_to_dir(self, fs):
        """A link to a directory should report isdir() and not isfile()."""
        fs.create_dir(join(fs, 'folder'))
        os.symlink(join(fs, 'folder'), join(fs, 'link'))
        assert os.path.isdir(join(fs, 'link'))
        assert not os.path.isfile(join(fs, 'link'))

    def test_stat_follows(self, fs):
        """stat() should follow the link, lstat() returns the link itself."""
        fs.create_file(join(fs, 'a.txt'), contents=b'data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        st = os.stat(join(fs, 'link'))
        assert statmod.S_ISREG(st.st_mode)
        assert st.st_size == 4
        lst = os.lstat(join(fs, 'link'))
        assert statmod.S_ISLNK(lst.st_mode)
        assert lst.st_size == len(join(fs, 'a.txt'))
        assert os.stat(join(fs, 'link'), follow_symlinks=False).st_mode == lst.st_mode

    def test_stat_dangling(self, fs):
        """stat() of a dangling link should raise FileNotFoundError."""
        os.symlink(join(fs, 'missing.txt'), join(fs, 'link'))
        with pytest.raises(FileNotFoundError):
            os.stat(join(fs, 'link'))
        # lstat still works on the link itself
        assert statmod.S_ISLNK(os.lstat(join(fs, 'link')).st_mode)

    def test_chained_links(self, fs):
        """Links to links should resolve through the chain."""
        fs.create_file(join(fs, 'a.txt'), contents=b'data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link1'))
        os.symlink(join(fs, 'link1'), join(fs, 'link2'))
        assert os.path.isfile(join(fs, 'link2'))
        assert os.path.getsize(join(fs, 'link2')) == 4
        assert os.path.islink(join(fs, 'link1'))
        assert os.path.islink(join(fs, 'link2'))

    def test_link_loop(self, fs):
        """A symlink loop should raise OSError on follow."""
        os.symlink(join(fs, 'b'), join(fs, 'a'))
        os.symlink(join(fs, 'a'), join(fs, 'b'))
        with pytest.raises(OSError) as exc:
            os.stat(join(fs, 'a'))
        assert exc.value.errno == errno.ELOOP

    def test_realpath(self, fs):
        """realpath() should resolve the link to the canonical path."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        assert os.path.realpath(join(fs, 'link')) == join(fs, 'a.txt')
        assert os.path.realpath(join(fs, 'a.txt')) == join(fs, 'a.txt')

    def test_realpath_relative_target(self, fs):
        """realpath() should resolve relative targets against the link dir."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink('a.txt', join(fs, 'link'))
        assert os.path.realpath(join(fs, 'link')) == join(fs, 'a.txt')

    def test_realpath_relative_dotdot_target(self, fs):
        """A relative target may climb out of the directory of the link."""
        fs.create_dir(join(fs, 'dir'))
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink('../a.txt', join(fs, 'dir', 'link'))
        assert os.path.realpath(join(fs, 'dir', 'link')) == join(fs, 'a.txt')

    @pytest.mark.skipif(not FS_IS_WINDOWS, reason='backslash is a separator on Windows only')
    def test_realpath_windows_target(self, fs):
        """The backslashes of a target written on Windows are separators."""
        fs.create_file(join(fs, 'sub', 'a.txt'), contents='data')
        os.symlink('sub\\a.txt', join(fs, 'link'))
        assert os.path.realpath(join(fs, 'link')) == join(fs, 'sub', 'a.txt')

    def test_realpath_dotdot(self, fs):
        """'..' should collapse on the resolved prefix, after the link."""
        fs.create_dir(join(fs, 'folder'))
        os.symlink(join(fs, 'folder'), join(fs, 'link'))
        # link/.. is the parent of the target directory, not of the link
        assert os.path.realpath(join(fs, 'link', '..')) == fs.root_dir.path

    def test_realpath_dangling(self, fs):
        """realpath() of a dangling link returns the target path."""
        os.symlink(join(fs, 'missing.txt'), join(fs, 'link'))
        assert os.path.realpath(join(fs, 'link')) == join(fs, 'missing.txt')

    def test_realpath_no_link(self, fs):
        """realpath() without links should collapse '..' only."""
        assert os.path.realpath(join(fs, 'a', '..', 'b')) == join(fs, 'b')

    def test_open_follows(self, fs):
        """open() should follow the link to the target file."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        with open(join(fs, 'link')) as f:
            assert f.read() == 'data'

    def test_open_write_follows(self, fs):
        """Writing through a link should modify the target file."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        with open(join(fs, 'link'), 'w') as f:
            f.write('new')
        with open(join(fs, 'a.txt')) as f:
            assert f.read() == 'new'

    def test_open_dangling(self, fs):
        """Reading a dangling link should raise FileNotFoundError."""
        os.symlink(join(fs, 'missing.txt'), join(fs, 'link'))
        with pytest.raises(FileNotFoundError):
            open(join(fs, 'link'))

    def test_unlink_removes_link_only(self, fs):
        """unlink() should remove the link, never the target."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        os.unlink(join(fs, 'link'))
        assert not os.path.islink(join(fs, 'link'))
        assert os.path.isfile(join(fs, 'a.txt'))

    def test_rmtree_removes_link_only(self, fs):
        """fs.rmtree() of a link should remove the link only."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        fs.rmtree(join(fs, 'link'))
        assert not os.path.islink(join(fs, 'link'))
        assert os.path.isfile(join(fs, 'a.txt'))

    def test_rename_link(self, fs):
        """rename() should move the link itself."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        os.rename(join(fs, 'link'), join(fs, 'link2'))
        assert os.path.islink(join(fs, 'link2'))
        assert os.readlink(join(fs, 'link2')) == join(fs, 'a.txt')
        assert not os.path.exists(join(fs, 'link'))

    def test_rename_dir_moves_links(self, fs):
        """rename() of a directory should move the links under it."""
        fs.create_file(join(fs, 'outside', 'target.txt'), contents='data')
        fs.create_file(join(fs, 'd1', 'a.txt'), contents='local')
        os.symlink('a.txt', join(fs, 'd1', 'rel_link'))
        os.symlink(join(fs, 'outside', 'target.txt'), join(fs, 'd1', 'abs_link'))
        fs.create_file(join(fs, 'd1', 'sub', 'b.txt'), contents='nested')
        os.symlink('b.txt', join(fs, 'd1', 'sub', 'nested_link'))
        os.rename(join(fs, 'd1'), join(fs, 'd2'))
        assert not os.path.lexists(join(fs, 'd1'))
        assert os.path.islink(join(fs, 'd2', 'rel_link'))
        assert os.readlink(join(fs, 'd2', 'rel_link')) == 'a.txt'
        assert open(join(fs, 'd2', 'rel_link')).read() == 'local'
        assert os.path.islink(join(fs, 'd2', 'abs_link'))
        assert os.readlink(join(fs, 'd2', 'abs_link')) == join(fs, 'outside', 'target.txt')
        assert open(join(fs, 'd2', 'abs_link')).read() == 'data'
        assert os.path.islink(join(fs, 'd2', 'sub', 'nested_link'))
        assert os.readlink(join(fs, 'd2', 'sub', 'nested_link')) == 'b.txt'
        assert open(join(fs, 'd2', 'sub', 'nested_link')).read() == 'nested'
        assert 'rel_link' in os.listdir(join(fs, 'd2'))
        assert 'nested_link' in os.listdir(join(fs, 'd2', 'sub'))
        assert [key for key in fs._symlinks if key.startswith(join(fs, 'd1'))] == []

    def test_replace_dir_moves_links(self, fs):
        """replace() of a directory should move the links under it."""
        fs.create_file(join(fs, 'd1', 'a.txt'), contents='local')
        os.symlink('a.txt', join(fs, 'd1', 'link'))
        os.replace(join(fs, 'd1'), join(fs, 'd2'))
        assert os.path.islink(join(fs, 'd2', 'link'))
        assert open(join(fs, 'd2', 'link')).read() == 'local'
        assert [key for key in fs._symlinks if key.startswith(join(fs, 'd1'))] == []

    def test_rename_file_over_symlink(self, fs):
        """rename() of a file over a symlink should replace the link."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        fs.create_file(join(fs, 'src.txt'), contents='new')
        os.symlink(join(fs, 'a.txt'), join(fs, 'dst.txt'))
        os.rename(join(fs, 'src.txt'), join(fs, 'dst.txt'))
        assert not os.path.islink(join(fs, 'dst.txt'))
        assert os.path.isfile(join(fs, 'dst.txt'))
        assert open(join(fs, 'dst.txt')).read() == 'new'
        assert not os.path.exists(join(fs, 'src.txt'))
        # the old link target is untouched
        assert open(join(fs, 'a.txt')).read() == 'data'

    def test_replace_file_over_symlink(self, fs):
        """replace() of a file over a symlink should replace the link."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        fs.create_file(join(fs, 'src.txt'), contents='new')
        os.symlink(join(fs, 'a.txt'), join(fs, 'dst.txt'))
        os.replace(join(fs, 'src.txt'), join(fs, 'dst.txt'))
        assert not os.path.islink(join(fs, 'dst.txt'))
        assert os.path.isfile(join(fs, 'dst.txt'))
        assert open(join(fs, 'dst.txt')).read() == 'new'
        # the old link target is untouched
        assert open(join(fs, 'a.txt')).read() == 'data'

    def test_rename_file_over_dangling_symlink(self, fs):
        """rename() of a file over a dangling link should replace the link."""
        fs.create_file(join(fs, 'src.txt'), contents='new')
        os.symlink(join(fs, 'missing.txt'), join(fs, 'dst.txt'))
        os.rename(join(fs, 'src.txt'), join(fs, 'dst.txt'))
        assert not os.path.islink(join(fs, 'dst.txt'))
        assert open(join(fs, 'dst.txt')).read() == 'new'

    def test_rename_symlink_over_symlink(self, fs):
        """rename() of a symlink over another symlink should replace the target entry."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'src_link'))
        os.symlink(join(fs, 'missing.txt'), join(fs, 'dst_link'))
        os.rename(join(fs, 'src_link'), join(fs, 'dst_link'))
        assert os.path.islink(join(fs, 'dst_link'))
        assert os.readlink(join(fs, 'dst_link')) == join(fs, 'a.txt')
        assert not os.path.lexists(join(fs, 'src_link'))

    def test_rename_dir_over_symlink(self, fs):
        """A folder never replaces a symlink, POSIX says ENOTDIR."""
        fs.create_file(join(fs, 'srcdir', 'a.txt'), contents='x')
        os.symlink(join(fs, 'srcdir'), join(fs, 'dst'))
        with pytest.raises(NotADirectoryError):
            os.rename(join(fs, 'srcdir'), join(fs, 'dst'))
        assert os.path.islink(join(fs, 'dst'))
        assert os.path.isdir(join(fs, 'srcdir'))

    def test_replace_dir_over_symlink(self, fs):
        """replace() of a folder over a symlink should raise ENOTDIR."""
        fs.create_file(join(fs, 'srcdir', 'a.txt'), contents='x')
        os.symlink(join(fs, 'srcdir'), join(fs, 'dst'))
        with pytest.raises(NotADirectoryError):
            os.replace(join(fs, 'srcdir'), join(fs, 'dst'))
        assert os.path.islink(join(fs, 'dst'))
        assert os.path.isdir(join(fs, 'srcdir'))

    def test_listdir_includes_links(self, fs):
        """listdir() should include symlink names."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        names = os.listdir(fs.root_dir.path)
        assert 'link' in names
        assert 'a.txt' in names

    def test_scandir_link_entry(self, fs):
        """scandir() should report the link with is_symlink()."""
        fs.create_file(join(fs, 'a.txt'), contents=b'data')
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        with os.scandir(fs.root_dir.path) as entries:
            link_entry = [e for e in entries if e.is_symlink()][0]
        assert link_entry.name == 'link'
        assert link_entry.is_file()
        assert not link_entry.is_dir()
        assert not link_entry.is_file(follow_symlinks=False)
        assert link_entry.stat().st_size == 4
        assert statmod.S_ISLNK(link_entry.stat(follow_symlinks=False).st_mode)

    def test_chdir_through_link(self, fs):
        """chdir() should follow a link to a directory."""
        fs.create_dir(join(fs, 'folder'))
        os.symlink(join(fs, 'folder'), join(fs, 'link'))
        os.chdir(join(fs, 'link'))
        assert os.getcwd() == join(fs, 'folder')

    def test_mkdir_on_link(self, fs):
        """mkdir() on an existing link should raise FileExistsError."""
        fs.create_file(join(fs, 'a.txt'))
        os.symlink(join(fs, 'a.txt'), join(fs, 'link'))
        with pytest.raises(FileExistsError):
            os.mkdir(join(fs, 'link'))


class TestOsDir:
    """The mocked os directory functions."""

    def test_makedirs(self, fs):
        """os.makedirs() should create nested directories."""
        os.makedirs(join(fs, 'a', 'b'))
        assert os.path.isdir(join(fs, 'a', 'b'))
        assert os.path.isdir(join(fs, 'a'))

    def test_makedirs_exist_ok(self, fs):
        """os.makedirs(exist_ok=True) should not raise on an existing dir."""
        os.makedirs(join(fs, 'a'))
        os.makedirs(join(fs, 'a'), exist_ok=True)

    def test_makedirs_existing_raises(self, fs):
        """os.makedirs() on an existing dir should raise FileExistsError."""
        os.makedirs(join(fs, 'a'))
        with pytest.raises(FileExistsError):
            os.makedirs(join(fs, 'a'))

    def test_makedirs_parent_is_file(self, fs):
        """os.makedirs() through a file should raise like the real os."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.makedirs(join(fs, 'a.txt', 'b', 'c'))

    def test_mkdir(self, fs):
        """os.mkdir() should create a directory in an existing parent."""
        os.makedirs(join(fs, 'a'), exist_ok=True)
        os.mkdir(join(fs, 'a', 'b'))
        assert os.path.isdir(join(fs, 'a', 'b'))

    def test_mkdir_no_parent(self, fs):
        """os.mkdir() without a parent should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.mkdir(join(fs, 'a', 'b'))

    def test_mkdir_parent_is_file(self, fs):
        """os.mkdir() through a file should raise like the real os."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.mkdir(join(fs, 'a.txt', 'b'))

    def test_mkdir_exists(self, fs):
        """os.mkdir() on an existing path should raise FileExistsError."""
        os.mkdir(join(fs, 'a'))
        with pytest.raises(FileExistsError):
            os.mkdir(join(fs, 'a'))

    def test_rmdir(self, fs):
        """os.rmdir() should remove an empty directory."""
        os.mkdir(join(fs, 'a'))
        os.rmdir(join(fs, 'a'))
        assert not os.path.exists(join(fs, 'a'))

    def test_rmdir_nonempty(self, fs):
        """os.rmdir() of a non-empty directory should raise OSError."""
        os.mkdir(join(fs, 'a'))
        fs.create_file(join(fs, 'a', 'b.txt'))
        with pytest.raises(OSError):
            os.rmdir(join(fs, 'a'))

    def test_rmdir_missing(self, fs):
        """os.rmdir() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.rmdir(join(fs, 'missing'))

    def test_rmdir_file(self, fs):
        """os.rmdir() of a file should raise NotADirectoryError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.rmdir(join(fs, 'a.txt'))

    def test_unlink(self, fs):
        """os.unlink() should remove a file."""
        fs.create_file(join(fs, 'a.txt'))
        os.unlink(join(fs, 'a.txt'))
        assert not os.path.exists(join(fs, 'a.txt'))

    def test_unlink_missing(self, fs):
        """os.unlink() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.unlink(join(fs, 'missing'))

    def test_unlink_dir(self, fs):
        """os.unlink() of a directory should raise IsADirectoryError."""
        os.mkdir(join(fs, 'a'))
        with pytest.raises(IsADirectoryError):
            os.unlink(join(fs, 'a'))

    def test_remove_alias(self, fs):
        """os.remove() should behave like os.unlink()."""
        fs.create_file(join(fs, 'a.txt'))
        os.remove(join(fs, 'a.txt'))
        assert not os.path.exists(join(fs, 'a.txt'))

    def test_rename_file(self, fs):
        """os.rename() should move a file."""
        fs.create_file(join(fs, 'a.txt'), contents='data')
        os.rename(join(fs, 'a.txt'), join(fs, 'b.txt'))
        assert not os.path.exists(join(fs, 'a.txt'))
        assert open(join(fs, 'b.txt')).read() == 'data'

    def test_rename_dir(self, fs):
        """os.rename() should move a directory with its content."""
        fs.create_file(join(fs, 'a', 'b', 'c.txt'), contents='nested')
        os.rename(join(fs, 'a'), join(fs, 'd'))
        assert not os.path.exists(join(fs, 'a'))
        assert open(join(fs, 'd', 'b', 'c.txt')).read() == 'nested'
        assert os.path.isdir(join(fs, 'd', 'b'))

    def test_rename_missing(self, fs):
        """os.rename() of a missing source should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.rename(join(fs, 'missing'), join(fs, 'b.txt'))

    def test_replace_overwrites(self, fs):
        """os.replace() should replace the target file."""
        fs.create_file(join(fs, 'a.txt'), contents='new')
        fs.create_file(join(fs, 'b.txt'), contents='old')
        os.replace(join(fs, 'a.txt'), join(fs, 'b.txt'))
        assert not os.path.exists(join(fs, 'a.txt'))
        assert open(join(fs, 'b.txt')).read() == 'new'

    def test_replace_dir(self, fs):
        """os.replace() should move a directory."""
        fs.create_file(join(fs, 'a', 'c.txt'), contents='x')
        os.replace(join(fs, 'a'), join(fs, 'b'))
        assert open(join(fs, 'b', 'c.txt')).read() == 'x'

    def test_listdir(self, fs):
        """os.listdir() should return the sorted names."""
        fs.create_file(join(fs, 'dir', 'b.txt'))
        fs.create_file(join(fs, 'dir', 'a.txt'))
        os.mkdir(join(fs, 'dir', 'folder'))
        assert os.listdir(join(fs, 'dir')) == ['a.txt', 'b.txt', 'folder']

    def test_listdir_nested(self, fs):
        """os.listdir() should only return direct children."""
        fs.create_file(join(fs, 'a', 'b', 'c.txt'))
        assert os.listdir(join(fs, 'a')) == ['b']

    def test_listdir_missing(self, fs):
        """os.listdir() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.listdir(join(fs, 'missing'))

    def test_listdir_file(self, fs):
        """os.listdir() of a file should raise NotADirectoryError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.listdir(join(fs, 'a.txt'))

    def test_scandir(self, fs):
        """os.scandir() should yield entries with the cached information."""
        fs.create_file(join(fs, 'dir', 'a.txt'), contents='data')
        fs.create_file(join(fs, 'dir', 'b.txt'))
        os.mkdir(join(fs, 'dir', 'folder'))
        with os.scandir(join(fs, 'dir')) as entries:
            result = {entry.name: entry for entry in entries}
        assert set(result) == {'a.txt', 'b.txt', 'folder'}
        assert result['a.txt'].is_file()
        assert not result['a.txt'].is_dir()
        assert not result['a.txt'].is_symlink()
        assert result['folder'].is_dir()
        assert not result['folder'].is_file()
        assert statmod.S_IFMT(result['folder'].stat().st_mode) == statmod.S_IFDIR
        assert result['a.txt'].stat().st_size == 4
        assert result['a.txt'].path == join(fs, 'dir', 'a.txt')

    def test_scandir_missing(self, fs):
        """os.scandir() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.scandir(join(fs, 'missing'))

    def test_scandir_file(self, fs):
        """os.scandir() of a file should raise NotADirectoryError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.scandir(join(fs, 'a.txt'))


class TestRootScan:
    """Scanning the root, the root is its own prefix match but not its own child.

    A POSIX root is created explicitly with FakeFilesystem(cwd='/'), so the
    cases below run on every platform. On Windows a default root is a drive
    ("D:"), the root self reference only exists for "/".
    """

    def test_listdir_root(self):
        """os.listdir() of the root should not yield an empty name."""
        fs = FakeFilesystem(cwd='/')
        fs.create_file('/a.txt')
        fs.create_dir('/dir')
        assert fs.listdir('/') == ['a.txt', 'dir']

    def test_scandir_root(self):
        """os.scandir() of the root should not yield the root itself."""
        fs = FakeFilesystem(cwd='/')
        fs.create_file('/a.txt')
        fs.create_dir('/dir')
        entries = list(fs.scandir('/'))
        assert sorted(entry.name for entry in entries) == ['a.txt', 'dir']
        assert sorted(entry.path for entry in entries) == ['/a.txt', '/dir']

    def test_walk_root(self):
        """os.walk() of the root should walk the tree once and terminate."""
        with FakeFilesystem(cwd='/') as fs:
            fs.create_file('/proj/a.txt')
            fs.create_file('/proj/sub/b.txt')
            walked = [
                (root.replace('\\', '/'), dirs, files)
                for root, dirs, files in os.walk('/')
            ]
        assert walked == [
            ('/', ['proj'], []),
            ('/proj', ['sub'], ['a.txt']),
            ('/proj/sub', [], ['b.txt']),
        ]

    def test_default_cwd_is_the_root(self):
        """A fresh filesystem holds the root only, not the working directory."""
        fs = FakeFilesystem()
        assert fs.getcwd() == fs.root_dir.path
        assert fs.listdir(fs.root_dir.path) == []

    def test_chdir_under_root(self):
        """A cwd below the root works, an absolute path keeps the root."""
        with FakeFilesystem(cwd='/') as fs:
            fs.makedirs('/cwd')
            os.chdir('/cwd')
            fs.create_file('a.txt', contents='x')
            assert os.path.exists('/cwd/a.txt')
            assert os.path.exists('..')

    def test_remove_root(self):
        """remove() of the root should raise EBUSY, the root is never removed."""
        fs = FakeFilesystem(cwd='/')
        with pytest.raises(OSError) as exc_info:
            fs.remove('/')
        assert exc_info.value.errno == errno.EBUSY
        assert fs.isdir('/')

    def test_rmdir_root(self):
        """os.rmdir() of an empty root should raise EBUSY, not ENOTEMPTY."""
        with FakeFilesystem(cwd='/') as fs:
            with pytest.raises(OSError) as exc_info:
                os.rmdir('/')
        assert exc_info.value.errno == errno.EBUSY
        assert fs.isdir('/')


class TestOsFd:
    """The mocked low level fd functions os.open / write / close."""

    def test_os_open_create(self, fs):
        """os.open() with O_CREAT should create the file."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY, 0o644)
        assert isinstance(fd, int)
        assert os.path.exists(join(fs, 'a.bin'))
        os.close(fd)

    def test_os_open_missing(self, fs):
        """os.open() without O_CREAT on a missing file should raise."""
        with pytest.raises(FileNotFoundError):
            os.open(join(fs, 'a.bin'), os.O_WRONLY)

    def test_os_open_create_missing_parent(self, fs):
        """os.open() with O_CREAT without a parent directory should raise."""
        with pytest.raises(FileNotFoundError):
            os.open(join(fs, 'a', 'b.bin'), os.O_CREAT | os.O_WRONLY)
        assert not fs.exists(join(fs, 'a'))

    def test_os_open_create_parent_is_file(self, fs):
        """os.open() with O_CREAT through a file should raise like the real os."""
        fs.create_file(join(fs, 'a.bin'))
        with pytest.raises(NotADirectoryError):
            os.open(join(fs, 'a.bin', 'b.bin'), os.O_CREAT | os.O_WRONLY)

    def test_os_open_excl(self, fs):
        """os.open() with O_CREAT | O_EXCL should raise on an existing file."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        with pytest.raises(FileExistsError):
            os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_EXCL | os.O_WRONLY)

    def test_os_open_trunc(self, fs):
        """os.open() with O_TRUNC should truncate the file."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY | os.O_TRUNC)
        os.close(fd)
        assert os.path.getsize(join(fs, 'a.bin')) == 0

    def test_os_open_trunc_updates_mtime(self, fs):
        """os.open() with O_TRUNC should update mtime of a non-empty file."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        os.utime(join(fs, 'a.bin'), (111.0, 222.0))
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY | os.O_TRUNC)
        os.close(fd)
        assert os.stat(join(fs, 'a.bin')).st_mtime > 222.0

    def test_os_open_trunc_empty_file_keeps_mtime(self, fs):
        """os.open() with O_TRUNC on an empty file should leave mtime unchanged."""
        fs.create_file(join(fs, 'a.bin'), contents=b'')
        os.utime(join(fs, 'a.bin'), (111.0, 222.0))
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY | os.O_TRUNC)
        os.close(fd)
        assert os.stat(join(fs, 'a.bin')).st_mtime == 222.0

    def test_os_write_updates_mtime(self, fs):
        """os.write() should update mtime."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        os.utime(join(fs, 'a.bin'), (111.0, 222.0))
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY)
        try:
            os.write(fd, b'new')
        finally:
            os.close(fd)
        assert os.stat(join(fs, 'a.bin')).st_mtime > 222.0

    def test_os_write(self, fs):
        """os.write() should write to the fd."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY)
        assert os.write(fd, b'data') == 4
        os.close(fd)
        assert open(join(fs, 'a.bin'), 'rb').read() == b'data'

    def test_os_write_str(self, fs):
        """os.write() of a str should raise TypeError."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY)
        try:
            with pytest.raises(TypeError):
                os.write(fd, 'text')
        finally:
            os.close(fd)

    def test_os_write_to_readonly(self, fs):
        """os.write() of a read-only descriptor should raise EBADF."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        try:
            with pytest.raises(OSError) as exc_info:
                os.write(fd, b'x')
            assert exc_info.value.errno == errno.EBADF
        finally:
            os.close(fd)

    def test_os_read_from_writeonly(self, fs):
        """os.read() of a write-only descriptor should raise EBADF."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY)
        try:
            with pytest.raises(OSError) as exc_info:
                os.read(fd, 4)
            assert exc_info.value.errno == errno.EBADF
        finally:
            os.close(fd)

    def test_os_write_empty_keeps_mtime(self, fs):
        """os.write() of zero bytes should not update mtime."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        os.utime(join(fs, 'a.bin'), (111.0, 222.0))
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY)
        try:
            assert os.write(fd, b'') == 0
        finally:
            os.close(fd)
        assert os.stat(join(fs, 'a.bin')).st_mtime == 222.0

    def test_os_read(self, fs):
        """os.read() should read from the position of the fd."""
        fs.create_file(join(fs, 'a.bin'), contents=b'abcdef')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        try:
            assert os.read(fd, 4) == b'abcd'
            assert os.read(fd, 4) == b'ef'
            assert os.read(fd, 4) == b''
        finally:
            os.close(fd)

    def test_os_read_closed(self, fs):
        """os.read() of a closed fd should raise EBADF."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        os.close(fd)
        with pytest.raises(OSError) as exc_info:
            os.read(fd, 4)
        assert exc_info.value.errno == errno.EBADF

    def test_os_read_of_an_unhandled_fake_fd(self, fs):
        """A number the filesystem never handed out is treated as a closed fake fd."""
        with pytest.raises(OSError) as exc_info:
            os.read(FD_BASE, 4)
        assert exc_info.value.errno == errno.EBADF

    def test_os_read_negative_size(self, fs):
        """A negative size should raise EINVAL like the real os.read()."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        try:
            with pytest.raises(OSError) as exc_info:
                os.read(fd, -1)
            assert exc_info.value.errno == errno.EINVAL
        finally:
            os.close(fd)

    def test_os_read_of_a_process_fd(self, fs):
        """A descriptor of the process is read for real."""
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, b'data')
            assert os.read(read_fd, 4) == b'data'
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_os_open_append(self, fs):
        """os.open() with O_APPEND should write at the end."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY | os.O_APPEND)
        os.write(fd, b'new')
        os.close(fd)
        assert open(join(fs, 'a.bin'), 'rb').read() == b'oldnew'

    def test_os_write_append_advances_position(self, fs):
        """os.write() with O_APPEND should leave the position at the new end."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        fd = os.open(join(fs, 'a.bin'), os.O_RDWR | os.O_APPEND)
        try:
            assert os.write(fd, b'new') == 3
            assert os.read(fd, 1) == b''
        finally:
            os.close(fd)
        assert os.stat(join(fs, 'a.bin')).st_size == 6

    def test_os_close(self, fs):
        """os.close() should release the fd."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY)
        os.close(fd)
        with pytest.raises(OSError):
            os.close(fd)
        with pytest.raises(OSError):
            os.write(fd, b'x')

    def test_os_close_of_a_process_fd(self, fs):
        """A descriptor the fake filesystem did not hand out is closed for real."""
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        os.close(write_fd)
        # os.get_inheritable is not mocked, it asks the real descriptor table
        with pytest.raises(OSError):
            os.get_inheritable(write_fd)

    def test_os_write_of_a_process_fd(self, fs):
        """A descriptor the fake filesystem did not hand out is written for real."""
        read_fd, write_fd = os.pipe()
        try:
            assert os.write(write_fd, b'data') == 4
            # the read end belongs to the process, os.read serves it for real
            assert os.read(read_fd, 4) == b'data'
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_os_write_of_an_unhandled_fake_fd(self, fs):
        """A number the filesystem never handed out is treated as a closed fake fd."""
        with pytest.raises(OSError) as exc_info:
            os.write(FD_BASE, b'x')
        assert exc_info.value.errno == errno.EBADF

    def test_open_of_a_process_fd(self, fs):
        """A descriptor of the process is wrapped by the real open()."""
        read_fd, write_fd = os.pipe()
        try:
            with open(write_fd, 'wb', closefd=False) as f:
                f.write(b'data')
            with open(read_fd, 'rb', closefd=False) as f:
                assert f.read(4) == b'data'
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_open_of_an_unhandled_fake_fd(self, fs):
        """A number the filesystem never handed out can not be wrapped."""
        with pytest.raises(OSError) as exc_info:
            open(FD_BASE, 'rb')
        assert exc_info.value.errno == errno.EBADF

    def test_os_fsync(self, fs):
        """os.fsync() should be a no-op for a valid fd."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY)
        os.fsync(fd)
        os.close(fd)
        with pytest.raises(OSError):
            os.fsync(fd)

    def test_os_fsync_of_a_process_fd(self, fs):
        """A descriptor of the process is synced for real, not as a fake fd."""
        read_fd, write_fd = os.pipe()
        try:
            if FS_IS_WINDOWS:
                # fsync of a pipe is a successful no-op on windows
                os.fsync(write_fd)
            else:
                # the descriptor belongs to the process, so the fake filesystem
                # passes it to the real os.fsync() and the error is the one the
                # platform reports for a pipe: EINVAL on linux, ENOTSUP on macos.
                # EBADF here would mean the fake filesystem claimed a descriptor
                # it never handed out.
                with pytest.raises(OSError) as exc_info:
                    os.fsync(write_fd)
                assert exc_info.value.errno in (errno.EINVAL, errno.ENOTSUP)
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_os_fsync_of_an_unhandled_fake_fd(self, fs):
        """A number the filesystem never handed out is treated as a closed fake fd."""
        with pytest.raises(OSError) as exc_info:
            os.fsync(FD_BASE)
        assert exc_info.value.errno == errno.EBADF

    def test_os_fstat(self, fs):
        """os.fstat() should return the stat of the open file."""
        fd = os.open(join(fs, 'a.bin'), os.O_CREAT | os.O_WRONLY, 0o600)
        os.write(fd, b'data')
        st = os.fstat(fd)
        assert st.st_size == 4
        assert st.st_mode & 0o7777 == 0o600
        os.close(fd)
        with pytest.raises(OSError):
            os.fstat(fd)

    def test_os_fstat_of_a_process_fd(self, fs):
        """
        A descriptor of the process is stated for real.

        pytest's capture stats its own temp file with os.fstat() between two
        tests, a fake EBADF there breaks every test that follows.
        """
        read_fd, write_fd = os.pipe()
        try:
            write_stat = os.fstat(write_fd)
            read_stat = os.fstat(read_fd)
            # windows reports every pipe with the same padding record, the
            # type bit of a POSIX pipe is the one the real os reports
            if FS_IS_WINDOWS:
                assert write_stat == read_stat
            else:
                assert statmod.S_ISFIFO(write_stat.st_mode)
                assert statmod.S_ISFIFO(read_stat.st_mode)
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def test_os_fstat_of_an_unhandled_fake_fd(self, fs):
        """A number the filesystem never handed out is treated as a closed fake fd."""
        with pytest.raises(OSError) as exc_info:
            os.fstat(FD_BASE)
        assert exc_info.value.errno == errno.EBADF


class TestOpenFd:
    """open() wrapping a descriptor of the fake filesystem."""

    def test_wrap_os_open_read(self, fs):
        """open(fd) should wrap a descriptor returned by os.open()."""
        fs.create_file(join(fs, 'a.bin'), contents=b'0123456789')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        with open(fd, 'rb') as f:
            assert f.mode == 'rb'
            assert f.fileno() == fd
            assert f.read(4) == b'0123'
            assert f.read() == b'456789'
            assert f.tell() == 10
        # closing the file object closes the descriptor
        with pytest.raises(OSError) as exc_info:
            os.fstat(fd)
        assert exc_info.value.errno == errno.EBADF

    def test_wrap_shares_position(self, fs):
        """The file object and the descriptor should share the position."""
        fs.create_file(join(fs, 'a.bin'), contents=b'0123456789')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        with open(fd, 'rb') as f:
            f.seek(4)
            assert os.read(fd, 2) == b'45'
            assert f.tell() == 6
            assert f.read(2) == b'67'
        with pytest.raises(OSError) as exc_info:
            os.read(fd, 2)
        assert exc_info.value.errno == errno.EBADF

    def test_wrap_text_mode(self, fs):
        """open(fd) in text mode should decode the content."""
        fs.create_file(join(fs, 'a.txt'), contents='你好世界')
        fd = os.open(join(fs, 'a.txt'), os.O_RDONLY)
        with open(fd, 'r', encoding='utf-8') as f:
            assert f.read(2) == '你好'
            assert f.read() == '世界'
        with pytest.raises(OSError):
            os.close(fd)

    def test_wrap_write_append(self, fs):
        """Writing a wrapped O_APPEND descriptor should append at the end."""
        fs.create_file(join(fs, 'a.bin'), contents=b'old')
        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY | os.O_APPEND)
        f = open(fd, 'wb')
        assert f.write(b'new') == 3
        assert f.tell() == 6
        f.close()
        assert open(join(fs, 'a.bin'), 'rb').read() == b'oldnew'

    def test_wrap_range_read(self, fs):
        """A descriptor can be stated, wrapped and read by range like FileResponse."""
        fs.create_file(join(fs, 'a.bin'), contents=b'0123456789')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        st = os.fstat(fd)
        assert st.st_size == 10
        with open(fd, mode='rb') as f:
            f.seek(3)
            assert f.read(4) == b'3456'
        with pytest.raises(OSError):
            os.close(fd)

    def test_wrap_closefd_false(self, fs):
        """Closing a handle opened with closefd=False should keep the descriptor."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        f = open(fd, 'rb', closefd=False)
        assert f.read(2) == b'da'
        f.close()
        with pytest.raises(ValueError):
            f.read(1)
        assert os.read(fd, 2) == b'ta'
        os.close(fd)
        with pytest.raises(OSError):
            os.read(fd, 1)

    def test_wrap_descriptor_of_file_object(self, fs):
        """A descriptor from fileno() should be wrappable too."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        with open(join(fs, 'a.bin'), 'rb') as source:
            wrapper = open(source.fileno(), 'rb', closefd=False)
            try:
                assert wrapper.read() == b'data'
                # the position is shared with the source handle
                assert source.tell() == 4
            finally:
                wrapper.close()
            source.seek(0)
            assert source.read() == b'data'

    def test_wrapper_close_closes_descriptor_of_file_object(self, fs):
        """Closing the wrapper should invalidate the descriptor of the source handle."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        source = open(join(fs, 'a.bin'), 'rb')
        wrapper = open(source.fileno(), 'rb')
        wrapper.close()
        with pytest.raises(OSError) as exc_info:
            source.read(1)
        assert exc_info.value.errno == errno.EBADF
        source.close()

    def test_os_close_invalidates_wrapper(self, fs):
        """os.close() of a wrapped descriptor should invalidate the file object."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        f = open(fd, 'rb')
        os.close(fd)
        with pytest.raises(OSError) as exc_info:
            f.read(1)
        assert exc_info.value.errno == errno.EBADF
        f.close()

    def test_wrap_access_mismatch(self, fs):
        """The access flags of the descriptor should be enforced on the wrapper."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        with open(fd, 'wb') as f:
            with pytest.raises(OSError) as exc_info:
                f.write(b'x')
            assert exc_info.value.errno == errno.EBADF
            with pytest.raises(OSError) as exc_info:
                f.truncate(0)
            assert exc_info.value.errno == errno.EBADF
        assert open(join(fs, 'a.bin'), 'rb').read() == b'data'

        fd = os.open(join(fs, 'a.bin'), os.O_WRONLY)
        with open(fd, 'rb') as f:
            with pytest.raises(OSError) as exc_info:
                f.read()
            assert exc_info.value.errno == errno.EBADF
            with pytest.raises(OSError) as exc_info:
                f.readline()
            assert exc_info.value.errno == errno.EBADF

    def test_wrapped_position_used_by_os_write(self, fs):
        """A seek of the wrapper should move the position used by os.write()."""
        fs.create_file(join(fs, 'a.bin'), contents=b'a')
        fd = os.open(join(fs, 'a.bin'), os.O_RDWR)
        f = open(fd, 'r+b')
        f.seek(4)
        assert os.write(fd, b'b') == 1
        f.close()
        assert open(join(fs, 'a.bin'), 'rb').read() == b'a\x00\x00\x00b'

    def test_wrap_invalid_mode_keeps_descriptor(self, fs):
        """An invalid mode should not consume the descriptor."""
        fs.create_file(join(fs, 'a.bin'), contents=b'data')
        fd = os.open(join(fs, 'a.bin'), os.O_RDONLY)
        with pytest.raises(ValueError):
            open(fd, 'zz')
        assert os.fstat(fd).st_size == 4
        os.close(fd)

    def test_open_negative_fd(self, fs):
        """A negative descriptor should raise ValueError."""
        with pytest.raises(ValueError):
            open(-1, 'rb')


class TestSubprocess:
    """A real subprocess keeps working while the fake filesystem is active."""

    def test_subprocess_with_input(self, fs):
        """The pipes of subprocess.Popen() go through the real open() and os.write()."""
        result = subprocess.run(
            [sys.executable, '-c', 'import sys; sys.stdout.write(sys.stdin.read())'],
            input=b'hello',
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0
        assert result.stdout == b'hello'
        assert result.stderr == b''


class TestOsMisc:
    """The mocked os.utime / chmod / getcwd / chdir."""

    def test_utime(self, fs):
        """os.utime() should set the access and modification time."""
        fs.create_file(join(fs, 'a.txt'))
        os.utime(join(fs, 'a.txt'), (111.0, 222.0))
        st = os.stat(join(fs, 'a.txt'))
        assert st.st_atime == 111.0
        assert st.st_mtime == 222.0

    def test_utime_now(self, fs):
        """os.utime() without times should set the current time."""
        fs.create_file(join(fs, 'a.txt'))
        os.utime(join(fs, 'a.txt'))
        st = os.stat(join(fs, 'a.txt'))
        assert st.st_atime > 0
        assert st.st_mtime > 0

    def test_utime_missing(self, fs):
        """os.utime() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.utime(join(fs, 'missing'))

    def test_chmod(self, fs):
        """os.chmod() should update the permission bits."""
        fs.create_file(join(fs, 'a.txt'))
        os.chmod(join(fs, 'a.txt'), 0o755)
        assert os.stat(join(fs, 'a.txt')).st_mode & 0o7777 == 0o755

    def test_chmod_dir(self, fs):
        """os.chmod() should work on directories."""
        os.mkdir(join(fs, 'a'))
        os.chmod(join(fs, 'a'), 0o700)
        assert os.stat(join(fs, 'a')).st_mode & 0o7777 == 0o700

    def test_chmod_missing(self, fs):
        """os.chmod() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.chmod(join(fs, 'missing'), 0o755)

    def test_getcwd(self, fs):
        """os.getcwd() should return the fake cwd."""
        cwd = os.getcwd()
        assert cwd
        assert os.path.isdir(cwd)

    def test_chdir(self, fs):
        """os.chdir() should change the fake cwd."""
        os.makedirs(join(fs, 'a', 'b'), exist_ok=True)
        os.chdir(join(fs, 'a', 'b'))
        assert os.getcwd() == join(fs, 'a', 'b')
        # relative paths now resolve under the new cwd
        fs.create_file('c.txt', contents='x')
        assert os.path.exists(join(fs, 'a', 'b', 'c.txt'))

    def test_chdir_missing(self, fs):
        """os.chdir() of a missing path should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            os.chdir(join(fs, 'missing'))

    def test_chdir_file(self, fs):
        """os.chdir() of a file should raise NotADirectoryError."""
        fs.create_file(join(fs, 'a.txt'))
        with pytest.raises(NotADirectoryError):
            os.chdir(join(fs, 'a.txt'))


class TestActivate:
    """activate() / deactivate() and the mock scope."""

    def test_context_manager(self):
        """The context manager should patch and restore the functions."""
        real_open = builtins.open
        real_exists = os.path.exists
        with FakeFilesystem() as fs:
            assert builtins.open.__self__ is fs
            assert os.path.exists.__self__ is fs
            fs.create_file('/x.txt', contents='y')
            with open('/x.txt') as f:
                assert f.read() == 'y'
        assert builtins.open is real_open
        assert os.path.exists is real_exists

    def test_io_open_patched(self):
        """io.open() should be patched too, for pathlib and zipfile."""
        with FakeFilesystem() as fs:
            assert io.open.__self__ is fs
            fs.create_file('/x.txt', contents='y')
            assert io.open('/x.txt').read() == 'y'

    def test_manual_activate_deactivate(self, monkeypatch):
        """activate(monkeypatch) should work and undo at the end."""
        fake = FakeFilesystem()
        fake.activate(monkeypatch)
        fake.create_file('/x.txt', contents='y')
        assert open('/x.txt').read() == 'y'
        fake.deactivate()

    def test_fixture_type(self, fs):
        """The fs fixture should yield a FakeFilesystem, not pyfakefs'."""
        assert isinstance(fs, FakeFilesystem)
        assert os.path.exists.__self__ is fs

    def test_isolation_from_real_disk(self, fs):
        """Real disk paths should be invisible in the fake filesystem."""
        # FILE is a real file of this test module
        assert not fs.exists(FILE)
        with pytest.raises(FileNotFoundError):
            open(FILE, 'rb')

    def test_real_disk_untouched(self):
        """Creating a fake file at a real path must not modify the real file."""
        with open(FILE, 'rb') as f:
            before = f.read()
        with FakeFilesystem() as fs:
            fs.create_file(FILE, contents=b'overwrite?')
            assert open(FILE, 'rb').read() == b'overwrite?'
        with open(FILE, 'rb') as f:
            after = f.read()
        assert after == before

    def test_in_test_import_works(self, fs):
        """Python imports inside a test should keep working."""
        import alasio.deploy.pack.job_reset as module
        assert module.__name__ == 'alasio.deploy.pack.job_reset'


class TestPatchOpenCode:
    """patch_open_code() context manager."""

    def test_not_patched_by_default(self, fs):
        """open_code() should keep reading the real disk outside the context."""
        real_open_code = _io.open_code
        assert _io.open_code is real_open_code
        # FILE is a real file of this test module
        with _io.open_code(FILE) as f:
            assert f.read()

    def test_routes_to_fake_inside(self, fs):
        """Inside the context, open_code() should read the fake fs."""
        fs.create_file('/x.py', contents='a = 1')
        with fs.patch_open_code():
            with _io.open_code('/x.py') as f:
                assert f.read() == b'a = 1'
            # io.open_code is the same patched function
            assert io.open_code is _io.open_code
            with io.open_code('/x.py') as f:
                assert f.read() == b'a = 1'

    def test_missing_file_inside(self, fs):
        """open_code() of a missing file inside the context should raise."""
        with fs.patch_open_code(), pytest.raises(FileNotFoundError):
            _io.open_code('/missing.py')

    def test_restores_on_exit(self, fs):
        """The originals should be restored when the context exits."""
        real_io_open_code = io.open_code
        real__io_open_code = _io.open_code
        with fs.patch_open_code():
            assert _io.open_code is not real__io_open_code
        assert io.open_code is real_io_open_code
        assert _io.open_code is real__io_open_code
        # the real disk is readable again
        with _io.open_code(FILE) as f:
            assert f.read()

    def test_restores_on_exception(self, fs):
        """The originals should be restored even when the body raises."""
        real__io_open_code = _io.open_code
        with pytest.raises(RuntimeError), fs.patch_open_code():
            raise RuntimeError('boom')
        assert _io.open_code is real__io_open_code
        assert io.open_code is _io.open_code

    def test_works_inside_activate(self, fs):
        """patch_open_code() should combine with the activated fixture."""
        fs.create_file('/x.py', contents='a = 1')
        with fs.patch_open_code():
            with _io.open_code('/x.py') as f:
                assert f.read() == b'a = 1'
            # the rest of the mock stays active inside the context
            assert os.path.exists('/x.py')
