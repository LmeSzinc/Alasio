"""
Tests for GitOverCdnBase: the workspace, the window and the clock of a build.

Every test builds a MockGitRepo of a linear chain of commits and a config of the
in-memory filesystem, so the tree of the workspace and the commits the window
names are both readable in the assertion. The lookback itself is covered by the
tests of the pack server; what is pinned here is that the base hands it out
unchanged, that MaxCommitCount counts the latest commit, and that the time of a
build comes from the commit and never from the machine.
"""
import pytest

from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.pack_server.cleanup import WorkspaceCleanup
from alasio.deploy_dev.pack_server.lookback import PackRepoLookback
from alasio.deploy_dev.pack_server.model import ConfigError, LookbackConfig, RepoConfig
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.git.stage.hashobj import blob_hash
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.git_over_cdn.conftest import join_path

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'


def make_repo(times, branch='master', tz=0):
    """
    Build a mock repo of a linear commit chain on a branch.

    The commits are named 'c0', 'c1', ..., 'c{i}' is the parent of 'c{i+1}',
    the branch and the head are the newest commit.

    Args:
        times (list[int]): Committer time of each commit, oldest commit first
        branch (str): Branch to register. Defaults to 'master'
        tz (int): Timezone offset of the commits, in minutes. Defaults to 0

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    parent = None
    for index, moment in enumerate(times):
        sha1 = f'c{index}'
        repo.register_commit(
            sha1, parents=[parent] if parent else None, author_time=moment, author_tz=tz)
        parent = sha1
    repo.register_branch(branch, parent)
    repo.register_head(parent)
    return repo


def make_config(branch='master', author='LmeSzinc', repo='AzurLaneAutoScript', **lookback):
    """
    Build a config of a repo, every lookback restriction is 0 (no limit) by default.

    Args:
        branch (str): RepoConfig.Branch. Defaults to 'master'
        author (str): RepoConfig.Author. Defaults to 'LmeSzinc'
        repo (str): RepoConfig.Repo. Defaults to 'AzurLaneAutoScript'
        **lookback: Fields of LookbackConfig, see LookbackConfig

    Returns:
        GitOverCdnModel: The config
    """
    options = dict(MaxCommitCount=0, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0)
    options.update(lookback)
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE, Author=author, Repo=repo, Branch=branch),
        Lookback=LookbackConfig(**options))


class TestWorkspace:
    """The folder of a repo in the run directory."""

    def test_workspace(self, fs, run_dir):
        """The workspace is pack/{Author}_{Repo}_{Branch} under the run directory."""
        base = GitOverCdnBase(make_repo([0]), make_config())

        assert base.workspace == join_path(
            run_dir, 'pack', 'LmeSzinc_AzurLaneAutoScript_master')

    def test_branch_with_a_separator(self, fs, run_dir):
        """A branch with a path separator would nest the workspace in another repo's folder."""
        with pytest.raises(ConfigError) as e:
            GitOverCdnBase(make_repo([0]), make_config(branch='feature/x'))
        assert str(e.value).startswith('Invalid workspace name "LmeSzinc_AzurLaneAutoScript_feature/x"')

    def test_name_the_path_rules_refuse(self, fs, run_dir):
        """A character a filesystem or a mirror cannot carry has no workspace either."""
        with pytest.raises(ConfigError, match='Invalid workspace name'):
            GitOverCdnBase(make_repo([0]), make_config(author='Lme:Szinc'))

    def test_nothing_is_written_by_the_constructor(self, fs, run_dir):
        """The base names the tree, the steps write it."""
        base = GitOverCdnBase(make_repo([0]), make_config())

        assert isinstance(base.cleanup, WorkspaceCleanup)
        assert not base.workspace.exists()


