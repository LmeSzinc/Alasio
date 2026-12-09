"""
Tests for the read functions of alasio.ext.path.atomic.

Covered: file_read_text() / file_read_bytes() / file_read_bytes_stat() with
the stream variants, file_read_bytes_into(), the atomic_read_* wrappers with
the Windows PermissionError retry, and atomic_open().

The tests run on the in-memory fake filesystem (the fs fixture), the
real disk is never touched.
"""
import os
import stat
from types import SimpleNamespace

import pytest

from alasio.ext.path import atomic
from alasio.ext.path.atomic import (
    WINDOWS_MAX_ATTEMPT, atomic_open, atomic_read_bytes, atomic_read_bytes_into, atomic_read_bytes_stream,
    atomic_read_stat, atomic_read_text, atomic_read_text_stream, file_read_bytes, file_read_bytes_into,
    file_read_bytes_stat, file_read_bytes_stream, file_read_text, file_read_text_stream, windows_attempt_delay
)
from alasio.testing.filesystem import fs  # noqa: F401
from tests.ext.path.atomic.helpers import break_function, record_sleeps


class TestFileReadText:
    """Test cases for file_read_text()."""

    def test_read_utf8(self, fs):
        """UTF-8 should be the default encoding."""
        fs.create_file('/data/a.txt', contents='你好 world 🚀')
        assert file_read_text('/data/a.txt') == '你好 world 🚀'

    def test_read_encoding(self, fs):
        """The encoding argument should be used to decode the content."""
        fs.create_file('/data/gbk.txt', contents='测试'.encode('gbk'))
        assert file_read_text('/data/gbk.txt', encoding='gbk') == '测试'

    def test_read_errors_replace(self, fs):
        """errors='replace' should replace the invalid bytes."""
        fs.create_file('/data/bad.txt', contents=b'\xff\xfehello')
        assert file_read_text('/data/bad.txt', errors='replace') == '\ufffd\ufffdhello'

    def test_read_errors_strict(self, fs):
        """Invalid bytes should raise UnicodeDecodeError by default."""
        fs.create_file('/data/bad.txt', contents=b'\xff\xfehello')
        with pytest.raises(UnicodeDecodeError):
            file_read_text('/data/bad.txt')

    def test_read_newlines(self, fs):
        """CRLF should be translated to LF, like the real open()."""
        fs.create_file('/data/a.txt', contents=b'a\r\nb\rc\n')
        assert file_read_text('/data/a.txt') == 'a\nb\nc\n'

    @pytest.mark.parametrize('content', [
        pytest.param(b'', id='empty'),
        pytest.param(b'\r\n', id='crlf_only'),
        pytest.param(b'\r\r\n\r', id='newlines_only'),
        pytest.param(b'no newline', id='no_newline'),
        pytest.param(b'a\x00b', id='nul'),
    ])
    def test_read_newline_edge_cases(self, fs, content):
        """Every newline form should answer what a text mode open() answers."""
        fs.create_file('/data/a.txt', contents=content)
        with open('/data/a.txt', 'r', encoding='utf-8', newline=None) as f:
            expected = f.read()
        assert file_read_text('/data/a.txt') == expected

    @pytest.mark.parametrize('newline', [
        pytest.param(None, id='none'),
        pytest.param('', id='keep'),
        pytest.param('\n', id='lf'),
        pytest.param('\r', id='cr'),
        pytest.param('\r\n', id='crlf'),
    ])
    @pytest.mark.parametrize('content', [
        pytest.param(b'a\r\nb\rc\nd', id='mixed'),
        pytest.param(b'a\r\n', id='trailing_crlf'),
        pytest.param(b'a\r', id='trailing_cr'),
        pytest.param(b'\r\n\r\r\n', id='newlines_only'),
        pytest.param(b'no newline', id='no_newline'),
    ])
    def test_newline_matches_open(self, fs, newline, content):
        """Every newline value answers what open(..., newline=...) answers.

        Only None translates the line endings; '' and the three explicit
        endings return the decoded text as it is, which is what open() does
        for the read of a whole file.
        """
        fs.create_file('/data/a.txt', contents=content)
        with open('/data/a.txt', 'r', encoding='utf-8', newline=newline) as f:
            expected = f.read()
        assert file_read_text('/data/a.txt', newline=newline) == expected

    def test_newline_keeps_the_eol(self, fs):
        """newline='' returns every line ending of the file as it is."""
        fs.create_file('/data/a.txt', contents=b'a\r\nb\rc\nd')
        assert file_read_text('/data/a.txt', newline='') == 'a\r\nb\rc\nd'

    @pytest.mark.parametrize('newline', [
        pytest.param('x', id='text'),
        pytest.param('\r\r', id='two_cr'),
        pytest.param('\n\r', id='reversed'),
    ])
    def test_illegal_newline_value(self, fs, newline):
        """An illegal newline should raise the ValueError of open()."""
        fs.create_file('/data/a.txt', contents=b'data')
        with pytest.raises(ValueError) as e:
            file_read_text('/data/a.txt', newline=newline)
        assert str(e.value) == f'illegal newline value: {newline}'

    @pytest.mark.parametrize('newline', [
        pytest.param(1, id='int'),
        pytest.param(b'\n', id='bytes'),
        pytest.param(True, id='bool'),
    ])
    def test_newline_of_another_type(self, fs, newline):
        """A newline that is neither str nor None should raise TypeError."""
        fs.create_file('/data/a.txt', contents=b'data')
        with pytest.raises(TypeError):
            file_read_text('/data/a.txt', newline=newline)

    def test_missing_file_wins_over_the_newline(self, fs):
        """open() opens the path before it checks the newline: so does this."""
        with pytest.raises(FileNotFoundError):
            file_read_text('/missing.txt', newline='x')

    def test_illegal_newline_wins_over_the_decode(self, fs):
        """open() builds the text wrapper before the first read: the newline
        is refused before the bytes are decoded."""
        fs.create_file('/data/bad.txt', contents=b'\xff\xfe')
        with pytest.raises(ValueError):
            file_read_text('/data/bad.txt', newline='x')

    def test_read_empty(self, fs):
        """An empty file should read as an empty string."""
        fs.create_file('/data/a.txt', contents=b'')
        assert file_read_text('/data/a.txt') == ''

    def test_read_in_one_call(self, fs, monkeypatch):
        """The whole content comes from a single os.read() of the exact size."""
        fs.create_file('/data/a.txt', contents='你好\r\n')
        reads = []
        real_read = os.read

        def counting_read(fd, size):
            reads.append(size)
            return real_read(fd, size)

        monkeypatch.setattr(os, 'read', counting_read)
        assert file_read_text('/data/a.txt') == '你好\n'
        assert reads == [len('你好\r\n'.encode('utf-8'))]

    def test_read_missing(self, fs):
        """A missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            file_read_text('/missing.txt')


class TestFileReadTextStream:
    """Test cases for file_read_text_stream()."""

    def test_read_chunks(self, fs):
        """The content should be yielded chunk by chunk."""
        fs.create_file('/data/a.txt', contents='abcdef')
        assert list(file_read_text_stream('/data/a.txt', chunk_size=4)) == ['abcd', 'ef']

    def test_read_exact_chunks(self, fs):
        """No empty chunk should be yielded at the end of an exact chunk."""
        fs.create_file('/data/a.txt', contents='abcdefgh')
        assert list(file_read_text_stream('/data/a.txt', chunk_size=4)) == ['abcd', 'efgh']

    def test_read_unicode(self, fs):
        """The chunk size counts characters, not bytes."""
        fs.create_file('/data/a.txt', contents='你好世界')
        assert list(file_read_text_stream('/data/a.txt', chunk_size=2)) == ['你好', '世界']

    def test_read_encoding(self, fs):
        """The encoding argument should be used to decode the content."""
        fs.create_file('/data/gbk.txt', contents='测试'.encode('gbk'))
        assert list(file_read_text_stream('/data/gbk.txt', encoding='gbk', chunk_size=1)) == ['测', '试']

    @pytest.mark.parametrize('newline', [
        pytest.param(None, id='none'),
        pytest.param('', id='keep'),
        pytest.param('\n', id='lf'),
        pytest.param('\r', id='cr'),
        pytest.param('\r\n', id='crlf'),
    ])
    @pytest.mark.parametrize('chunk_size', [1, 2, 3, 4, 100])
    def test_newline_matches_open(self, fs, newline, chunk_size):
        """Every chunk and every boundary is the one a chunked open() answers.

        The chunk boundaries matter as much as the text: the translation of
        None never splits a "\\r\\n" across two chunks, and the chunk size is
        the one of the caller, not a buffer size of the translation.
        """
        fs.create_file('/data/a.txt', contents=b'ab\r\ncd\ref\r\ngh\n')

        expected = []
        with open('/data/a.txt', 'r', encoding='utf-8', newline=newline) as f:
            while 1:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                expected.append(chunk)

        actual = list(file_read_text_stream('/data/a.txt', newline=newline, chunk_size=chunk_size))
        assert actual == expected

    def test_newline_keeps_the_eol(self, fs):
        """newline='' yields the line endings of the file as they are."""
        fs.create_file('/data/a.txt', contents=b'a\r\nb\rc\nd')
        assert list(file_read_text_stream('/data/a.txt', newline='', chunk_size=100)) == ['a\r\nb\rc\nd']

    def test_newline_argument_is_forwarded(self, fs, monkeypatch):
        """The newline argument should reach open().

        The validation of the value is open()'s: the fake filesystem does not
        model it, so an illegal newline is covered by the real disk tests.
        """
        fs.create_file('/data/a.txt', contents=b'data')
        calls = []
        real_open = open

        def watching_open(file, *args, **kwargs):
            calls.append(kwargs.get('newline'))
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr(atomic, 'open', watching_open, raising=False)
        assert list(file_read_text_stream('/data/a.txt', newline='')) == ['data']
        assert calls == ['']

    def test_read_empty(self, fs):
        """An empty file should yield nothing."""
        fs.create_file('/data/a.txt', contents='')
        assert list(file_read_text_stream('/data/a.txt')) == []

    def test_read_missing(self, fs):
        """A missing file should raise FileNotFoundError on iteration."""
        with pytest.raises(FileNotFoundError):
            list(file_read_text_stream('/missing.txt'))


class TestFileReadBytes:
    """Test cases for file_read_bytes()."""

    def test_read_bytes(self, fs):
        """The content should be read as bytes."""
        fs.create_file('/data/a.bin', contents=b'\x00\x01\xff')
        assert file_read_bytes('/data/a.bin') == b'\x00\x01\xff'

    def test_read_empty(self, fs):
        """An empty file should read as b''."""
        fs.create_file('/data/a.bin', contents=b'')
        assert file_read_bytes('/data/a.bin') == b''

    def test_read_missing(self, fs):
        """A missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            file_read_bytes('/missing.bin')

    def test_read_short(self, fs, monkeypatch):
        """A short read should be repeated until the whole file is read."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        real_read = os.read
        monkeypatch.setattr(os, 'read', lambda fd, size: real_read(fd, min(size, 2)))
        assert file_read_bytes('/data/a.bin') == b'abcdef'

    def test_read_after_shrink(self, fs, monkeypatch):
        """A file that shrank after fstat() should answer what is left."""
        fs.create_file('/data/a.bin', contents=b'ab')
        real_fstat = os.fstat
        monkeypatch.setattr(
            os, 'fstat', lambda fd: SimpleNamespace(st_size=6, st_mode=real_fstat(fd).st_mode))
        assert file_read_bytes('/data/a.bin') == b'ab'

    def test_read_empty_skips_the_read(self, fs, monkeypatch):
        """An empty file answers b'' without an os.read() call at all."""
        fs.create_file('/data/a.bin', contents=b'')
        reads = []
        real_read = os.read

        def counting_read(fd, size):
            reads.append(size)
            return real_read(fd, size)

        monkeypatch.setattr(os, 'read', counting_read)
        assert file_read_bytes('/data/a.bin') == b''
        assert reads == []

    def test_read_directory_mode(self, fs, monkeypatch):
        """A folder read through a descriptor should answer IsADirectoryError."""
        fs.create_file('/data/a.bin', contents=b'data')
        real_fstat = os.fstat
        monkeypatch.setattr(
            os, 'fstat', lambda fd: SimpleNamespace(st_size=4096, st_mode=stat.S_IFDIR))
        with pytest.raises(IsADirectoryError) as e:
            file_read_bytes('/data/a.bin')
        assert e.value.errno == 21
        assert e.value.filename == '/data/a.bin'
        # the descriptor is released on the failure path too
        assert fs._fds == {}


class TestFileReadBytesStat:
    """Test cases for file_read_bytes_stat()."""

    def test_read_bytes(self, fs):
        """The content and st_mode of the file should be returned."""
        fs.create_file('/data/a.bin', contents=b'\x00\x01\xff')
        data, mode = file_read_bytes_stat('/data/a.bin')
        assert data == b'\x00\x01\xff'
        assert stat.S_ISREG(mode)

    def test_mode_matches_stat(self, fs):
        """The mode should be the st_mode of the file."""
        fs.create_file('/data/a.bin', contents=b'data')
        _, mode = file_read_bytes_stat('/data/a.bin')
        assert mode == os.stat('/data/a.bin').st_mode

    def test_read_empty(self, fs):
        """An empty file should read as b'' with the mode of the file."""
        fs.create_file('/data/a.bin', contents=b'')
        data, mode = file_read_bytes_stat('/data/a.bin')
        assert data == b''
        assert mode == os.stat('/data/a.bin').st_mode

    def test_read_in_one_call(self, fs, monkeypatch):
        """The whole content comes from a single os.read() of the exact size."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        reads = []
        real_read = os.read

        def counting_read(fd, size):
            reads.append(size)
            return real_read(fd, size)

        monkeypatch.setattr(os, 'read', counting_read)
        assert file_read_bytes('/data/a.bin') == b'abcdef'
        assert reads == [6]

    def test_read_empty_skips_the_read(self, fs, monkeypatch):
        """An empty file answers with its mode and no os.read() call."""
        fs.create_file('/data/a.bin', contents=b'')
        reads = []
        real_read = os.read

        def counting_read(fd, size):
            reads.append(size)
            return real_read(fd, size)

        monkeypatch.setattr(os, 'read', counting_read)
        data, mode = file_read_bytes_stat('/data/a.bin')
        assert data == b''
        assert mode == os.stat('/data/a.bin').st_mode
        assert reads == []

    def test_read_missing(self, fs):
        """A missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            file_read_bytes_stat('/missing.bin')


class TestFileReadBytesStream:
    """Test cases for file_read_bytes_stream()."""

    def test_read_chunks(self, fs):
        """The content should be yielded chunk by chunk."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        assert list(file_read_bytes_stream('/data/a.bin', chunk_size=4)) == [b'abcd', b'ef']

    def test_read_exact_chunks(self, fs):
        """No empty chunk should be yielded at the end of an exact chunk."""
        fs.create_file('/data/a.bin', contents=b'abcdefgh')
        assert list(file_read_bytes_stream('/data/a.bin', chunk_size=4)) == [b'abcd', b'efgh']

    def test_read_empty(self, fs):
        """An empty file should yield nothing."""
        fs.create_file('/data/a.bin', contents=b'')
        assert list(file_read_bytes_stream('/data/a.bin')) == []

    def test_read_missing(self, fs):
        """A missing file should raise FileNotFoundError on iteration."""
        with pytest.raises(FileNotFoundError):
            list(file_read_bytes_stream('/missing.bin'))


