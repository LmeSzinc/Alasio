"""
Base class of the logger tests that run on the real log file.

A test that needs the log file of the process writes it under tests/logger/log
and reads it back; the tests marked `writes_log_file` use this base, the
captured tests of the logger use mock_capture_writer() without touching the
disk.
"""
import pytest

from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.logger.writer import LogWriter


class BaseLoggerTest:
    """
    Base class for logger tests with setup and teardown
    """

    @pytest.fixture(autouse=True)
    def setup_teardown(self):
        """
        Setup and cleanup for each test
        """
        # Store original env values
        original_root = env.PROJECT_ROOT
        original_electron = env.ELECTRON_PID
        # the level is a global of the logger: a test that raises it (DEBUG) has
        # to put it back, or every later capture in the same worker holds the
        # debug lines of the code under test
        original_level = logger._level
        original_traceback_locals = logger.show_traceback_locals

        # Create temp directory for test logs
        self.test_dir = PathStr.new(__file__).uppath(1)
        env.PROJECT_ROOT = self.test_dir
        env.ELECTRON_PID = ""

        # init fd
        writer = LogWriter()
        _ = writer.fd
        logger.set_level('DEBUG')

        yield

        # Cleanup: close file descriptor if exists
        writer = LogWriter()
        writer.close()

        # Restore original env values
        env.PROJECT_ROOT = original_root
        env.ELECTRON_PID = original_electron
        logger.set_level(original_level)
        logger.mute_traceback_locals(not original_traceback_locals)

        # Clean up log directory
        log_dir = self.test_dir / 'log'
        log_dir.folder_rmtree()

    def _read_log_file(self):
        """
        Read content from log file

        Returns:
            str: Log file content
        """
        log_file = LogWriter().file

        if not log_file.exists():
            return ''

        return log_file.atomic_read_text()
