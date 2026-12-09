"""
Tests of the low level read on a real disk, run on CI.

The rest of the suite runs on the in-memory fake filesystem, which models
POSIX on every host. Three answers of a real platform can never be observed
there:

- os.open() opens a file in text mode on Windows unless O_BINARY is set, and
  the CRT then turns every "\\r\\n" of the content into "\\n". The fake
  filesystem has no text mode at all, so only a real Windows run can tell that
  the flag is set. The CRLF test runs on every platform: the same bytes must
  come back on POSIX, where no text mode exists, so a change of the path
  handling is caught on both halves of the matrix.
- the path reaches os.open() as the caller wrote it. A name outside ASCII is
  the check that nothing in between encodes it, truncates it or normalizes it
  differently from the open() of the same path; those names are created and
  read on the real disk, on every platform of the matrix.
- os.open() of a folder succeeds on POSIX and is refused on Windows, so the
  st_mode check of the read and the conversion of the refused open() are two
  branches of the same function, and each one is reachable on one platform
  only. The fake filesystem raises IsADirectoryError from os.open() itself,
  which covers neither branch. Both branches answer IsADirectoryError here,
  on both platforms.
- the size the single os.read() asks for comes from os.fstat() of the same
  descriptor. Only a file of a real disk ties that size to the content: the
  call count and the requested size are recorded here, so a regression that
  reads the file in chunks (a rejected strategy, slower on small and large
  files alike) fails this file instead of hiding in a benchmark.

The file is skipped outside CI on purpose, like test_atomic_replace_real.py:
the rest of the suite keeps running on the fake filesystem there.
"""
import errno
import os
import shutil
import stat
import tempfile

import pytest

from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_stat, file_read_bytes, file_read_bytes_stat, file_read_text

pytestmark = [
    pytest.mark.skipif(
        not env.CI, reason='the real disk is covered by the CI matrix, the local runs use the fake filesystem'),
    pytest.mark.parallel,
]

POSIX_ONLY = pytest.mark.skipif(env.WINDOWS, reason='POSIX opens a folder for reading, Windows refuses it')

# Names a real disk and the library under the process have to carry through.
# A file name is bytes on POSIX and UTF-16 on Windows: either way the read must
# pass it to os.open() as the caller wrote it, with no re-encoding in between
NON_ASCII_NAMES = [
    pytest.param('中文文件.bin', id='chinese'),
    pytest.param('中文 目录/文件.txt', id='chinese_folder'),
    pytest.param('日本語ファイル.bin', id='japanese'),
    pytest.param('한국어 파일.bin', id='korean'),
    pytest.param('café_naïve.bin', id='accented'),
    pytest.param('emoji_😀.bin', id='emoji'),
    pytest.param('全角ＡＢＣ.bin', id='fullwidth'),
    pytest.param('空格 文件名.bin', id='space'),
]

# The content of a file is not text: NUL bytes and the CRLF sequences of a
# binary payload must survive the read byte for byte
CONTENTS = [
    pytest.param(b'', id='empty'),
    pytest.param(b'\x00', id='nul'),
    pytest.param(b'a\r\nb', id='crlf'),
    pytest.param(b'a\rb\nc', id='lone_crlf'),
    pytest.param(b'\x00\x01\xff\xfe', id='high_bytes'),
    pytest.param(b'a\r\n\x00b\n', id='mixed'),
    pytest.param(bytes(range(256)), id='all_bytes'),
    pytest.param(bytes(range(256)) * 16, id='all_bytes_repeated'),
    # larger than the CHUNK_SIZE of the streaming readers, an odd size so the
    # requested length can never coincide with a round chunk boundary
    pytest.param(b'x' * (262144 * 8 + 7), id='large'),
]


@pytest.fixture
def folder():
    """
    An empty folder of the real disk, removed after the test.

    Yields:
        str: Absolute path of the folder
    """
    path = tempfile.mkdtemp(prefix='alasio_read_')
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def make_file(folder, name, content):
    """
    Create a file of the real disk.

    Args:
        folder (str): Folder of the file
        name (str): Name of the file
        content (bytes): Content to write

    Returns:
        str: Path of the file
    """
    path = os.path.join(folder, name)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, 'wb') as f:
        f.write(content)
    return path


def record_calls(monkeypatch):
    """
    Record the os calls a read makes, without changing their answers.

    Args:
        monkeypatch (pytest.MonkeyPatch): Monkeypatch fixture of the test

    Returns:
        dict[str, list]: One (args, kwargs) tuple per call, keyed by the name
            of the function: open, fstat, stat, read
    """
    names = ('open', 'fstat', 'stat', 'read')
    calls = {name: [] for name in names}
    original = {name: getattr(os, name) for name in names}

    def recorder(name):
        def record(*args, **kwargs):
            calls[name].append((args, kwargs))
            return original[name](*args, **kwargs)
        return record

    for name in names:
        monkeypatch.setattr(os, name, recorder(name), raising=False)
    return calls