class TestTouch:
    """The record of the files a run uses, delegated to the cleanup."""

    def test_touch_records_a_relative_path(self, fs, run_dir):
        """A file below the workspace is recorded relative to it."""
        base = GitOverCdnBase(make_repo([0]), make_config())
        file = base.workspace.joinpath('latest.json')
        fs.create_file(file, contents=b'{}')

        base.touch(file)

        assert base.touched() == {'latest.json'}
        assert base.touched() == base.cleanup.touched()

    def test_touch_outside_the_workspace(self, fs, run_dir):
        """A path of another tree is refused, the cleanup is not given a say."""
        base = GitOverCdnBase(make_repo([0]), make_config())

        with pytest.raises(ValueError, match='is not a file of the workspace'):
            base.touch(join_path(run_dir, 'elsewhere', 'latest.json'))

    def test_touch_the_workspace_itself(self, fs, run_dir):
        """The workspace is not a file of the run: it would preserve the whole tree."""
        base = GitOverCdnBase(make_repo([0]), make_config())

        with pytest.raises(ValueError, match='is not a file of the workspace'):
            base.touch(base.workspace)

    def test_touch_a_path_that_leaves_the_workspace(self, fs, run_dir):
        """A path that resolves outside the workspace through '..' is refused."""
        base = GitOverCdnBase(make_repo([0]), make_config())
        path = join_path(join_path(base.workspace, '..'), 'other', 'a.zip')

        with pytest.raises(ValueError, match='is not a file of the workspace'):
            base.touch(path)

    def test_cleanup_keeps_what_the_run_touched(self, fs, run_dir):
        """base.cleanup.run() removes the previous generation and the files nobody declared."""
        base = GitOverCdnBase(make_repo([0]), make_config())
        latest = base.workspace.joinpath('latest.json')
        kept = join_path(base.version_folder('c0'), 'c0.zip')
        stale = join_path(base.version_folder('c9'), 'c0.zip')
        for file in (latest, kept, stale):
            fs.create_file(file, contents=b'x')

        base.touch(latest)
        base.touch(kept)
        with logger.mock_capture_writer() as capture:
            removed = base.cleanup.run()
        assert capture.concat() == f"""\
INFO |   DEL     1/2              c9/c0.zip
INFO |   DEL     2/2              c9  folder
INFO | Cleaned up "{base.workspace.name}": 2 files kept, 2 removed
"""

        assert latest.isfile()
        assert kept.isfile()
        assert not stale.exists()
        assert not base.version_folder('c9').exists()
        # the stale folder and the file in it
        assert removed == 2


class TestWindow:
    """The versions of one run: the latest one and the old sides of its update packs."""

    @pytest.mark.parametrize('count, expected', [
        # MaxCommitCount includes the latest commit itself: 1 means "latest only"
        (1, ['c2']),
        (2, ['c2', 'c1']),
        (3, ['c2', 'c1', 'c0']),
        (0, ['c2', 'c1', 'c0']),
    ])
    def test_max_commit_count_includes_the_latest(self, fs, run_dir, count, expected):
        """The count of the config is the size of the window, the latest is one of it."""
        base = GitOverCdnBase(make_repo([0, 1, 2]), make_config(MaxCommitCount=count))

        assert base.lookback_commit == expected[1:]
        assert base.window == expected
        assert base.window[0] == base.latest_commit

    def test_window_is_the_lookback_of_the_pack_server(self, fs, run_dir):
        """The base hands out the lookback of the pack server unchanged."""
        repo = make_repo([0, 1, 2])
        config = make_config(MaxCommitCount=2)

        base = GitOverCdnBase(repo, config)
        lookback = PackRepoLookback(repo, config).lookback_commit

        assert isinstance(base.lookback, PackRepoLookback)
        assert base.lookback_commit == lookback == ['c1']
        assert base.window == ['c2', 'c1']

    def test_additional_commit_is_in_the_window(self, fs, run_dir):
        """An AdditionalCommit is a version although every restriction leaves it out."""
        base = GitOverCdnBase(
            make_repo([0, 1, 2]),
            make_config(MaxCommitCount=1, AdditionalCommit=['c0']))

        assert base.lookback_commit == ['c0']
        assert base.window == ['c2', 'c0']

    def test_lookback_branch_is_in_the_window(self, fs, run_dir):
        """The head of a lookback branch is an old version, the latest stays the one of Repo.Branch."""
        repo = make_repo([0, 1, 2])
        # dev forked at the first commit and never moved
        repo.register_branch('dev', 'c0')
        base = GitOverCdnBase(repo, make_config(MaxCommitCount=1, LookbackBranch=['dev']))

        assert base.latest_commit == 'c2'
        assert base.lookback_commit == ['c0']
        assert base.window == ['c2', 'c0']

    def test_missing_branch(self, fs, run_dir):
        """A branch the repo does not have names no latest version."""
        base = GitOverCdnBase(make_repo([0], branch='master'), make_config(branch='dev'))

        with pytest.raises(ValueError, match='No such branch "dev"'):
            _ = base.latest_commit


