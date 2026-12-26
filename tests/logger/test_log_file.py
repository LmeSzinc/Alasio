"""
The name of the log file a block and the process write, without writing it.

The tests that write the log files and read them back live in
test_log_file_real.py.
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


class TestLogFile(BaseLoggerTest):
    """The name of the file a block writes to."""

    def test_resetting_reports_the_name_it_dropped(self):
        """set_name(None) drops the override and says which one it dropped."""
        writer = LogWriter()
        with logger.log_file('dropped'):
            assert writer.name == 'dropped'
            assert writer.set_name(None) == 'dropped'
        # the file of the process is in force again, its name computed from
        # sys.argv[0]
        assert writer.name == LogWriter().name
        assert writer.file.name.endswith(f'_{writer.name}.txt')

    @pytest.mark.parametrize('name', [
        'a/b',
        'a\\b',
        'a:b',
        '..',
        '',
    ])
    def test_a_name_that_is_not_a_file_name_is_refused(self, name):
        """A name is a file name, not a path: it cannot leave the log folder."""
        with pytest.raises(ValueError):
            with logger.log_file(name):
                pass


class TestLogFileWhenCaptured(BaseLoggerTest):
    """A captured writer has no file to switch."""

    def test_the_block_only_nests(self):
        """A capture inside a named block captures the lines of the block."""
        with logger.mock_capture_writer() as capture:
            with logger.log_file('20260101_120000_my_config'):
                logger.info('Captured line')
        assert capture.concat() == 'INFO | Captured line\n'

    def test_the_name_does_not_leak_out_of_the_capture(self):
        """The real writer of the process keeps the file it had."""
        writer = LogWriter()
        writer.set_name(None)
        before = writer.name
        with logger.mock_capture_writer():
            with logger.log_file('captured'):
                logger.info('Captured line')
        assert writer.name == before
        assert writer.file == log_path(before)


class TestModuleName(BaseLoggerTest):
    """The name of the process, the file a line outside a block goes to."""

    @pytest.mark.parametrize('argv, expected', [
        # python -m a.b: argv[0] is the path of the module file
        ([program_path('pack', 'alasio', 'deploy_dev', 'pack_server', 'main.py')], 'main'),
        # python -m a: argv[0] is the __main__.py of the package, whose stem
        # says nothing, the folder names the program
        ([program_path('pack', 'alasio', 'deploy_dev', 'pack_server', '__main__.py')], 'pack_server'),
        # a script run by path
        ([program_path('pack', 'run_pack_server.py')], 'run_pack_server'),
        # python -c and a script from stdin have no module to name
        (['-c'], '-c'),
    ])
    def test_the_program_name_of_argv(self, monkeypatch, argv, expected):
        """The name follows what python -m and a script put in sys.argv[0]."""
        monkeypatch.setattr(sys, 'argv', argv)
        writer = LogWriter()
        # drop the name the fixture of the test computed from the argv of pytest
        writer.set_name(None)
        assert writer.name == expected

    def test_the_default_file_is_named_after_the_module(self, monkeypatch):
        """Without a block, a line goes to the file of the program."""
        monkeypatch.setattr(sys, 'argv', [program_path('pack', 'pack_server', 'main.py')])
        writer = LogWriter()
        writer.set_name(None)
        assert writer.name == 'main'
        assert writer.file.name == f'{TODAY}_main.txt'