class TestContentOnTheRealDisk:
    """The bytes the read answers are the bytes of the file."""

    @pytest.mark.parametrize('content', CONTENTS)
    def test_matches_read_all(self, folder, content):
        """The content equals what open(..., 'rb').read() answers."""
        path = make_file(folder, 'a.bin', content)
        with open(path, 'rb') as f:
            expected = f.read()
        assert file_read_bytes(path) == expected
        assert len(file_read_bytes(path)) == len(content)

    def test_crlf_is_not_translated(self, folder):
        """The read is binary on every platform.

        Windows os.open() is in text mode unless O_BINARY is set: the CRT
        would answer b'a\\nb\\nc' for a file that holds b'a\\r\\nb\\r\\nc', so
        this is the test that pins the flag. POSIX has no text mode, and the
        same assertion runs there, so both halves of the matrix prove the two
        platforms answer the same bytes.
        """
        content = b'a\r\nb\r\nc'
        path = make_file(folder, 'a.bin', content)
        assert file_read_bytes(path) == content
        assert file_read_bytes_stat(path) == (content, os.stat(path).st_mode)

    def test_empty_file(self, folder):
        """An empty file answers b'' with the mode of the file."""
        path = make_file(folder, 'a.bin', b'')
        data, mode = file_read_bytes_stat(path)
        assert data == b''
        assert mode == os.stat(path).st_mode

    def test_missing_file(self, folder):
        """A missing file raises FileNotFoundError."""
        path = os.path.join(folder, 'missing.bin')
        with pytest.raises(FileNotFoundError):
            file_read_bytes(path)
        with pytest.raises(FileNotFoundError):
            file_read_bytes_stat(path)

    def test_parent_is_a_file(self, folder):
        """A path below a file has no content, the platform names the reason."""
        path = make_file(folder, 'a.bin', b'data')
        with pytest.raises(OSError):
            file_read_bytes(os.path.join(path, 'b.bin'))

    @POSIX_ONLY
    def test_symlink_is_followed(self, folder):
        """The read follows a link like open() does, the mode is the target one."""
        target = make_file(folder, 'target.bin', b'data')
        link = os.path.join(folder, 'link.bin')
        os.symlink(target, link)

        data, mode = file_read_bytes_stat(link)
        assert data == b'data'
        assert stat.S_ISREG(mode)
        assert mode == os.stat(target).st_mode

    @POSIX_ONLY
    def test_dangling_symlink(self, folder):
        """A link to a missing file raises FileNotFoundError."""
        link = os.path.join(folder, 'link.bin')
        os.symlink(os.path.join(folder, 'missing.bin'), link)
        with pytest.raises(FileNotFoundError):
            file_read_bytes(link)


