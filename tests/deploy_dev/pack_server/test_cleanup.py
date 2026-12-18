"""
Tests for the workspace record of a run: cleanup.WorkspaceCleanup.

The class is the one place that decides which files of a workspace a run keeps
and which it removes. The pack server flow reaches it through RepoBase (see
test_repo_base.TestTouch and test_repo.TestCleanup); these tests pin the class
itself, independent of the flow that uses it.
"""
import pytest

from alasio.deploy_dev.pack_server import cleanup
from alasio.deploy_dev.pack_server.cleanup import WorkspaceCleanup
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import join_path

pytestmark = [
    pytest.mark.parallel,
]


class TestTouch:
    """The record of the files a run uses: only the files of the workspace."""

    @pytest.fixture
    def workspace(self, fs, run_dir):
        """Workspace of the tests, the folder the record is relative to."""
        return run_dir.joinpath('workspace')

    def test_file_of_the_workspace(self, fs, workspace):
        """A file below the workspace is recorded relative to it."""
        file = workspace.joinpath('a.zip')
        fs.create_file(file, contents=b'x')
        run = WorkspaceCleanup(workspace)
        run.touch(file)
        assert run.touched() == {'a.zip'}

    def test_str_workspace_is_accepted(self, fs, workspace):
        """A plain str workspace is normalized like the PathStr of the flow."""
        file = workspace.joinpath('a.zip')
        fs.create_file(file, contents=b'x')
        run = WorkspaceCleanup(str(workspace))
        run.touch(file)
        assert run.touched() == {'a.zip'}

    def test_record_is_a_set(self, fs, workspace):
        """Touching the same file twice records it once."""
        file = workspace.joinpath('a.zip')
        fs.create_file(file, contents=b'x')
        run = WorkspaceCleanup(workspace)
        run.touch(file)
        run.touch(file)
        assert run.touched() == {'a.zip'}

    def test_touched_is_a_copy(self, fs, workspace):
        """A caller cannot change the record of the run by mutating the answer."""
        file = workspace.joinpath('a.zip')
        fs.create_file(file, contents=b'x')
        run = WorkspaceCleanup(workspace)
        run.touch(file)
        run.touched().clear()
        assert run.touched() == {'a.zip'}

    def test_path_outside_the_workspace(self, fs, workspace):
        """A path of another tree is a broken step, not a file of the run."""
        with pytest.raises(ValueError) as e:
            WorkspaceCleanup(workspace).touch('/run/elsewhere/latest.pack')
        assert str(e.value) == (
            f'Touched path is not a file of the workspace of "workspace": '
            f'"/run/elsewhere/latest.pack"')

    def test_workspace_itself(self, fs, workspace):
        """The workspace is not a file of the run: it would preserve the whole tree."""
        with pytest.raises(ValueError) as e:
            WorkspaceCleanup(workspace).touch(workspace)
        assert str(e.value) == (
            f'Touched path is not a file of the workspace of "workspace": '
            f'"{workspace}"')

    def test_relative_path(self, fs, workspace):
        """A relative path is not a file of the workspace, the steps pass absolute ones."""
        with pytest.raises(ValueError):
            WorkspaceCleanup(workspace).touch('a.zip')

    def test_traversal_out_of_the_workspace(self, fs, workspace):
        """A path that leaves the workspace through '..' is refused by the path rules."""
        path = join_path(join_path(workspace, '..'), 'other', 'a.zip')
        with pytest.raises(ValueError) as e:
            WorkspaceCleanup(workspace).touch(path)
        assert str(e.value) == (
            f'Touched path is not a file of the workspace of "workspace": '
            f'"{path}": Path component cannot be directory pointer: ".."')

    @pytest.mark.parametrize('name, reason', [
        ('a.zip:', 'Path component should not contain character: ":"'),
        ('a.zip.', 'Path component cannot end with a <dot>'),
        ('a.zip ', 'Path component cannot end with a <space>'),
        ('CON.zip', 'Path component cannot be reserved system name: CON'),
    ])
    def test_name_the_path_rules_refuse(self, fs, workspace, name, reason):
        """A name a filesystem or a mirror cannot carry has no entry of its own."""
        path = workspace.joinpath(name)
        with pytest.raises(ValueError) as e:
            WorkspaceCleanup(workspace).touch(path)
        assert str(e.value).endswith(f'"{path}": {reason}')