class TestFileReadBytesInto:
    """Test cases for file_read_bytes_into()."""

    def test_read_into_chunks(self, fs):
        """The buffer should be filled and the read length yielded."""
        fs.create_file('/data/a.bin', contents=b'hello world')
        buffer = memoryview(bytearray(4))
        chunks = [(n, bytes(buffer[:n])) for n in file_read_bytes_into('/data/a.bin', buffer)]
        assert chunks == [(4, b'hell'), (4, b'o wo'), (3, b'rld')]

    def test_read_into_larger_buffer(self, fs):
        """A buffer larger than the file should be filled once."""
        fs.create_file('/data/a.bin', contents=b'hello')
        buffer = memoryview(bytearray(16))
        assert list(file_read_bytes_into('/data/a.bin', buffer)) == [5]
        assert bytes(buffer[:5]) == b'hello'

    def test_read_into_bytearray(self, fs):
        """A plain bytearray is a valid buffer too."""
        fs.create_file('/data/a.bin', contents=b'abc')
        buffer = bytearray(2)
        assert list(file_read_bytes_into('/data/a.bin', buffer)) == [2, 1]
        assert bytes(buffer[:1]) == b'c'

    def test_read_into_empty(self, fs):
        """An empty file should yield nothing."""
        fs.create_file('/data/a.bin', contents=b'')
        assert list(file_read_bytes_into('/data/a.bin', memoryview(bytearray(4)))) == []

    def test_read_into_missing(self, fs):
        """A missing file should raise FileNotFoundError on iteration."""
        with pytest.raises(FileNotFoundError):
            list(file_read_bytes_into('/missing.bin', memoryview(bytearray(4))))


