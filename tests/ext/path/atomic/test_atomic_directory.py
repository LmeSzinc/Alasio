"""
Tests for a folder passed where a file is expected.

Windows reports the open() of a folder with the same PermissionError as the
open() of a file another process holds, so the read functions used to spend
their whole retry window (about 4.55s) on a path that can never be opened, and
reported PermissionError, which a caller can not tell from a transient lock.
POSIX names the folder in the failure itself, so only a Windows branch has
something to convert, and a folder never becomes openable: the conversion
happens before any retry can repeat the same lookup for the same answer.

The conversion sits in the primitive that opens the path. The readers of the
whole content read the bytes with os.open(), so file_read_bytes_stat() and
file_read_text() name the folder themselves, and their atomic wrappers only
retry the PermissionError of a real lock. The readers that return a handle or
a stream keep the answer of the platform and the Windows branch of their
atomic retry does the conversion.

The tests run on the in-memory fake filesystem (the fs fixture), the real
disk is never touched. The fake filesystem models POSIX, whose open() and
os.open() refuse a folder themselves, so the Windows answer is simulated by
patching both entries to raise the PermissionError the real Windows reports
for a folder.
"""
import errno
import os

import pytest

from alasio.ext.path import atomic
from alasio.ext.path.atomic import (
    WINDOWS_MAX_ATTEMPT, atomic_open, atomic_read_bytes, atomic_read_bytes_into, atomic_read_bytes_stream,
    atomic_read_stat, atomic_read_text, atomic_read_text_stream, file_open, file_read_bytes, file_read_bytes_into,
    file_read_bytes_stat, file_read_bytes_stream, file_read_text, file_read_text_stream, windows_attempt_delay
)
from alasio.testing.filesystem import fs  # noqa: F401
from tests.ext.path.atomic.helpers import record_sleeps

FOLDER = '/data/folder'
FILE = '/data/a.bin'


