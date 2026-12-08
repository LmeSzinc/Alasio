"""
Tests of an open handle during an atomic write, on the in-memory filesystem.

The fake filesystem models POSIX: a file object holds the FakeFile record it
opened, so a replaced or removed path keeps its content for the handles that
were opened before it. Every operation that touches the record takes the same
state lock, so a second handle of the path is simply another view of the same
inode, and no handle ever blocks another one.

That is the POSIX half of the story, and it is worth a test of its own: this
file runs on every platform, while the real Windows refusal of a held file can
only be observed by test_atomic_lock_real.py on a CI Windows runner. What the
fake filesystem can not model is the Windows sharing rule itself: it has no
share mode and no registry of the handles open on a path, so an open handle
there never turns a replace or an unlink into a PermissionError, and the retry
loops are left to the Windows runner. TestTheFakeFilesystemHasNoSharingRule
pins that boundary, so adding the emulation later is a decision, not an
accident.
"""
import os
from unittest import mock

import pytest

from alasio.ext.path import atomic
from alasio.ext.path.atomic import (
    atomic_read_bytes, atomic_remove, atomic_replace, atomic_write, is_tmp_file, windows_attempt_delay
)
from alasio.testing.filesystem import fs  # noqa: F401
from tests.ext.path.atomic.helpers import break_function, record_sleeps


def tmp_files():
    """
    List the leftover tmp files of the atomic writes in the folder of a test.

    Returns:
        list[str]: Names of the tmp files below /data
    """
    return [name for name in os.listdir('/data') if is_tmp_file(name)]


class TestHeldHandleInTheFakeFilesystem:
    """A handle open on the path is not a conflict: the single attempt lands."""

    def test_write_lands_on_the_first_attempt(self, fs, monkeypatch):
        """The handle keeps the old content, the path holds the new one."""
        fs.create_file('/data/a.bin', contents=b'old')
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', replaces)
        sleeps = record_sleeps(monkeypatch)

        with open('/data/a.bin', 'rb') as held:
            atomic_write('/data/a.bin', b'new')
            # the handle of the writer is the inode it opened, the path moved on
            assert held.read() == b'old'
            assert atomic_read_bytes('/data/a.bin') == b'new'

        assert replaces.call_count == 1
        assert sleeps.sleeps == []
        assert tmp_files() == []

    def test_replace_lands_on_the_first_attempt(self, fs, monkeypatch):
        """The move over a held target is not refused, no entry is removed."""
        fs.create_file('/data/source.bin', contents=b'new')
        fs.create_file('/data/target.bin', contents=b'old')
        replaces = mock.Mock(wraps=os.replace)
        monkeypatch.setattr(os, 'replace', replaces)
        sleeps = record_sleeps(monkeypatch)

        with open('/data/target.bin', 'rb') as held:
            assert atomic_replace('/data/source.bin', '/data/target.bin') is False
            assert held.read() == b'old'
            assert atomic_read_bytes('/data/target.bin') == b'new'

        assert replaces.call_count == 1
        assert sleeps.sleeps == []
        assert not os.path.exists('/data/source.bin')

    def test_remove_lands_on_the_first_attempt(self, fs, monkeypatch):
        """The unlink is not refused, the held handle keeps reading the file."""
        fs.create_file('/data/a.bin', contents=b'old')
        unlinks = mock.Mock(wraps=os.unlink)
        monkeypatch.setattr(os, 'unlink', unlinks)
        sleeps = record_sleeps(monkeypatch)

        with open('/data/a.bin', 'rb') as held:
            assert atomic_remove('/data/a.bin') is True
            # the entry is gone, the open handle outlives it like a POSIX inode
            assert not os.path.exists('/data/a.bin')
            assert held.read() == b'old'

        assert unlinks.call_count == 1
        assert sleeps.sleeps == []

    def test_read_succeeds(self, fs, monkeypatch):
        """A held handle never blocks a read, no retry is spent on it."""
        fs.create_file('/data/a.bin', contents=b'old')
        sleeps = record_sleeps(monkeypatch)

        with open('/data/a.bin', 'rb') as held:
            assert atomic_read_bytes('/data/a.bin') == b'old'
            assert held.read() == b'old'

        assert sleeps.sleeps == []

    def test_two_handles_share_the_record(self, fs):
        """A write through one handle is visible to the other, same inode."""
        fs.create_file('/data/a.bin', contents=b'old')
        with open('/data/a.bin', 'rb') as reader:
            assert reader.read() == b'old'
            with open('/data/a.bin', 'wb') as writer:
                writer.write(b'new')
            # the record is shared, the reader does not keep a private copy
            reader.seek(0)
            assert reader.read() == b'new'


class TestTheFakeFilesystemHasNoSharingRule:
    """The boundary between the fake filesystem and the real Windows."""

    @pytest.mark.parametrize('call', [
        pytest.param(lambda: atomic_write('/data/a.bin', b'new'), id='write'),
        pytest.param(lambda: atomic_remove('/data/a.bin'), id='remove'),
    ])
    def test_held_handle_is_never_a_permission_error(self, fs, monkeypatch, call):
        """An open handle does not produce the Windows PermissionError here.

        The fake filesystem has no share mode and no registry of the handles
        open on a path, so it can not turn a replace or an unlink of a held
        file into a refusal, and the Windows retry loops are never entered.
        The real refusal is covered by test_atomic_lock_real.py on a CI
        Windows runner; this test is the boundary that says so.
        """
        fs.create_file('/data/a.bin', contents=b'old')
        sleeps = record_sleeps(monkeypatch)
        with open('/data/a.bin', 'rb'):
            call()
        assert sleeps.sleeps == []

    def test_the_retry_is_still_a_real_loop(self, fs, monkeypatch):
        """The Windows branch is still driven by a patched refusal in memory.

        The sharing rule can not be reproduced, but the loop of the module is
        the one the Windows runner exercises: a patched PermissionError sends
        the call back for another attempt, and the second one lands.
        """
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        fs.create_file('/data/a.bin', contents=b'old')
        error = PermissionError(13, 'Permission denied')
        calls = break_function(monkeypatch, atomic, 'file_replace', [error])

        atomic_write('/data/a.bin', b'new')
        assert atomic_read_bytes('/data/a.bin') == b'new'
        # the refused replace, then the one that landed
        assert len(calls) == 2
        assert sleeps.sleeps == [windows_attempt_delay(0)]
