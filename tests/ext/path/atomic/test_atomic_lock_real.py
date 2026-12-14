"""
Tests of the retry against a file another process really holds.

Every other test of the retry patches open() / os.replace() to raise a
PermissionError, which proves the loop runs but not that a real conflict
produces that error. Here a thread of the test keeps the file open with a
plain open(), an Event tells the main thread the file is held, and the atomic
function is called while the handle is still open. The answer comes from the
operating system, not from a stub. The holder lets go after the first attempt
was refused, so the order of the conflict and the release is a fact of the
test instead of a race against the clock. The backoff between the attempts is
recorded through the stand-in of the time module the in-memory tests use: the
delay is asserted by the value the loop passed to sleep(), so the test does
not wait on the clock nor depend on the timer granularity of the runner.

The two platforms disagree on what a held open() blocks, and the retry exists
for the Windows half only:

- a read is never blocked: the Windows CRT opens a file with the read and
  write sharing, POSIX has no such notion at all. atomic_read_bytes() reads
  the content while the file is held on both platforms.
- a replace and an unlink are blocked on Windows: the handle does not carry
  the delete sharing, so os.replace() and os.unlink() are refused with
  PermissionError until the holder lets go. This is the conflict that
  atomic_write(), atomic_replace() and atomic_remove() retry.
- POSIX replaces and unlinks the path whatever a holder does with the old
  file, and the holder keeps the inode it opened: the single attempt lands,
  no retry is spent, and the holder still reads the old content.

The file is skipped outside CI on purpose, like the other real disk tests:
the rest of the suite keeps running on the fake filesystem there.
"""
import os
import shutil
import tempfile
import threading
from unittest import mock

import pytest

from alasio.ext import env
from alasio.ext.path import atomic
from alasio.ext.path.atomic import (
    atomic_read_bytes, atomic_remove, atomic_replace, atomic_write, is_tmp_file, windows_attempt_delay
)
from tests.ext.path.atomic.helpers import record_sleeps

pytestmark = [
    pytest.mark.skipif(
        not env.CI, reason='the real disk is covered by the CI matrix, the local runs use the fake filesystem'),
    pytest.mark.parallel,
]

WINDOWS_ONLY = pytest.mark.skipif(
    not env.WINDOWS, reason='only Windows refuses a replace and an unlink while the file is held open')
POSIX_ONLY = pytest.mark.skipif(
    env.WINDOWS, reason='POSIX replaces and unlinks a path whatever holds the old file')

# A deadlock in the holder must fail the test instead of hanging it
TIMEOUT = 10.0


class Holder:
    """
    A thread that keeps a file open until the test tells it to let go.

    The thread signals through an Event once the handle is open, so the main
    thread never races the holder: the file is held before the atomic call
    starts, and it stays held until the caller releases it or the block ends.
    The handle stays readable from the test, so it can tell which file the
    holder is looking at after the path moved on. A second Event reports the
    handle closed, which is what an attempt after the release has to wait for.
    """

    def __init__(self, path):
        """
        Args:
            path (str): File to hold open
        """
        self.path = path
        self.handle = None
        self.opened = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._hold, daemon=True)

    def _hold(self):
        """Open the file, report it, and keep the handle until released."""
        with open(self.path, 'rb') as f:
            self.handle = f
            self.opened.set()
            self.release.wait(TIMEOUT)
        self.closed.set()

    def __enter__(self):
        """
        Start the holder and wait for the handle to be open.

        Returns:
            Holder: The holder of this block
        """
        self.thread.start()
        assert self.opened.wait(TIMEOUT), 'the holder did not open the file in time'
        return self

    def __exit__(self, *exc_info):
        """Let go of the file and wait for the thread to end."""
        self.release.set()
        self.thread.join(TIMEOUT)

    def wait_closed(self, timeout=TIMEOUT):
        """
        Wait until the handle of the holder is closed.

        Args:
            timeout (float): Seconds to wait. Defaults to TIMEOUT

        Returns:
            bool: True if the handle was closed in time
        """
        return self.closed.wait(timeout)

    def read(self):
        """
        Read the file through the handle the holder opened.

        Returns:
            bytes: Content of the file the handle points at
        """
        self.handle.seek(0)
        return self.handle.read()