def break_open(monkeypatch, errors):
    """
    Break the open entry points of the module, counting every attempt.

    The text and stream readers open with open(), the byte readers with
    os.open(): both are broken so one helper serves every function under
    test, and the errors are raised one per attempt of whichever entry the
    function uses.

    Args:
        monkeypatch (pytest.MonkeyPatch): Monkeypatch fixture of the test
        errors (list): Errors to raise, one per call

    Returns:
        list: Recorded calls, an entry per attempt
    """
    calls = []
    real_open = getattr(atomic, 'open', open)
    real_os_open = os.open

    def broken_open(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return real_open(*args, **kwargs)

    def broken_os_open(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return real_os_open(*args, **kwargs)

    monkeypatch.setattr(atomic, 'open', broken_open, raising=False)
    monkeypatch.setattr(os, 'open', broken_os_open)
    return calls


def count_lookups(monkeypatch, result):
    """
    Replace is_folder() of the module with a counting stub.

    Args:
        monkeypatch (pytest.MonkeyPatch): Monkeypatch fixture of the test
        result (bool): Value the stub answers

    Returns:
        list: One entry per call
    """
    calls = []

    def stub(file):
        calls.append(file)
        return result

    monkeypatch.setattr(atomic, 'is_folder', stub)
    return calls


def assert_folder_refused(fs, monkeypatch, call):
    """
    Call a function on a folder the way the real Windows reports it.

    The fake filesystem models POSIX, whose open() refuses a folder with
    IsADirectoryError by itself, so open() is patched to raise the
    PermissionError of the real Windows. The atomic retry must refuse the
    folder after a single attempt and without sleeping.

    Args:
        fs (FakeFilesystem): Fake filesystem of the test
        monkeypatch (pytest.MonkeyPatch): Monkeypatch fixture of the test
        call (callable): Function to call with the folder path
    """
    monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
    sleeps = record_sleeps(monkeypatch)
    fs.create_dir(FOLDER)
    error = PermissionError(errno.EACCES, 'Permission denied', FOLDER)
    calls = break_open(monkeypatch, [error] * WINDOWS_MAX_ATTEMPT)

    with pytest.raises(IsADirectoryError) as e:
        call(FOLDER)

    assert e.value.errno == errno.EISDIR
    assert e.value.strerror == 'Is a directory'
    assert e.value.filename == FOLDER
    # the error replaces the PermissionError of the attempt it was read from
    assert e.value.__suppress_context__ is True
    # one open() and no retry: a folder can never become openable
    assert len(calls) == 1
    assert sleeps.sleeps == []


class TestPrimitivesOnAFolder:
    """The non-atomic functions answer IsADirectoryError, the source differs."""

    @pytest.mark.parametrize('read', [
        pytest.param(lambda file: file_read_bytes(file), id='read_bytes'),
        pytest.param(lambda file: file_read_bytes_stat(file), id='read_bytes_stat'),
        pytest.param(lambda file: file_read_text(file), id='read_text'),
        pytest.param(lambda file: list(file_read_bytes_stream(file)), id='read_bytes_stream'),
        pytest.param(lambda file: list(file_read_text_stream(file)), id='read_text_stream'),
        pytest.param(lambda file: list(file_read_bytes_into(file, memoryview(bytearray(4)))), id='read_bytes_into'),
        pytest.param(lambda file: file_open(file), id='open'),
    ])
    def test_native_answer(self, fs, read):
        """POSIX names the folder itself, no lookup of the kind is needed."""
        folder = fs.create_dir(FOLDER).path
        with pytest.raises(IsADirectoryError) as e:
            read(folder)
        assert e.value.errno == errno.EISDIR
        assert e.value.filename == folder

    @pytest.mark.parametrize('read', [
        pytest.param(lambda file: file_read_bytes(file), id='read_bytes'),
        pytest.param(lambda file: file_read_bytes_stat(file), id='read_bytes_stat'),
        pytest.param(lambda file: file_read_text(file), id='read_text'),
    ])
    def test_whole_read_names_the_windows_folder(self, fs, monkeypatch, read):
        """The os.open() of the reader refuses a folder on Windows, the reader
        converts the refusal before its caller can retry it."""
        fs.create_dir(FOLDER)
        error = PermissionError(errno.EACCES, 'Permission denied', FOLDER)
        calls = break_open(monkeypatch, [error])

        with pytest.raises(IsADirectoryError) as e:
            read(FOLDER)

        assert e.value.errno == errno.EISDIR
        assert e.value.filename == FOLDER
        # the error replaces the PermissionError it was read from
        assert e.value.__suppress_context__ is True
        assert len(calls) == 1

    @pytest.mark.parametrize('read', [
        pytest.param(lambda file: list(file_read_bytes_stream(file)), id='read_bytes_stream'),
        pytest.param(lambda file: list(file_read_text_stream(file)), id='read_text_stream'),
        pytest.param(lambda file: list(file_read_bytes_into(file, memoryview(bytearray(4)))), id='read_bytes_into'),
        pytest.param(lambda file: file_open(file), id='open'),
    ])
    def test_windows_answer_is_passed_through(self, fs, monkeypatch, read):
        """The readers that return a handle or a stream report the
        PermissionError of the Windows open(): the atomic layer is the one
        that names the folder."""
        fs.create_dir(FOLDER)
        error = PermissionError(errno.EACCES, 'Permission denied', FOLDER)
        calls = break_open(monkeypatch, [error])

        with pytest.raises(PermissionError) as e:
            read(FOLDER)

        assert e.value is error
        assert len(calls) == 1


class TestAtomicReadWhenPathIsAFolder:
    """The Windows branch converts a folder before any retry is spent on it."""

    def test_read_bytes(self, fs, monkeypatch):
        """atomic_read_bytes() should report IsADirectoryError at once."""
        assert_folder_refused(fs, monkeypatch, atomic_read_bytes)

    def test_read_stat(self, fs, monkeypatch):
        """atomic_read_stat() should report IsADirectoryError at once."""
        assert_folder_refused(fs, monkeypatch, atomic_read_stat)

    def test_read_text(self, fs, monkeypatch):
        """atomic_read_text() should report IsADirectoryError at once."""
        assert_folder_refused(fs, monkeypatch, atomic_read_text)

    def test_read_bytes_stream(self, fs, monkeypatch):
        """atomic_read_bytes_stream() should report IsADirectoryError at once."""
        assert_folder_refused(fs, monkeypatch, lambda file: list(atomic_read_bytes_stream(file)))

    def test_read_text_stream(self, fs, monkeypatch):
        """atomic_read_text_stream() should report IsADirectoryError at once."""
        assert_folder_refused(fs, monkeypatch, lambda file: list(atomic_read_text_stream(file)))

    def test_read_bytes_into(self, fs, monkeypatch):
        """atomic_read_bytes_into() should report IsADirectoryError at once."""
        buffer = memoryview(bytearray(4))
        assert_folder_refused(
            fs, monkeypatch, lambda file: list(atomic_read_bytes_into(file, buffer)))

    def test_open(self, fs, monkeypatch):
        """atomic_open() should report IsADirectoryError at once in read mode."""
        assert_folder_refused(fs, monkeypatch, lambda file: atomic_open(file, 'rb'))

    def test_open_write(self, fs, monkeypatch):
        """atomic_open() should report IsADirectoryError at once in write mode."""
        assert_folder_refused(fs, monkeypatch, lambda file: atomic_open(file, 'w'))
        assert os.path.isdir(FOLDER)

    def test_posix_has_nothing_to_convert(self, fs, monkeypatch):
        """The POSIX branch never looks the kind up, open() named the folder."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', False)
        lookups = count_lookups(monkeypatch, True)
        fs.create_dir(FOLDER)
        with pytest.raises(IsADirectoryError):
            atomic_read_bytes(FOLDER)
        assert lookups == []


class TestLockedFileKeepsTheRetry:
    """A file another process holds keeps the Windows retry, the folder does not."""

    def test_retries_the_whole_window(self, fs, monkeypatch):
        """The error of a locked file is retried to the last attempt, then raised as it is."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        lookups = count_lookups(monkeypatch, False)
        fs.create_file(FILE, contents=b'data')
        error = PermissionError(errno.EACCES, 'Permission denied', FILE)
        calls = break_open(monkeypatch, [error] * WINDOWS_MAX_ATTEMPT)

        with pytest.raises(PermissionError) as e:
            atomic_read_bytes(FILE)

        assert e.value is error
        assert len(calls) == WINDOWS_MAX_ATTEMPT
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(WINDOWS_MAX_ATTEMPT)]
        # every attempt is followed by one lookup that rules out a folder, the
        # cost of the check is one os.stat() against one sleep of the backoff
        assert lookups == [FILE] * WINDOWS_MAX_ATTEMPT

    def test_retries_once_on_windows(self, fs, monkeypatch):
        """A file that gets free should be read by the retry, after one lookup."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        lookups = count_lookups(monkeypatch, False)
        fs.create_file(FILE, contents=b'data')
        error = PermissionError(errno.EACCES, 'Permission denied', FILE)
        calls = break_open(monkeypatch, [error])

        assert atomic_read_bytes(FILE) == b'data'
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]
        assert lookups == [FILE]
