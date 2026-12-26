"""
Tests of the log files a named block and the process write, on the real disk.

The tests write the log files under tests/logger/log and read them back, so
the file is marked `writes_log_file` and the log file guard of tests/conftest.py
stays off for it.
"""
import os
import sys
from datetime import date

import pytest

from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.logger.writer import LogWriter
from tests.logger.base import BaseLoggerTest

pytestmark = [
    pytest.mark.writes_log_file,
]

TODAY = date.today()


def log_path(name):
    """
    The path of the log file of one name, as the writer names it.

    Returns:
        PathStr: xxx/log/{date}_{name}.txt
    """
    return PathStr.new(env.PROJECT_ROOT).joinpath('log').joinpath(f'{TODAY}_{name}.txt')


def program_path(*parts):
    """
    The path a program file has in sys.argv[0] on this platform.

    The value is always a native path: a windows one on windows and a posix one
    everywhere else, which is what the interpreter puts in argv[0].

    Args:
        parts (str): Components below the root

    Returns:
        str: Absolute path of the program
    """
    return os.path.join(os.sep, *parts)


class TestLogFileReal(BaseLoggerTest):
    """The file a block writes to."""

    def test_the_name_names_the_file(self):
        """The lines of the block land in log/{date}_{name}.txt, and only there."""
        default = LogWriter().file
        default_before = default.atomic_read_text() if default.exists() else ''

        with logger.log_file('20260101_120000_my_config'):
            logger.info('Inside the block')

        named = log_path('20260101_120000_my_config')
        assert named.isfile()
        assert 'Inside the block' in named.atomic_read_text()
        # the default file of the process does not hold the line of the block
        default_after = default.atomic_read_text() if default.exists() else ''
        assert default_after == default_before

    def test_the_lines_after_the_block_go_back(self):
        """A line outside the block is written to the file of the process again."""
        with logger.log_file('20260101_120000_my_config'):
            logger.info('Inside the block')
        logger.info('After the block')

        assert 'After the block' in LogWriter().file.atomic_read_text()
        assert 'After the block' not in log_path('20260101_120000_my_config').atomic_read_text()

    def test_two_blocks_write_two_files(self):
        """Every block has a file of its own; the first one stops at its end."""
        with logger.log_file('first'):
            logger.info('First line')
        with logger.log_file('second'):
            logger.info('Second line')

        assert 'First line' in log_path('first').atomic_read_text()
        assert 'First line' not in log_path('second').atomic_read_text()
        assert 'Second line' in log_path('second').atomic_read_text()

    def test_a_nested_block_restores_the_outer_name(self):
        """The inner block ends inside the outer one, which keeps its file."""
        with logger.log_file('outer'):
            logger.info('Outer line')
            with logger.log_file('inner'):
                logger.info('Inner line')
            logger.info('Outer again')

        assert log_path('inner').atomic_read_text().count('Inner line') == 1
        assert 'Inner line' not in log_path('outer').atomic_read_text()
        outer = log_path('outer').atomic_read_text()
        assert 'Outer line' in outer and 'Outer again' in outer

    def test_the_file_of_a_block_is_closed_at_its_end(self):
        """The handle of the block is closed, so the file is readable on Windows."""
        with logger.log_file('closed_at_end'):
            logger.info('Closing line')
            fd = LogWriter().fd
            assert not fd.closed
        assert fd.closed

    def test_the_same_name_keeps_the_open_file(self):
        """Setting the name that is in force changes nothing, not even the fd.

        A no-op switch that dropped the cached name and set it again would
        close the handle of the file and reopen it for nothing.
        """
        writer = LogWriter()
        with logger.log_file('kept'):
            logger.info('First line')
            fd = writer.fd
            logger.set_log_name('kept')
            assert writer.fd is fd
            assert not fd.closed
            logger.info('Second line')
        text = log_path('kept').atomic_read_text()
        assert 'First line' in text and 'Second line' in text

    def test_the_date_prefix_is_the_day(self):
        """The file of a name carries the date of the day, the default rule."""
        with logger.log_file('dated'):
            logger.info('Dated line')
        path = log_path('dated')
        assert path.name == f'{TODAY}_dated.txt'
        assert path.uppath(1).name == 'log'


class TestModuleNameReal(BaseLoggerTest):
    """The file a line outside a block goes to."""

    def test_a_block_goes_back_to_the_file_of_the_program(self, monkeypatch):
        """After the block the lines land in the file of the program again."""
        monkeypatch.setattr(sys, 'argv', [program_path('pack', 'pack_server', 'main.py')])
        writer = LogWriter()
        writer.set_name(None)
        with logger.log_file('a_config'):
            logger.info('Inside')
            assert writer.file.name == f'{TODAY}_a_config.txt'
        logger.info('Outside')
        assert writer.file.name == f'{TODAY}_main.txt'
        assert 'Outside' in writer.file.atomic_read_text()
