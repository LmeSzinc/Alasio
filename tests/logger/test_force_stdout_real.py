"""
Tests for logger.force_stdout(): the stdout output of a block in electron mode.

In electron mode the logger normally writes the log file only, while the webapp
reads the stdout of the process chain for its startup log. A failure that must
reach the webapp enters force_stdout() and gets both destinations, with plain
text on stdout because the reader is not a terminal.

The tests write and read the real log file, so the file is marked
`writes_log_file` and the log file guard of tests/conftest.py stays off for it.
"""
import io

import pytest

from alasio.ext.cache import cached_property_threadsafe
from alasio.logger import logger
from alasio.logger.writer import LogWriter
from tests.logger.base import BaseLoggerTest

pytestmark = [
    pytest.mark.writes_log_file,
]


class TestForceStdout(BaseLoggerTest):
    """The stdout output a block restores in electron mode."""

    @pytest.fixture
    def electron_stdout(self):
        """
        Make the process writer behave like electron mode and capture stdout

        Yields:
            io.StringIO: The captured stdout
        """
        writer = LogWriter()
        previous_electron = writer.is_electron
        previous_plain = writer.plain_stdout
        stream = io.StringIO()
        cached_property_threadsafe.set(writer, 'stdout', stream)
        writer.is_electron = True
        try:
            yield stream
        finally:
            cached_property_threadsafe.pop(writer, 'stdout')
            writer.is_electron = previous_electron
            writer.plain_stdout = previous_plain

    def test_electron_mode_writes_the_file_only(self, electron_stdout):
        """Outside the block the electron mode suppresses the stdout output"""
        logger.info('Only file')
        assert 'Only file' in self._read_log_file()
        assert electron_stdout.getvalue() == ''

    def test_the_block_writes_the_file_and_stdout(self, electron_stdout):
        """Inside the block the line reaches both the file and stdout"""
        with logger.force_stdout():
            logger.info('Both outputs')
        assert 'Both outputs' in self._read_log_file()
        assert '| INFO | Both outputs\n' in electron_stdout.getvalue()

    def test_the_block_writes_plain_text_without_terminal_colors(self, electron_stdout):
        """The webapp is not a terminal: the stdout traceback has no ANSI codes"""
        try:
            raise ValueError('boom')
        except ValueError:
            with logger.force_stdout():
                logger.exception('Failed')
        output = electron_stdout.getvalue()
        assert 'Traceback' in output
        assert 'ValueError: boom' in output
        assert '\x1b' not in output
        content = self._read_log_file()
        assert 'Traceback' in content
        assert 'ValueError: boom' in content

    def test_the_stdout_is_suppressed_again_after_the_block(self, electron_stdout):
        """The electron mode is restored when the block ends"""
        with logger.force_stdout():
            logger.info('Inside')
        logger.info('Outside')
        output = electron_stdout.getvalue()
        assert 'Inside' in output
        assert 'Outside' not in output
        content = self._read_log_file()
        assert 'Inside' in content
        assert 'Outside' in content

    def test_a_nested_block_keeps_stdout_until_the_outer_block_ends(self, electron_stdout):
        """Nested blocks restore the outer state, not the electron mode"""
        with logger.force_stdout():
            logger.info('Outer')
            with logger.force_stdout():
                logger.info('Inner')
            logger.info('Outer again')
        logger.info('After')
        output = electron_stdout.getvalue()
        assert 'Outer' in output
        assert 'Inner' in output
        assert 'Outer again' in output
        assert 'After' not in output

    def test_normal_mode_keeps_the_rich_traceback(self, electron_stdout):
        """Without electron mode the terminal renders the rich traceback"""
        writer = LogWriter()
        writer.is_electron = False
        try:
            raise ValueError('boom')
        except ValueError:
            with logger.force_stdout():
                logger.exception('Failed')
        assert '\x1b' in electron_stdout.getvalue()
        assert writer.is_electron is False
        assert writer.plain_stdout is False
