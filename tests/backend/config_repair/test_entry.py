"""
Tests of the repair process entry, see alasio/backend/config_repair/entry.py.

The entry prepares the process the repair runs in -- its root, its role, its
logger -- and hands over to the repair runtime. What a run does and what the pipe
carries is the business of alasio.backend.config_repair.runner, tested there.
"""
import ast

import pytest

from alasio.backend.config_repair import entry as entry_module, runner as runner_module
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
    role = env.PROCESS_ROLE
    yield
    env.set_project_root(root)
    env.PROCESS_ROLE = role
    logger.mute_clear()


@pytest.fixture
def runner(monkeypatch):
    """
    Stand in for the repair runtime, recording what the entry handed over.

    Returns:
        list: One (jobs, conn) pair per call of main()
    """
    calls = []

    def main(jobs, child_conn):
        calls.append((jobs, child_conn))

    monkeypatch.setattr(runner_module, 'main', main)
    return calls


def call_entry(conn, job_names=('a',), project_root='/the/root'):
    """
    Run the repair entry the way the manager spawns it.

    Args:
        conn (FakeConn): The parent end of the pipe
        job_names (tuple[str, ...]): Config names of the run
        project_root (str): Project root the manager passes
    """
    return entry_module.config_repair_entry(job_names, conn, project_root)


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
        # The entry has no module level import at all: it only hands over
        assert imported == set(), imported


class TestEntry:
    """
    Tests of config_repair_entry().
    """

    def test_sets_the_root_and_the_role(self, restore, runner):
        """The models load the way the backend loads them, under its root."""
        call_entry(FakeConn(), ('a',), '/the/root')
        assert env.PROJECT_ROOT == '/the/root'
        assert env.PROCESS_ROLE == 'backend'

    def test_without_a_root_the_process_keeps_its_own(self, restore, runner):
        """An entry spawned without a root does not reset it to the cwd."""
        env.set_project_root('/a/root')
        call_entry(FakeConn(), ('a',), '')
        assert env.PROJECT_ROOT == '/a/root'

    def test_mutes_the_logger(self, monkeypatch, restore, runner):
        """The child never opens the log file the supervisor is writing."""
        calls = []
        real_mute = logger.mute

        def counting_mute(**kwargs):
            calls.append(kwargs)
            real_mute(**kwargs)

        monkeypatch.setattr(logger, 'mute', counting_mute)
        call_entry(FakeConn(), ('a',))
        assert calls == [{'all': True}]
        assert isinstance(logger._writer.fd, PseudoStream)

    def test_hands_the_jobs_and_the_pipe_to_the_runner(self, restore, runner):
        """The entry prepares the process; every decision about the run is the
        runner's"""
        conn = FakeConn()
        call_entry(conn, ('a', 'b'))

        assert len(runner) == 1
        jobs, handed_conn = runner[0]
        assert jobs == ('a', 'b')
        assert handed_conn is conn