class TestAtomicReadText:
    """Test cases for atomic_read_text()."""

    def test_read(self, fs):
        """The content should be read like file_read_text() does."""
        fs.create_file('/data/a.txt', contents='data')
        assert atomic_read_text('/data/a.txt') == 'data'

    def test_read_arguments(self, fs, monkeypatch):
        """The encoding, errors and newline arguments should be forwarded."""
        calls = []

        def fake_read(file, encoding=None, errors=None, newline=None):
            calls.append((file, encoding, errors, newline))
            return 'data'

        monkeypatch.setattr(atomic, 'file_read_text', fake_read)
        assert atomic_read_text('/data/a.txt', encoding='gbk', errors='ignore', newline='') == 'data'
        assert calls == [('/data/a.txt', 'gbk', 'ignore', '')]

    def test_read_newline(self, fs):
        """The newline argument should reach the read."""
        fs.create_file('/data/a.txt', contents=b'a\r\nb\rc\n')
        assert atomic_read_text('/data/a.txt', newline='') == 'a\r\nb\rc\n'
        assert atomic_read_text('/data/a.txt', newline=None) == 'a\nb\nc\n'

    def test_read_invalid_newline(self, fs):
        """An illegal newline should be refused before the content is read."""
        fs.create_file('/data/a.txt', contents=b'data')
        with pytest.raises(ValueError):
            atomic_read_text('/data/a.txt', newline='x')

    def test_read_retries_on_windows(self, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def flaky_read(file, encoding=None, errors=None, newline=None):
            calls.append(file)
            if len(calls) < 3:
                raise error
            return 'data'

        monkeypatch.setattr(atomic, 'file_read_text', flaky_read)
        assert atomic_read_text('/data/a.txt') == 'data'
        assert len(calls) == 3
        assert sleeps.sleeps == [windows_attempt_delay(0), windows_attempt_delay(1)]

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file, encoding=None, errors=None, newline=None):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_text', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_text('/data/a.txt')
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]

    def test_read_posix_no_retry(self, monkeypatch):
        """On platforms that allow reading while replacing, the error is not retried."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file, encoding=None, errors=None, newline=None):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_text', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_text('/data/a.txt')
        assert e.value is error
        assert len(calls) == 1


class TestAtomicReadBytes:
    """Test cases for atomic_read_bytes()."""

    def test_read(self, fs):
        """The content should be read like file_read_bytes() does."""
        fs.create_file('/data/a.bin', contents=b'data')
        assert atomic_read_bytes('/data/a.bin') == b'data'

    def test_read_retries_on_windows(self, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def flaky_read(file):
            calls.append(file)
            if len(calls) < 2:
                raise error
            return b'data'

        monkeypatch.setattr(atomic, 'file_read_bytes', flaky_read)
        assert atomic_read_bytes('/data/a.bin') == b'data'
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_bytes('/data/a.bin')
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]

    def test_read_posix_no_retry(self, monkeypatch):
        """On platforms that allow reading while replacing, the error is not retried."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_bytes('/data/a.bin')
        assert e.value is error
        assert len(calls) == 1


