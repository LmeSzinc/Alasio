"""
Tests of the warmup process entry, see alasio/backend/pyc_warm/entry.py.

The entry prepares the process the warmup runs in -- its root, its bytecode
writing, its logger -- and hands over to the warmup runtime. What a run does and
what the pipe carries is the business of alasio.backend.pyc_warm.runner, tested
there.
"""
import ast
import sys

import pytest

from alasio.backend.pyc_warm import entry as entry_module, runner as runner_module
from alasio.ext import env
from alasio.logger import logger
from alasio.logger.writer import PseudoStream

pytestmark = [
    pytest.mark.parallel,
]


class FakeConn:
    """
    The parent end of the pipe, as the entry hands it over.
    """


@pytest.fixture
def restore():
    """
    Restore the process state the entry sets.

    Yields:
        None: The block of the test
    """
    root = env.PROJECT_ROOT
    flag = sys.dont_write_bytecode
    yield
    env.set_project_root(root)
    sys.dont_write_bytecode = flag
    logger.mute_clear()


@pytest.fixture
def runner(monkeypatch):
    """
    Stand in for the warmup runtime, recording what the entry handed over.

    Returns:
        list: One child connection per call of main()
    """
    calls = []

    def main(child_conn):
        calls.append(child_conn)

    monkeypatch.setattr(runner_module, 'main', main)
    return calls


def call_entry(conn, project_root='/the/root'):
    """
    Run the warmup entry the way the manager spawns it.

    Args:
        conn (FakeConn): The parent end of the pipe
        project_root (str): Project root the manager passes
    """
    return entry_module.pyc_warm_entry('pyc_warm', 'pyc_warm', conn, project_root)


class TestProcessBoundary:
    """
    Tests of the import contract of the entry module.
    """

    def test_module_level_imports_are_stdlib_only(self):
        """The backend imports this module to spawn, it must stay light."""
        source = open(entry_module.__file__, encoding='utf-8').read()
        tree = ast.parse(source)
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                imported.update(alias.name.partition('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.partition('.')[0])
        assert imported <= {'sys'}, imported


class TestEntry:
    """
    Tests of pyc_warm_entry().
    """

    def test_sets_the_project_root(self, restore, runner):
        """The mods of the run are the ones of the root it is given."""
        call_entry(FakeConn(), '/the/root')
        assert env.PROJECT_ROOT == '/the/root'

    def test_without_a_root_the_process_keeps_its_own(self, restore, runner):
        """An entry spawned without a root does not reset it to the cwd."""
        env.set_project_root('/a/root')
        call_entry(FakeConn(), '')
        assert env.PROJECT_ROOT == '/a/root'

    def test_enables_bytecode_writing(self, monkeypatch, restore, runner):
        """The modules the run imports are cached like the ones it compiles."""
        monkeypatch.setattr(sys, 'dont_write_bytecode', True)
        call_entry(FakeConn(), '/the/root')
        assert sys.dont_write_bytecode is False
        assert len(runner) == 1

    def test_mutes_the_logger(self, monkeypatch, restore, runner):
        """The warmup never opens the log file of the release."""
        calls = []
        real_mute = logger.mute

        def counting_mute(**kwargs):
            calls.append(kwargs)
            real_mute(**kwargs)

        monkeypatch.setattr(logger, 'mute', counting_mute)
        call_entry(FakeConn(), '/the/root')
        # stdout, the log file and the backend, before the first line of the
        # run: a spawn child inherits argv[0] from the supervisor, so the file
        # it would derive is the one gui.py is writing at that same moment
        assert calls == [{'all': True}]
        # The writer really is muted, not only told to be
        assert isinstance(logger._writer.fd, PseudoStream)

    def test_hands_the_pipe_to_the_runner(self, restore, runner):
        """The entry prepares the process; every decision about the run -- and
        what the pipe carries -- is the runner's"""
        conn = FakeConn()
        call_entry(conn)

        assert len(runner) == 1
        assert runner[0] is conn
