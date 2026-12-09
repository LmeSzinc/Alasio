r"""
Tests of the low level read on a real disk, run on CI.

The rest of the suite runs on the in-memory fake filesystem, which models
POSIX on every host. Three answers of a real platform can never be observed
there:

- os.open() opens a file in text mode on Windows unless O_BINARY is set, and
  the CRT then turns every "\r\n" of the content into "\n". The fake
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
from alasio.ext.path.atomic import (
    atomic_read_stat, atomic_read_text, atomic_read_text_stream, file_read_bytes, file_read_bytes_stat, file_read_text,
    file_read_text_stream
)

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
        r"""The read is binary on every platform.

        Windows os.open() is in text mode unless O_BINARY is set: the CRT
        would answer b'a\nb\nc' for a file that holds b'a\r\nb\r\nc', so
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


class TestTextContentOnTheRealDisk:
    """The text read answers what a text mode open() answers."""

    @pytest.mark.parametrize('encoding, errors, content', [
        pytest.param('utf-8', 'strict', '你好 world 🚀', id='unicode'),
        pytest.param('utf-8', 'strict', 'a\r\nb\r\nc', id='crlf'),
        pytest.param('utf-8', 'strict', 'a\rb\rc', id='lone_cr'),
        pytest.param('utf-8', 'strict', 'a\r\nb\rc\nd', id='mixed_newlines'),
        pytest.param('utf-8', 'strict', '\r\n\r\nx\r\n', id='newlines_only'),
        pytest.param('utf-8', 'strict', '', id='empty'),
        pytest.param('utf-8', 'strict', 'a\x00b', id='nul'),
        pytest.param('gbk', 'strict', '测试\r\n文本', id='gbk'),
        pytest.param('shift_jis', 'strict', 'テスト\r\nです', id='shift_jis'),
        pytest.param('utf-16', 'strict', 'a\r\nb中文', id='utf16'),
        pytest.param('utf-16-le', 'strict', 'a\r\nb中文', id='utf16_le'),
        pytest.param('utf-8-sig', 'strict', '\ufeffdata', id='bom'),
        pytest.param('latin-1', 'strict', 'caf\xe9\r\n', id='latin1'),
    ])
    def test_matches_open_text(self, folder, encoding, errors, content):
        """The text equals what open(..., 'r').read() answers."""
        path = make_file(folder, 'a.txt', content.encode(encoding))
        with open(path, 'r', encoding=encoding, errors=errors, newline=None) as f:
            expected = f.read()
        assert file_read_text(path, encoding=encoding, errors=errors) == expected

    @pytest.mark.parametrize('newline', [
        pytest.param(None, id='none'),
        pytest.param('', id='keep'),
        pytest.param('\n', id='lf'),
        pytest.param('\r', id='cr'),
        pytest.param('\r\n', id='crlf'),
    ])
    @pytest.mark.parametrize('raw', [
        pytest.param(b'a\r\nb\rc\nd', id='mixed'),
        pytest.param(b'a\r\nb\r\n', id='crlf'),
        pytest.param(b'a\rb\rc', id='lone_cr'),
        pytest.param(b'a\r\r\nb', id='cr_then_crlf'),
        pytest.param(b'a\r', id='trailing_cr'),
        pytest.param(b'\r\n\r\r\n', id='newlines_only'),
        pytest.param(b'no newline', id='no_newline'),
        pytest.param('中文\r\n文本'.encode('utf-8'), id='chinese'),
    ])
    def test_newline_matches_open_text(self, folder, newline, raw):
        r"""Every newline value answers what open(..., newline=...) answers.

        None translates every line ending to '\n', the other values return the
        decoded text as it is: this is the whole behavior of the newline
        argument for the read of a whole file.
        """
        path = make_file(folder, 'a.txt', raw)
        with open(path, 'r', encoding='utf-8', newline=newline) as f:
            expected = f.read()
        assert file_read_text(path, newline=newline) == expected
        assert atomic_read_text(path, newline=newline) == expected

    def test_illegal_newline_value(self, folder):
        """An illegal newline raises the error open() raises, on a real disk."""
        path = make_file(folder, 'a.txt', b'data')
        with pytest.raises(ValueError) as e:
            file_read_text(path, newline='x')
        assert str(e.value) == 'illegal newline value: x'

    def test_missing_file_wins_over_the_newline(self, folder):
        """open() opens the path before it checks the newline: so does this."""
        with pytest.raises(FileNotFoundError):
            file_read_text(os.path.join(folder, 'missing.txt'), newline='x')

    def test_illegal_newline_wins_over_the_decode(self, folder):
        """The newline is refused before the bytes are decoded, as the text
        wrapper of open() is built before the first read."""
        path = make_file(folder, 'a.txt', b'\xff\xfe')
        with pytest.raises(ValueError):
            file_read_text(path, newline='x')

    @pytest.mark.parametrize('encoding, errors, raw', [
        pytest.param('utf-8', 'replace', b'\xff\xfehello', id='replace'),
        pytest.param('utf-8', 'ignore', b'\xff\xfehello', id='ignore'),
        pytest.param('gbk', 'replace', '测试'.encode('gbk') + b'\xff', id='gbk_replace'),
        # a truncated multi-byte sequence at the end of the file
        pytest.param('utf-8', 'replace', '你好'.encode('utf-8')[:-1], id='truncated_replace'),
    ])
    def test_invalid_bytes_match_open_text(self, folder, encoding, errors, raw):
        """The error strategy answers the same text as the text mode open()."""
        path = make_file(folder, 'a.txt', raw)
        with open(path, 'r', encoding=encoding, errors=errors) as f:
            expected = f.read()
        assert file_read_text(path, encoding=encoding, errors=errors) == expected

    def test_invalid_bytes_raise_like_open_text(self, folder):
        """A strict decode raises the same UnicodeDecodeError as the open()."""
        path = make_file(folder, 'a.txt', b'\xff\xfehello')
        with pytest.raises(UnicodeDecodeError) as open_error:
            with open(path, 'r', encoding='utf-8') as f:
                f.read()
        with pytest.raises(UnicodeDecodeError) as read_error:
            file_read_text(path)
        assert read_error.value.reason == open_error.value.reason

    def test_atomic_read_text(self, folder):
        """The atomic wrapper answers the same text, the newlines translated."""
        path = make_file(folder, 'a.txt', '第一行\r\n第二行\r\n'.encode('utf-8'))
        assert atomic_read_text(path) == '第一行\n第二行\n'

    @pytest.mark.parametrize('newline', [
        pytest.param(None, id='none'),
        pytest.param('', id='keep'),
        pytest.param('\n', id='lf'),
        pytest.param('\r', id='cr'),
        pytest.param('\r\n', id='crlf'),
    ])
    @pytest.mark.parametrize('chunk_size', [1, 2, 3, 7])
    def test_newline_stream_matches_open_text(self, folder, newline, chunk_size):
        """The stream answers the chunks of a chunked open(), boundaries included.

        The translation of None never splits a "\\r\\n" across two chunks, and
        the chunks are the size the caller asked for.
        """
        path = make_file(folder, 'a.txt', 'ab\r\ncd\ref\r\ngh\n中文\r\n'.encode('utf-8'))

        expected = []
        with open(path, 'r', encoding='utf-8', newline=newline) as f:
            while 1:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                expected.append(chunk)

        assert list(file_read_text_stream(path, newline=newline, chunk_size=chunk_size)) == expected
        assert list(atomic_read_text_stream(path, newline=newline, chunk_size=chunk_size)) == expected

    def test_newline_stream_survives_the_retry(self, folder):
        """The retry wrapper yields the same chunks as the bare stream."""
        path = make_file(folder, 'a.txt', b'a\r\nb\rc\n')
        assert (list(atomic_read_text_stream(path, newline='', chunk_size=2))
                == list(file_read_text_stream(path, newline='', chunk_size=2)))

    def test_illegal_newline_stream(self, folder):
        """An illegal newline raises the ValueError of open() on iteration."""
        path = make_file(folder, 'a.txt', b'data')
        with pytest.raises(ValueError) as e:
            list(file_read_text_stream(path, newline='x'))
        assert str(e.value) == 'illegal newline value: x'

    def test_one_open_one_fstat_no_stat(self, folder, monkeypatch):
        """The text read opens the path once and never looks its kind up."""
        content = 'data'.encode('utf-8')
        path = make_file(folder, 'a.txt', content)
        calls = record_calls(monkeypatch)

        assert file_read_text(path) == 'data'

        assert [args[0] for args, _ in calls['open']] == [path]
        assert len(calls['fstat']) == 1
        assert [args[1] for args, _ in calls['read']] == [len(content)]
        assert [args[0] for args, _ in calls['stat'] if args and args[0] == path] == []

    def test_large_text_in_one_call(self, folder, monkeypatch):
        """A text file far above the chunk size is still read in one call."""
        content = ('中文 line\r\n' * 200000).encode('utf-8')
        path = make_file(folder, 'a.txt', content)
        calls = record_calls(monkeypatch)

        text = file_read_text(path)
        assert len(text) == len('中文 line\n') * 200000
        assert [args[1] for args, _ in calls['read']] == [len(content)]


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
        pytest.param(file_read_text, id='read_text'),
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

    def test_pathstr_atomic_read_text_newline(self, folder):
        """The PathStr wrapper carries the newline argument through."""
        path = make_file(folder, '中文 目录/文件.txt', '一\r\n二\r\n'.encode('utf-8'))
        pathstr = PathStr.new(path)

        assert pathstr.atomic_read_text(newline='') == '一\r\n二\r\n'
        assert pathstr.atomic_read_text() == '一\n二\n'

    def test_pathstr_atomic_read_text_stream_newline(self, folder):
        """The PathStr stream carries the newline and the chunk size through."""
        path = make_file(folder, '中文 目录/文件.txt', '一\r\n二\r\n'.encode('utf-8'))
        pathstr = PathStr.new(path)

        assert list(pathstr.atomic_read_text_stream(newline='', chunk_size=2)) == ['一\r', '\n二', '\r\n']
        assert ''.join(pathstr.atomic_read_text_stream()) == '一\n二\n'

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