class TestAtomicReadStat:
    """Test cases for atomic_read_stat()."""

    def test_read(self, fs):
        """The content and mode should be read like file_read_bytes_stat() does."""
        fs.create_file('/data/a.bin', contents=b'data')
        data, mode = atomic_read_stat('/data/a.bin')
        assert data == b'data'
        assert mode == os.stat('/data/a.bin').st_mode

    def test_read_retries_on_windows(self, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def flaky_read(file):
            calls.append(file)
            if len(calls) < 2:
                raise error
            return b'data', 0o100644

        monkeypatch.setattr(atomic, 'file_read_bytes_stat', flaky_read)
        assert atomic_read_stat('/data/a.bin') == (b'data', 0o100644)
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes_stat', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_stat('/data/a.bin')
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]

    def test_read_posix_no_retry(self, monkeypatch):
        """On platforms that allow reading while replacing, the error is not retried."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes_stat', locked_read)
        with pytest.raises(PermissionError) as e:
            atomic_read_stat('/data/a.bin')
        assert e.value is error
        assert len(calls) == 1


class TestAtomicReadTextStream:
    """Test cases for atomic_read_text_stream()."""

    def test_read_chunks(self, fs):
        """The chunks of the underlying stream should be yielded."""
        fs.create_file('/data/a.txt', contents='abcdef')
        assert list(atomic_read_text_stream('/data/a.txt', chunk_size=4)) == ['abcd', 'ef']

    def test_read_posix(self, fs, monkeypatch):
        """On the other platforms the chunks are yielded right away."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        fs.create_file('/data/a.txt', contents='abcdef')
        assert list(atomic_read_text_stream('/data/a.txt', chunk_size=4)) == ['abcd', 'ef']

    @pytest.mark.parametrize('newline', [
        pytest.param(None, id='none'),
        pytest.param('', id='keep'),
        pytest.param('\n', id='lf'),
    ])
    def test_newline_reaches_the_stream(self, fs, newline):
        """The newline argument should be carried through the retry wrapper."""
        fs.create_file('/data/a.txt', contents=b'a\r\nb\rc\n')
        chunks = list(atomic_read_text_stream('/data/a.txt', newline=newline, chunk_size=2))
        assert ''.join(chunks) == ("a\nb\nc\n" if newline is None else "a\r\nb\rc\n")

    def test_read_retries_on_windows(self, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def flaky_stream(file, encoding=None, errors=None, newline=None, chunk_size=None):
            calls.append(file)
            if len(calls) < 2:
                raise error
            yield 'ab'
            yield 'cd'

        monkeypatch.setattr(atomic, 'file_read_text_stream', flaky_stream)
        assert list(atomic_read_text_stream('/data/a.txt')) == ['ab', 'cd']
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_stream(file, encoding=None, errors=None, newline=None, chunk_size=None):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_text_stream', locked_stream)
        with pytest.raises(PermissionError) as e:
            list(atomic_read_text_stream('/data/a.txt'))
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]


