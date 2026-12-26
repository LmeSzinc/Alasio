"""
Tests of logger.mute() that close and reopen the real log file.

The tests open and check the handle of the log file of the process, so the file
is marked `writes_log_file` and the log file guard of tests/conftest.py stays off
for it.
"""
import pytest

from alasio.logger import logger
from alasio.logger.writer import LogWriter, PseudoStream
from tests.logger.base import BaseLoggerTest

pytestmark = [
    pytest.mark.writes_log_file,
]


class TestMuteReal(BaseLoggerTest):
    """The file handle logger.mute(fd=True) and mute_clear() close."""

    def test_mute_fd(self):
        """
        Test muting and unmuting file output
        """
        writer = LogWriter()

        # The base fixture opened the log file: muting has to close that fd
        # instead of leaking it (a leaked handle keeps the file locked on
        # Windows and blocks cleanup).
        old_fd = writer.fd
        assert not old_fd.closed

        # Mute fd
        logger.mute(fd=True)
        assert old_fd.closed, 'mute(fd=True) leaked the open log file'
        assert isinstance(writer.fd, PseudoStream)

        # Log something while muted
        logger.info('Muted file message')
        content = self._read_log_file()
        assert 'Muted file message' not in content

        # Clear mute
        logger.mute_clear()
        assert not isinstance(writer.fd, PseudoStream)
        assert not writer.fd.closed

        # Log something after clearing mute
        logger.info('Unmuted file message')
        content = self._read_log_file()
        assert 'Unmuted file message' in content

    def test_mute_clear_closes_a_real_fd(self):
        """
        mute_clear() without a preceding mute must close the cached real fd
        instead of dropping it
        """
        writer = LogWriter()
        old_fd = writer.fd
        assert not old_fd.closed

        logger.mute_clear()

        assert old_fd.closed, 'mute_clear() dropped an open log file without closing it'
        assert not writer.fd.closed