class TestLatestTime:
    """The stable clock of a build: the commit time, never the clock of the machine."""

    def test_the_commit_time_is_in_the_commits_own_timezone(self, fs, run_dir):
        """The wall clock of the commit is what %ci prints, offset included."""
        # 1700000000 is 2023-11-14 22:13:20 UTC, +08:00 is 2023-11-15 06:13:20
        base = GitOverCdnBase(make_repo([1700000000], tz=480), make_config())

        assert base.latest_time == '2023-11-15 06:13:20'

    def test_the_same_commit_answers_the_same_in_another_repo(self, fs, run_dir):
        """The string is a function of the commit object, not of the tree or the machine."""
        first = GitOverCdnBase(make_repo([1700000000], tz=480), make_config())
        second = GitOverCdnBase(make_repo([1700000000], tz=480), make_config())

        assert first.latest_time == second.latest_time == '2023-11-15 06:13:20'

    def test_zip_time(self, fs, run_dir):
        """The date_time of every zip member is the wall clock of the latest commit."""
        base = GitOverCdnBase(make_repo([1700000000], tz=0), make_config())

        assert base.zip_time == (2023, 11, 14, 22, 13, 20)

    def test_zip_time_is_read_once(self, fs, run_dir):
        """The clock of a build is one value: the tuple is cached, not rebuilt per member."""
        base = GitOverCdnBase(make_repo([1700000000], tz=0), make_config())

        assert base.zip_time is base.zip_time

    def test_latest_time_and_zip_time_are_one_clock(self, fs, run_dir):
        """The string of latest.json and the date_time of a member name the same instant."""
        base = GitOverCdnBase(make_repo([1700000000], tz=480), make_config())

        assert base.latest_time == '2023-11-15 06:13:20'
        assert base.zip_time == (2023, 11, 15, 6, 13, 20)

    def test_a_commit_before_1980_is_clamped(self, fs, run_dir):
        """The MS-DOS date of a zip cannot hold a commit before 1980."""
        # one day before the epoch
        base = GitOverCdnBase(make_repo([-86400], tz=0), make_config())

        assert base.latest_time == '1969-12-31 00:00:00'
        assert base.zip_time == (1980, 1, 1, 0, 0, 0)

    def test_latest_is_not_a_commit(self, fs, run_dir):
        """A tree or a blob has no commit time, the build has no clock."""
        repo = MockGitRepo()
        repo.register_file('c0', 'a.txt', b'x')
        repo.register_branch('master', blob_hash(b'x'))
        repo.register_head(blob_hash(b'x'))
        base = GitOverCdnBase(repo, make_config())

        with pytest.raises(ValueError, match='is not a commit'):
            _ = base.latest_time

    def test_latest_commit_is_missing(self, fs, run_dir):
        """A branch that points at an object the clone does not hold has no commit time."""
        repo = MockGitRepo()
        repo.register_branch('master', '0' * 40)
        repo.register_head('0' * 40)
        base = GitOverCdnBase(repo, make_config())

        with pytest.raises(ValueError, match='is not in the repo'):
            _ = base.latest_time


class TestPaths:
    """The tree of a generation, named once."""

    @pytest.fixture
    def base(self, fs, run_dir):
        """A base whose latest is c1 and whose window holds c0 too."""
        return GitOverCdnBase(make_repo([0, 1]), make_config(MaxCommitCount=2))

    def test_version_folder(self, fs, base):
        """A version is a folder named after its commit."""
        assert base.version_folder('c0') == base.workspace.joinpath('c0')

    def test_zip_file(self, fs, base):
        """A zip is named after the old version and lives in the folder of the latest one."""
        assert base.zip_file('c0') == base.workspace.joinpath('c1').joinpath('c0.zip')

    def test_manifest_file(self, fs, base):
        """The manifest names the generation of the workspace, whatever its version."""
        assert base.manifest_file == base.workspace.joinpath('manifest.json')

    def test_info_file(self, fs, base):
        """info.json is a file of the version folder, next to the zips."""
        assert base.info_file('c1') == base.workspace.joinpath('c1').joinpath('info.json')