class TestAtomicReadBytesStream:
    """Test cases for atomic_read_bytes_stream()."""

    def test_read_chunks(self, fs):
        """The chunks of the underlying stream should be yielded."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        assert list(atomic_read_bytes_stream('/data/a.bin', chunk_size=4)) == [b'abcd', b'ef']

    def test_read_posix(self, fs, monkeypatch):
        """On the other platforms the chunks are yielded right away."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        fs.create_file('/data/a.bin', contents=b'abcdef')
        assert list(atomic_read_bytes_stream('/data/a.bin', chunk_size=4)) == [b'abcd', b'ef']

    def test_read_retries_on_windows(self, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def flaky_stream(file, chunk_size=None):
            calls.append(file)
            if len(calls) < 2:
                raise error
            yield b'ab'
            yield b'cd'

        monkeypatch.setattr(atomic, 'file_read_bytes_stream', flaky_stream)
        assert list(atomic_read_bytes_stream('/data/a.bin')) == [b'ab', b'cd']
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_read_posix_no_retry(self, monkeypatch):
        """On platforms that allow reading while replacing, the error is not retried."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_stream(file, chunk_size=None):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes_stream', locked_stream)
        with pytest.raises(PermissionError) as e:
            list(atomic_read_bytes_stream('/data/a.bin'))
        assert e.value is error
        assert len(calls) == 1

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_stream(file, chunk_size=None):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes_stream', locked_stream)
        with pytest.raises(PermissionError) as e:
            list(atomic_read_bytes_stream('/data/a.bin'))
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]


class TestAtomicReadBytesInto:
    """Test cases for atomic_read_bytes_into()."""

    def test_read_into(self, fs):
        """The buffer should be filled like file_read_bytes_into() does."""
        fs.create_file('/data/a.bin', contents=b'hello')
        buffer = memoryview(bytearray(4))
        assert list(atomic_read_bytes_into('/data/a.bin', buffer)) == [4, 1]
        assert bytes(buffer[:1]) == b'o'

    def test_read_into_posix(self, fs, monkeypatch):
        """On the other platforms the buffer is filled right away."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        fs.create_file('/data/a.bin', contents=b'hello')
        buffer = memoryview(bytearray(4))
        assert list(atomic_read_bytes_into('/data/a.bin', buffer)) == [4, 1]
        assert bytes(buffer[:1]) == b'o'

    def test_read_retries_on_windows(self, fs, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')
        original = atomic.file_read_bytes_into

        def flaky_read(file, buffer):
            calls.append(file)
            if len(calls) < 2:
                raise error
            yield from original(file, buffer)

        monkeypatch.setattr(atomic, 'file_read_bytes_into', flaky_read)
        fs.create_file('/data/a.bin', contents=b'data')
        buffer = memoryview(bytearray(4))
        assert list(atomic_read_bytes_into('/data/a.bin', buffer)) == [4]
        assert bytes(buffer) == b'data'
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_read_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        calls = []
        error = PermissionError(13, 'Permission denied')

        def locked_read(file, buffer):
            calls.append(file)
            raise error

        monkeypatch.setattr(atomic, 'file_read_bytes_into', locked_read)
        with pytest.raises(PermissionError) as e:
            list(atomic_read_bytes_into('/data/a.bin', memoryview(bytearray(4))))
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]


class TestAtomicOpen:
    """Test cases for atomic_open()."""

    def test_open_read(self, fs):
        """The returned file object should be readable."""
        fs.create_file('/data/a.bin', contents=b'data')
        with atomic_open('/data/a.bin', 'rb') as f:
            assert f.read() == b'data'
            assert os.fstat(f.fileno()).st_size == 4

    def test_open_append(self, fs):
        """The append mode should write at the end of the file."""
        fs.create_file('/data/a.txt', contents='old')
        with atomic_open('/data/a.txt', 'a', encoding='utf-8') as f:
            f.write('new')
        assert file_read_text('/data/a.txt') == 'oldnew'

    def test_open_kwargs_forwarded(self, fs, monkeypatch):
        """Extra keyword arguments should be forwarded to open()."""
        fs.create_file('/data/a.txt', contents=b'data')
        calls = break_function(monkeypatch, atomic, 'open', [])
        with atomic_open('/data/a.txt', 'rb', buffering=0) as f:
            assert f.read() == b'data'
        assert calls[0][0] == ('/data/a.txt',)
        assert calls[0][1] == {'mode': 'rb', 'encoding': None, 'buffering': 0}

    def test_open_missing(self, fs):
        """A missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            atomic_open('/missing.txt')

    def test_open_retries_on_windows(self, fs, monkeypatch):
        """PermissionError should be retried on Windows until it works."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        fs.create_file('/data/a.txt', contents='data')
        error = PermissionError(13, 'Permission denied')
        calls = break_function(monkeypatch, atomic, 'open', [error])
        with atomic_open('/data/a.txt', 'r', encoding='utf-8') as f:
            assert f.read() == 'data'
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    def test_open_gives_up_on_windows(self, monkeypatch):
        """The last PermissionError should be raised when every attempt failed."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        error = PermissionError(13, 'Permission denied')
        calls = break_function(monkeypatch, atomic, 'open', [error] * WINDOWS_MAX_ATTEMPT)
        with pytest.raises(PermissionError) as e:
            atomic_open('/data/a.txt')
        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]

    def test_open_posix_no_retry(self, monkeypatch):
        """On platforms that allow reading while replacing, the error is not retried."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        error = PermissionError(13, 'Permission denied')
        calls = break_function(monkeypatch, atomic, 'open', [error])
        with pytest.raises(PermissionError) as e:
            atomic_open('/data/a.txt')
        assert e.value is error
        assert len(calls) == 1