def release_on_first_refusal(call, holder):
    """
    Let the holder go once the first call of a syscall was refused.

    A timer can not order the release against the first attempt: the attempt
    of atomic_write() comes after the tmp file was written and flushed, and a
    loaded runner may take longer than any delay picked up front, which leaves
    the attempt landing on a released file and no retry to observe. Releasing
    on the first refused call makes the order a fact of the test: the attempt
    meets the held file, the holder lets go in its wake, and every later
    attempt waits until the handle is really closed before it is made.

    Args:
        call (callable): Patched syscall, a mock wrapping the real one, so its
            call_count keeps counting the attempts
        holder (Holder): Holder of the file the syscall is refused on

    Returns:
        callable: Syscall that keeps the file held for the first attempt only
    """
    attempts = 0

    def patched(*args, **kwargs):
        nonlocal attempts
        if attempts:
            assert holder.wait_closed(TIMEOUT), 'the holder did not close the file in time'
        attempts += 1
        try:
            return call(*args, **kwargs)
        finally:
            if attempts == 1:
                # the first attempt was refused by the held handle, the next
                # one has a released file to land on
                holder.release.set()

    return patched


@pytest.fixture
def folder():
    """
    An empty folder of the real disk, removed after the test.

    Yields:
        str: Absolute path of the folder
    """
    path = tempfile.mkdtemp(prefix='alasio_lock_')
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
    with open(path, 'wb') as f:
        f.write(content)
    return path


def tmp_files(folder):
    """
    List the leftover tmp files of the atomic writes in a folder.

    Args:
        folder (str): Folder to scan

    Returns:
        list[str]: Names of the tmp files
    """
    return [name for name in os.listdir(folder) if is_tmp_file(name)]


class TestReadWhileTheFileIsHeld:
    """A held open() never blocks a read, on either platform."""

    def test_read_succeeds(self, folder, monkeypatch):
        """The read must not wait: a held file is readable.

        This is why the read retry is for a replace in flight: a file that
        another process merely holds open can be read, so nothing is retried.
        """
        sleeps = record_sleeps(monkeypatch)
        path = make_file(folder, 'a.bin', b'old')
        with Holder(path) as holder:
            assert atomic_read_bytes(path) == b'old'
            assert holder.read() == b'old'
        assert sleeps.sleeps == []