class TestRun:
    """The removal of everything the run did not touch."""

    @pytest.fixture
    def workspace(self, fs, run_dir):
        """Workspace of the tests, with the entries a run may leave behind."""
        workspace = run_dir.joinpath('workspace')
        fs.create_file(workspace.joinpath('latest.json'), contents=b'1')
        fs.create_file(workspace.joinpath('c1').joinpath('keep.zip'), contents=b'x')
        fs.create_file(workspace.joinpath('c1').joinpath('stale.zip'), contents=b'x')
        fs.create_file(workspace.joinpath('c0').joinpath('old.zip'), contents=b'x')
        fs.create_file(workspace.joinpath('notes.txt'), contents=b'x')
        return workspace

    def test_stale_entries_removed_and_touched_kept(self, fs, workspace):
        """A stale file goes, a stale version folder goes whole, a touched file stays."""
        run = WorkspaceCleanup(workspace)
        run.touch(workspace.joinpath('latest.json'))
        run.touch(workspace.joinpath('c1').joinpath('keep.zip'))

        with logger.mock_capture_writer() as capture:
            removed = run.run()

        # the two stale files and the stale folder are removed, the third file
        # of the tree (notes.txt) is removed too: three files and one folder
        assert removed == 4
        assert workspace.joinpath('latest.json').isfile()
        assert workspace.joinpath('c1').joinpath('keep.zip').isfile()
        assert not workspace.joinpath('c1').joinpath('stale.zip').exists()
        assert not workspace.joinpath('c0').exists()
        assert not workspace.joinpath('notes.txt').exists()

        # the removal is a progress report: one numbered line per entry, the key
        # relative to the workspace and the folder mark; the cleanup takes no
        # stat per entry, so the line carries no size
        assert capture.concat() == """\
INFO |   DEL     1/4              c0/old.zip
INFO |   DEL     2/4              c0  folder
INFO |   DEL     3/4              c1/stale.zip
INFO |   DEL     4/4              notes.txt
INFO | Cleaned up "workspace": 2 files kept, 4 removed
"""

    def test_nothing_touched_removes_the_tree(self, fs, workspace):
        """A run that declares nothing keeps nothing of the workspace."""
        with logger.mock_capture_writer() as capture:
            removed = WorkspaceCleanup(workspace).run()

        # five files and the two folders that held them, the workspace root
        # itself is not an entry of its own tree
        assert removed == 7
        assert not workspace.joinpath('c0').exists()
        assert not workspace.joinpath('c1').exists()
        assert not workspace.joinpath('notes.txt').exists()
        assert capture.concat() == """\
INFO |   DEL     1/7              c0/old.zip
INFO |   DEL     2/7              c0  folder
INFO |   DEL     3/7              c1/keep.zip
INFO |   DEL     4/7              c1/stale.zip
INFO |   DEL     5/7              c1  folder
INFO |   DEL     6/7              latest.json
INFO |   DEL     7/7              notes.txt
INFO | Cleaned up "workspace": 0 files kept, 7 removed
"""

    def test_missing_workspace_removes_nothing(self, fs, run_dir):
        """A workspace that does not exist yet is an empty tree, not an error."""
        workspace = run_dir.joinpath('missing')
        with logger.mock_capture_writer() as capture:
            removed = WorkspaceCleanup(workspace).run()
        assert removed == 0
        assert capture.concat() == 'INFO | Cleaned up "missing": 0 files kept, 0 removed\n'

    def test_removal_is_best_effort(self, fs, workspace, monkeypatch):
        """A file the filesystem refuses to remove is logged and left, run() returns."""
        stale = workspace.joinpath('notes.txt')
        original = cleanup.file_remove

        def fail(file):
            if str(file) == str(stale):
                # the answer of file_remove() for a path it did not remove: the
                # caller looks the path up to tell a refused removal from an
                # entry another process removed
                return False
            return original(file)

        monkeypatch.setattr(cleanup, 'file_remove', fail)
        with logger.mock_capture_writer() as capture:
            removed = WorkspaceCleanup(workspace).run()

        log = capture.concat()
        # the removal is the one report of the run: the entries in the order the
        # removal walked them, then the one it could not remove, named by its key
        # of the workspace and left to the next run
        assert log == """\
INFO |   DEL     1/7              c0/old.zip
INFO |   DEL     2/7              c0  folder
INFO |   DEL     3/7              c1/keep.zip
INFO |   DEL     4/7              c1/stale.zip
INFO |   DEL     5/7              c1  folder
INFO |   DEL     6/7              latest.json
INFO |   DEL     7/7              notes.txt
WARNING | Failed to remove stale file "notes.txt"
INFO | Cleaned up "workspace": 0 files kept, 6 removed, 1 left to the next run
"""
        assert stale.isfile()
        # the two folders are removed: every other file left them empty
        assert not workspace.joinpath('c0').exists()
        assert not workspace.joinpath('c1').exists()
        assert removed == 6

    def test_a_failed_removal_is_reported_before_the_next_entry(
            self, fs, workspace, monkeypatch):
        """Each DEL line precedes its own removal, and a failure follows its line.

        The line is written through the on_progress of the entry right before
        its removal starts: the warning of an entry that could not be removed
        comes before the line of the next entry, not after the whole plan.
        """
        stale = workspace.joinpath('c0').joinpath('old.zip')
        original = cleanup.file_remove

        def fail(file):
            if str(file) == str(stale):
                return False
            return original(file)

        monkeypatch.setattr(cleanup, 'file_remove', fail)
        with logger.mock_capture_writer() as capture:
            removed = WorkspaceCleanup(workspace).run()

        assert capture.concat() == """\
INFO |   DEL     1/7              c0/old.zip
WARNING | Failed to remove stale file "c0/old.zip"
INFO |   DEL     2/7              c0  folder
WARNING | Failed to remove stale folder "c0"
INFO |   DEL     3/7              c1/keep.zip
INFO |   DEL     4/7              c1/stale.zip
INFO |   DEL     5/7              c1  folder
INFO |   DEL     6/7              latest.json
INFO |   DEL     7/7              notes.txt
INFO | Cleaned up "workspace": 0 files kept, 5 removed, 2 left to the next run
"""
        assert stale.isfile()
        assert workspace.joinpath('c0').isdir()
        assert removed == 5
