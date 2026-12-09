"""
Tests of a folder passed where a file is expected, on a real disk.

The fake filesystem models POSIX on every host: its open() refuses a folder
with IsADirectoryError. The real Windows reports the PermissionError it also
uses for a file another process holds, which a caller can not tell from a
transient lock, and the atomic read functions used to spend their whole retry
window (about 4.55s) on it before reporting the wrong error. Only the Windows
branch of the atomic retry converts it, so the conversion is only observable
on a real disk, and the CI matrix runs this file on Windows, Linux and macOS.

The plain read functions are expected to keep the answer of the platform they
run on: the conversion is a decision of the retry, not a read of every file.

The file is skipped outside CI on purpose, like test_atomic_replace_real.py:
the rest of the suite keeps running on the fake filesystem there, and a
developer machine (an antivirus holding a file, for example) would change the
answer of the operating system rather than exercise the code under test.
"""
import errno
import os
import shutil
import tempfile
import time

import pytest

from alasio.ext import env
from alasio.ext.path.atomic import (
    atomic_open, atomic_read_bytes, atomic_read_bytes_stream, atomic_read_stat, atomic_read_text,
    atomic_read_text_stream, file_read_bytes, file_read_bytes_stat, file_read_bytes_stream, file_read_text
)

pytestmark = [
    pytest.mark.skipif(
        not env.CI, reason='the real disk is covered by the CI matrix, the local runs use the fake filesystem'),
    pytest.mark.parallel,
]

# The retry window of a refused open() is about 4.55s on Windows, one attempt
# is milliseconds even on a slow runner
MAX_REFUSAL_SECONDS = 2.0


@pytest.fixture
def folder():
    """
    An empty folder of the real disk, removed after the test.

    Yields:
        str: Absolute path of the folder
    """
    path = tempfile.mkdtemp(prefix='alasio_directory_')
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class TestPlatformAnswerOnTheRealDisk:
    """The plain read functions name a folder themselves."""

    @pytest.mark.parametrize('read', [
        pytest.param(file_read_bytes, id='read_bytes'),
        pytest.param(file_read_bytes_stat, id='read_bytes_stat'),
        pytest.param(file_read_text, id='read_text'),
    ])
    def test_whole_read_names_the_folder(self, folder, read):
        """The os.open() of the reader cannot open a folder on Windows and
        succeeds on POSIX: the reader answers IsADirectoryError on both."""
        with pytest.raises(IsADirectoryError) as e:
            read(folder)
        assert e.value.errno == errno.EISDIR
        assert e.value.filename == folder

    def test_stream_and_handle_keep_the_platform_answer(self, folder):
        """A reader that returns a handle or a stream keeps the error of the
        platform: the atomic retry is the layer that names the folder."""
        with pytest.raises(OSError) as e:
            list(file_read_bytes_stream(folder))
        if env.WINDOWS:
            assert isinstance(e.value, PermissionError)
            assert e.value.errno == errno.EACCES
        else:
            assert isinstance(e.value, IsADirectoryError)
            assert e.value.errno == errno.EISDIR


class TestAtomicReadOnTheRealDisk:
    """The atomic retry answers IsADirectoryError on every platform, at once."""

    @pytest.mark.parametrize('read', [
        pytest.param(atomic_read_bytes, id='read_bytes'),
        pytest.param(atomic_read_stat, id='read_stat'),
        pytest.param(atomic_read_text, id='read_text'),
        pytest.param(atomic_open, id='open'),
        pytest.param(lambda file: list(atomic_read_bytes_stream(file)), id='read_bytes_stream'),
        pytest.param(lambda file: list(atomic_read_text_stream(file)), id='read_text_stream'),
    ])
    def test_folder_is_refused_at_once(self, folder, read):
        """The retry must not be spent on a path that can never be opened."""
        started = time.perf_counter()
        with pytest.raises(IsADirectoryError) as e:
            read(folder)
        elapsed = time.perf_counter() - started

        assert e.value.errno == errno.EISDIR
        assert e.value.filename == folder
        # the retry window of a refused open() is over 4.5s, one attempt is
        # milliseconds even on a slow runner
        assert elapsed < MAX_REFUSAL_SECONDS

    def test_open_write_is_refused_at_once(self, folder):
        """The write mode of atomic_open() must not be retried either."""
        started = time.perf_counter()
        with pytest.raises(IsADirectoryError) as e:
            atomic_open(folder, 'w')
        elapsed = time.perf_counter() - started

        assert e.value.errno == errno.EISDIR
        assert elapsed < MAX_REFUSAL_SECONDS
        assert os.path.isdir(folder)

    def test_read_file(self, folder):
        """A successful read is not changed by the check on the failure path."""
        path = os.path.join(folder, 'a.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('data')
        assert atomic_read_text(path) == 'data'
        assert atomic_read_bytes(path) == b'data'
        assert file_read_bytes_stat(path) == (b'data', os.stat(path).st_mode)
        assert atomic_read_stat(path) == (b'data', os.stat(path).st_mode)
        assert list(atomic_read_bytes_stream(path, chunk_size=2)) == [b'da', b'ta']
