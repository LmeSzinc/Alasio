"""
Tests for the run directory guard of the pack server.

The pack server clones the repos to pack and writes the packs into its run
directory, so it must run in a directory of its own: not the alasio library
itself, not a mod (a game script).

check_run_dir runs its checks once per process (init_once), so the tests of
the scenarios call the undecorated function through the raw_check alias,
and TestCheckRunDirOnce tests the decorator on the decorated one.
"""
import pytest

from alasio.deploy_dev.pack_server.gate import RunDirError, check_run_dir, check_work_dir, is_library_dir
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

# The undecorated check: check_run_dir runs once per process and cannot be
# reset, a test needs the checks to run for every scenario
raw_check = check_run_dir.__wrapped__


pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture
def root(fs, monkeypatch):
    """
    A run directory and the library root in the fake filesystem.

    Returns:
        PathStr: Absolute path of the run directory
    """
    library = PathStr.new(fs.root_dir.path).joinpath('alasio')
    run = PathStr.new(fs.root_dir.path).joinpath('pack_server')
    fs.create_dir(library)
    fs.create_dir(run)
    monkeypatch.setattr(env, 'ALASIO_ROOT', library)
    return run


class TestCheckRunDir:
    """Check the run directory of the pack server, the undecorated check."""

    def test_ok(self, fs, root):
        """A directory of its own is accepted."""
        assert raw_check(root) is None

    def test_default_root(self, fs, root, monkeypatch):
        """The default run directory is env.PROJECT_ROOT."""
        monkeypatch.setattr(env, 'PROJECT_ROOT', root)
        assert raw_check() is None

    def test_not_set(self, fs, root, monkeypatch):
        """An unset run directory is refused."""
        monkeypatch.setattr(env, 'PROJECT_ROOT', PathStr.new(''))
        with pytest.raises(RunDirError) as e:
            raw_check()
        assert 'Run directory is not set' in str(e.value)

    def test_missing(self, fs, root):
        """A run directory that does not exist is refused."""
        with pytest.raises(RunDirError) as e:
            raw_check(root.joinpath('missing'))
        assert 'Run directory does not exist' in str(e.value)

    def test_not_a_folder(self, fs, root):
        """A file as the run directory is refused."""
        fs.create_file(root.joinpath('file'))
        with pytest.raises(RunDirError) as e:
            raw_check(root.joinpath('file'))
        assert 'Run directory is not a folder' in str(e.value)

    def test_library_itself(self, fs, root):
        """The alasio library itself is refused."""
        with pytest.raises(RunDirError) as e:
            raw_check(env.ALASIO_ROOT)
        assert 'Cannot run in the alasio library' in str(e.value)

    def test_inside_library(self, fs, root):
        """A folder inside the alasio library is refused."""
        inside = env.ALASIO_ROOT.joinpath('pack_server')
        fs.create_dir(inside)
        with pytest.raises(RunDirError) as e:
            raw_check(inside)
        assert 'Cannot run in the alasio library' in str(e.value)

    @pytest.mark.parametrize('path', [
        # the only marker of a mod, see ModEntry.is_mod
        'module/config/_index/mod_entry.yaml',
    ])
    def test_mod(self, fs, root, path):
        """A mod (a game script) is refused."""
        fs.create_file(root.joinpath(path), contents='name: m\n')
        with pytest.raises(RunDirError) as e:
            raw_check(root)
        assert 'Cannot run in a mod' in str(e.value)

    @pytest.mark.parametrize('path', [
        # the outputs and the folders of a mod are not what makes it one
        'module/config/_index/config.index.json',
        'module/main.py',
        'assets/cn/a.png',
        # the removed declaration, a file of it does not make a mod
        'module/config/const.py',
    ])
    def test_not_a_mod(self, fs, root, path):
        """A folder that only holds files of a mod layout is accepted."""
        fs.create_file(root.joinpath(path), contents='')
        assert raw_check(root) is None


class TestCheckRunDirOnce:
    """The check of the decorated function runs once per process, see init_once."""

    def test_runs_once(self, fs, root, monkeypatch):
        """After the check of the process, a call with a run directory that would fail does nothing."""
        missing = root.joinpath('missing')
        # the bare check refuses the missing directory
        with pytest.raises(RunDirError):
            raw_check(missing)
        # init_once cannot be reset and the test process may have checked
        # before, the property below holds either way: after a call that did
        # not raise, the next call does not check again
        monkeypatch.setattr(env, 'PROJECT_ROOT', root)
        assert check_run_dir() is None
        monkeypatch.setattr(env, 'PROJECT_ROOT', missing)
        assert check_run_dir() is None


class TestIsLibraryDir:
    """Check whether a folder is the alasio library."""

    def test_run_dir(self, fs, root):
        """A directory of its own is not the library."""
        assert is_library_dir(root) is False

    def test_library_dir(self, fs, root):
        """The library root and the folders inside it are the library."""
        assert is_library_dir(env.ALASIO_ROOT) is True
        assert is_library_dir(env.ALASIO_ROOT.joinpath('deploy_dev')) is True
        # a folder with the same name prefix is not inside the library
        assert is_library_dir(env.ALASIO_ROOT + '_backup') is False


class TestCheckWorkDir:
    """The work directory of the CI entry must not overlap the source repo."""

    def test_ok(self, fs, root):
        """A separate folder, even one that does not exist yet, is accepted."""
        repo = root.joinpath('repo')
        fs.create_dir(repo)
        assert check_work_dir(root.joinpath('work'), repo) is None

    def test_not_a_folder(self, fs, root):
        """A file as work directory is refused."""
        fs.create_file(root.joinpath('file'))
        with pytest.raises(RunDirError, match='not a folder'):
            check_work_dir(root.joinpath('file'))

    def test_library(self, fs, root):
        """The alasio library and its subfolders are refused."""
        with pytest.raises(RunDirError, match='alasio library'):
            check_work_dir(env.ALASIO_ROOT)
        inside = env.ALASIO_ROOT.joinpath('work')
        fs.create_dir(inside)
        with pytest.raises(RunDirError, match='alasio library'):
            check_work_dir(inside)

    def test_mod(self, fs, root):
        """A mod folder is refused as work directory."""
        fs.create_file(root.joinpath('module/config/_index/mod_entry.yaml'), contents='name: m\n')
        with pytest.raises(RunDirError, match='a mod as work directory'):
            check_work_dir(root)

    @pytest.mark.parametrize('work, repo', [
        # equal
        ('repo', 'repo'),
        # work directory inside the source repo
        ('repo/work', 'repo'),
        # source repo inside the work directory
        ('work', 'work/repo'),
    ])
    def test_overlap(self, fs, root, work, repo):
        """A work directory overlapping the source checkout is refused."""
        fs.create_dir(root.joinpath('repo'))
        fs.create_dir(root.joinpath('work'))
        with pytest.raises(RunDirError, match='overlaps the source repository'):
            check_work_dir(root.joinpath(work), root.joinpath(repo))

    def test_source_repo_may_be_a_mod(self, fs, root):
        """The source checkout may be a mod; only the work directory is restricted."""
        repo = root.joinpath('repo')
        fs.create_file(repo.joinpath('module/config/_index/mod_entry.yaml'), contents='name: m\n')
        assert check_work_dir(root.joinpath('work'), repo) is None