class TestWindowsRetriesTheHeldFile:
    """Windows refuses the replace and the unlink until the holder lets go."""

    @WINDOWS_ONLY
    def test_write_retries_until_released(self, folder, monkeypatch):
        """The write lands after the holder releases the file."""
        path = make_file(folder, 'a.bin', b'old')
        holder = Holder(path)
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', release_on_first_refusal(replaces, holder))
        sleeps = record_sleeps(monkeypatch)
        with holder:
            atomic_write(path, b'new')

        assert atomic_read_bytes(path) == b'new'
        # the first replace was refused by the held handle, a later one landed
        assert replaces.call_count >= 2
        # the retry asked for the first backoff instead of spinning
        assert sleeps.sleeps == [windows_attempt_delay(0)]
        # no tmp file of the retries is left behind
        assert tmp_files(folder) == []

    @WINDOWS_ONLY
    def test_write_gives_up_while_still_held(self, folder, monkeypatch):
        """A file never released ends with the real PermissionError of the replace."""
        path = make_file(folder, 'a.bin', b'old')
        # three attempts keep the test fast
        monkeypatch.setattr(atomic, 'WINDOWS_MAX_ATTEMPT', 3)
        sleeps = record_sleeps(monkeypatch)
        with Holder(path):
            with pytest.raises(PermissionError) as e:
                atomic_write(path, b'new')

        assert e.value.errno == 13
        # the real replace reports it as an access denial of the target
        assert e.value.winerror == 5
        # every attempt asked for its backoff before the next one
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(3)]
        # the target kept its content, and no tmp file of the failed write is left
        assert atomic_read_bytes(path) == b'old'
        assert tmp_files(folder) == []

    @WINDOWS_ONLY
    def test_replace_retries_until_released(self, folder, monkeypatch):
        """The move lands after the holder releases the target."""
        source = make_file(folder, 'source.bin', b'new')
        target = make_file(folder, 'target.bin', b'old')
        holder = Holder(target)
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', release_on_first_refusal(replaces, holder))
        sleeps = record_sleeps(monkeypatch)
        with holder:
            assert atomic_replace(source, target) is False

        assert atomic_read_bytes(target) == b'new'
        assert not os.path.exists(source)
        assert replaces.call_count >= 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    @WINDOWS_ONLY
    def test_remove_retries_until_released(self, folder, monkeypatch):
        """The unlink lands after the holder releases the file."""
        path = make_file(folder, 'a.bin', b'old')
        holder = Holder(path)
        unlinks = mock.Mock(wraps=os.unlink)
        monkeypatch.setattr(os, 'unlink', release_on_first_refusal(unlinks, holder))
        sleeps = record_sleeps(monkeypatch)
        with holder:
            assert atomic_remove(path) is True

        assert not os.path.exists(path)
        assert unlinks.call_count >= 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]

    @WINDOWS_ONLY
    def test_remove_gives_up_while_still_held(self, folder, monkeypatch):
        """A file never released ends with the real PermissionError of the unlink."""
        path = make_file(folder, 'a.bin', b'old')
        monkeypatch.setattr(atomic, 'WINDOWS_MAX_ATTEMPT', 3)
        sleeps = record_sleeps(monkeypatch)
        with Holder(path):
            with pytest.raises(PermissionError) as e:
                atomic_remove(path)
        assert e.value.errno == 13
        assert os.path.exists(path)
        assert sleeps.sleeps == [windows_attempt_delay(attempt) for attempt in range(3)]


class TestPosixIgnoresTheHolder:
    """POSIX moves the path on, the holder keeps the inode it opened."""

    @POSIX_ONLY
    def test_write_lands_on_the_first_attempt(self, folder, monkeypatch):
        """The write is not retried, and the holder still reads the old file."""
        path = make_file(folder, 'a.bin', b'old')
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', replaces)
        sleeps = record_sleeps(monkeypatch)
        with Holder(path) as holder:
            atomic_write(path, b'new')
            # the handle of the holder is the old inode, the path is the new one
            assert holder.read() == b'old'
            assert atomic_read_bytes(path) == b'new'

        assert replaces.call_count == 1
        assert sleeps.sleeps == []
        assert tmp_files(folder) == []

    @POSIX_ONLY
    def test_replace_lands_on_the_first_attempt(self, folder, monkeypatch):
        """The move is not retried, and no entry in the way had to be removed."""
        source = make_file(folder, 'source.bin', b'new')
        target = make_file(folder, 'target.bin', b'old')
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', replaces)
        sleeps = record_sleeps(monkeypatch)
        with Holder(target) as holder:
            assert atomic_replace(source, target) is False
            assert holder.read() == b'old'
            assert atomic_read_bytes(target) == b'new'

        assert replaces.call_count == 1
        assert sleeps.sleeps == []
        assert not os.path.exists(source)

    @POSIX_ONLY
    def test_remove_lands_on_the_first_attempt(self, folder, monkeypatch):
        """The unlink is not retried, and the holder keeps reading the removed file."""
        path = make_file(folder, 'a.bin', b'old')
        unlinks = mock.Mock(wraps=os.unlink)
        monkeypatch.setattr(os, 'unlink', unlinks)
        sleeps = record_sleeps(monkeypatch)
        with Holder(path) as holder:
            assert atomic_remove(path) is True
            # the entry is gone, the open handle of the holder outlives it
            assert not os.path.exists(path)
            assert holder.read() == b'old'

        assert unlinks.call_count == 1
        assert sleeps.sleeps == []