class TestStatOnTheRealDisk:
    """The mode comes from the same descriptor as the content."""

    def test_mode_matches_stat(self, folder):
        """The st_mode equals the one os.stat() reports for the path."""
        path = make_file(folder, 'a.bin', b'data')
        _, mode = file_read_bytes_stat(path)
        assert mode == os.stat(path).st_mode
        assert stat.S_ISREG(mode)

    def test_one_open_one_fstat_no_stat(self, folder, monkeypatch):
        """Both answers come from one os.open and one os.fstat of its descriptor.

        A separate os.stat() of the path would be a second lookup, and the
        content and the mode could be read from two versions of the file.
        """
        content = b'data'
        path = make_file(folder, 'a.bin', content)
        expected_mode = os.stat(path).st_mode
        calls = record_calls(monkeypatch)

        data, mode = file_read_bytes_stat(path)

        assert data == content
        assert mode == expected_mode
        assert [args[0] for args, _ in calls['open']] == [path]
        assert len(calls['fstat']) == 1
        assert [args for args, _ in calls['read']] == [(calls['fstat'][0][0][0], len(content))]
        # the mode was not looked up by the path
        assert [args[0] for args, _ in calls['stat'] if args and args[0] == path] == []

    def test_atomic_read_stat_missing(self, folder):
        """A missing file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            atomic_read_stat(os.path.join(folder, 'missing.bin'))


class TestFolderOnTheRealDisk:
    """A folder is named by the read, on every platform."""

    @pytest.mark.parametrize('read', [
        pytest.param(file_read_bytes, id='read_bytes'),
        pytest.param(file_read_bytes_stat, id='read_bytes_stat'),
    ])
    def test_folder_is_refused(self, folder, read):
        """POSIX names the folder at the st_mode check, Windows at the refused
        os.open(): the reader converts both to IsADirectoryError."""
        with pytest.raises(IsADirectoryError) as e:
            read(folder)
        assert e.value.errno == errno.EISDIR
        # the folder is named by the read, the path is the caller's
        assert e.value.filename == folder

    @POSIX_ONLY
    def test_posix_opens_a_folder_for_reading(self, folder):
        """os.open() of a folder succeeds on POSIX, only the st_mode check can
        tell it from a file: the fake filesystem refuses at os.open(), so this
        branch is reachable on a real disk only."""
        fd = os.open(folder, os.O_RDONLY)
        try:
            assert stat.S_ISDIR(os.fstat(fd).st_mode)
        finally:
            os.close(fd)

        with pytest.raises(IsADirectoryError) as e:
            file_read_bytes_stat(folder)
        assert e.value.filename == folder

    def test_plain_read_keeps_the_platform_answer(self, folder):
        """The text read keeps its own answer, the conversion is the atomic one."""
        with pytest.raises(OSError) as e:
            file_read_text(folder)
        if env.WINDOWS:
            assert isinstance(e.value, PermissionError)
        else:
            assert isinstance(e.value, IsADirectoryError)


class TestNonAsciiPathOnTheRealDisk:
    """A path outside ASCII is handed to os.open() as the caller wrote it."""

    @pytest.mark.parametrize('name', NON_ASCII_NAMES)
    def test_the_open_sees_the_same_file(self, folder, name):
        """The path the read opens is the path open() opens, not a re-encoded form.

        The names are compared by the filesystem, which may normalize them (a
        name of accented letters is decomposed on some disks), so the check is
        the file the plain open() answers, not the spelling of the entry.
        """
        content = b'data'
        path = make_file(folder, name, content)
        with open(path, 'rb') as f:
            assert f.read() == content
        assert file_read_bytes(path) == content
        assert file_read_bytes_stat(path)[0] == content

    @pytest.mark.parametrize('name', NON_ASCII_NAMES)
    def test_read(self, folder, name):
        """The content and the mode of a non-ASCII path are read like any other."""
        content = b'\x00\x01\xff data'
        path = make_file(folder, name, content)

        assert file_read_bytes(path) == content
        data, mode = file_read_bytes_stat(path)
        assert data == content
        assert mode == os.stat(path).st_mode

    @pytest.mark.parametrize('name', NON_ASCII_NAMES)
    def test_atomic_read_stat(self, folder, name):
        """The atomic variant carries the same path through its retry wrapper."""
        content = b'data'
        path = make_file(folder, name, content)
        assert atomic_read_stat(path) == (content, os.stat(path).st_mode)

    def test_pathstr(self, folder):
        """The PathStr of the project reads like the plain str of the same path."""
        content = b'\x00data'
        path = make_file(folder, '中文 目录/文件.bin', content)
        pathstr = PathStr.new(path)

        assert file_read_bytes(pathstr) == content
        assert file_read_bytes_stat(pathstr) == (content, os.stat(path).st_mode)

    def test_missing_file_keeps_the_name(self, folder):
        """The FileNotFoundError names the path the caller passed, not a
        re-encoded or shortened form of it."""
        path = os.path.join(folder, '缺失 文件.bin')
        with pytest.raises(FileNotFoundError) as e:
            file_read_bytes(path)
        assert e.value.filename == path

    def test_folder_is_named(self, folder):
        """A non-ASCII folder answers IsADirectoryError with its name."""
        path = os.path.join(folder, '中文目录')
        os.makedirs(path)
        with pytest.raises(IsADirectoryError) as e:
            file_read_bytes(path)
        assert e.value.errno == errno.EISDIR
        assert e.value.filename == path


class TestTheReadIsNotChunked:
    """One os.read() of the exact size, the strategy the benchmark chose."""

    @pytest.mark.parametrize('size', [1, 4096, 262144, 262144 * 3 + 7])
    def test_one_call_of_the_exact_size(self, folder, monkeypatch, size):
        """The whole content of a file comes from a single read of its size."""
        content = b'y' * size
        path = make_file(folder, 'a.bin', content)
        calls = record_calls(monkeypatch)

        assert file_read_bytes(path) == content
        assert [args[1] for args, _ in calls['read']] == [size]

    def test_no_read_for_an_empty_file(self, folder, monkeypatch):
        """An empty file skips os.read() altogether."""
        path = make_file(folder, 'a.bin', b'')
        calls = record_calls(monkeypatch)

        assert file_read_bytes(path) == b''
        assert calls['read'] == []

    def test_large_file_in_one_call(self, folder, monkeypatch):
        """A file far above the chunk size is still read in one call."""
        size = 5 * 1024 * 1024 + 3
        path = make_file(folder, 'a.bin', b'z' * size)
        calls = record_calls(monkeypatch)

        assert len(file_read_bytes(path)) == size
        assert [args[1] for args, _ in calls['read']] == [size]
