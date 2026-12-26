"""
Tests of `RepoPack`, the update pack of one version pair.

Two kinds of input are used on purpose. The artifact shape, the clock and the
bookkeeping are tested with a tool that answers fixed bytes and a repo of the
in-memory filesystem, so the assertion sees exactly what the step writes. The
real history is used once: a repository built by git, packed by git, then read
back and compared with the range git says the pack must hold.
"""
import hashlib
import os
import secrets
import struct
import zipfile

import pytest

from alasio.base.pretty import pretty_size
from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.pack_git import GitPackError, GitPackTool
from alasio.deploy_dev.git_over_cdn.repo_pack import RepoPack
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.deploy_dev.pack_server.progress import SIZE_COLUMN
from alasio.ext import env
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd
from alasio.ext.path import PathStr
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.git.repo import GitRepo
from alasio.git.stage.genidx import GenIdx
from alasio.logger import logger
from alasio.testing import git_server
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'

# committer time of the mock commits, 2020-09-13 12:26:40 UTC. A time with a
# date of its own makes the DOS fields of the zip readable in a failure
COMMIT_TIME = 1600000000
ZIP_TIME = (2020, 9, 13, 12, 26, 40)

# seconds a read-only query of a test repository may run
GIT_TIMEOUT = 120


def make_repo(times=(COMMIT_TIME - 20, COMMIT_TIME - 10, COMMIT_TIME)):
    """
    Build a mock repo of a linear commit chain on master.

    The commits are named 'c0', 'c1', ...; 'c{index}' is the parent of the
    next one, the branch and the head are the newest commit.

    Args:
        times (list[int]): Committer time of each commit, oldest first.
            Defaults to three commits, the newest at COMMIT_TIME

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    parent = None
    for index, moment in enumerate(times):
        sha1 = f'c{index}'
        repo.register_commit(
            sha1, parents=[parent] if parent is not None else None,
            author_time=moment, author_tz=0)
        parent = sha1
    repo.register_branch('master', parent)
    repo.register_head(parent)
    return repo


def make_config(branch='master'):
    """
    Build the config of a repo whose window has no restriction.

    Args:
        branch (str): RepoConfig.Branch. Defaults to 'master'

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE, Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch=branch),
        Lookback=LookbackConfig(MaxCommitCount=0, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
    )


def make_pair(payload=b'objects of the range\n'):
    """
    A pack and its idx, with the trailers the check compares.

    Args:
        payload (bytes): Content between the header and the trailer

    Returns:
        tuple[bytes, bytes]: The pack and its idx
    """
    pack = b'PACK' + struct.pack('>II', 2, 0) + payload
    pack += hashlib.sha1(pack).digest()
    idx = b'\xfftOc\x00\x00\x00\x02' + b'\x00' * 20 + pack[-20:]
    idx += hashlib.sha1(idx).digest()
    return pack, idx


class FixedTool:
    """
    A GitPackTool that answers the same pair for every version pair.

    It records the calls, so a test can assert which versions a run packed and
    in what order it packed them.
    """

    def __init__(self, pack, idx):
        """
        Args:
            pack (bytes): Pack to answer
            idx (bytes): Idx to answer
        """
        self.pack_data = pack
        self.idx_data = idx
        self.calls = []

    def pack(self, want, have, thin=False):
        """
        Args:
            want (str): Commit the client updates to
            have (str): Commit the client already has
            thin (bool): Accepted and ignored, the fixed pair is self-contained

        Returns:
            bytes: The fixed pack
        """
        self.calls.append((want, have))
        return self.pack_data

    def idx(self, pack_data):
        """
        Args:
            pack_data (bytes): The pack to index, must be the fixed one

        Returns:
            bytes: The fixed idx
        """
        assert pack_data is self.pack_data
        return self.idx_data


@pytest.fixture
def base(fs, run_dir):
    """
    A base of a three commit mock repo, the newest commit is c2.

    Returns:
        GitOverCdnBase: Workspace, window and the touch record
    """
    return GitOverCdnBase(make_repo(), make_config())


@pytest.fixture
def tool():
    """
    Returns:
        FixedTool: A tool that answers one valid pair
    """
    return FixedTool(*make_pair())


def build_pack(out, old):
    """Run RepoPack.build() and assert the complete log of the build."""
    file = out.base.zip_file(old)
    expected = f"""\
INFO | Writing update pack: {old} -> {out.base.latest_commit}, "{file}"
"""
    with logger.mock_capture_writer() as capture:
        try:
            out.build(old)
        except Exception:
            if capture.concat():
                assert capture.concat() == expected
            raise
    assert capture.concat() == expected


def run_cold_pack(out):
    """Run RepoPack.run() on an empty workspace and assert the complete log."""
    base = out.base
    latest = base.latest_commit
    lookback = list(base.lookback_commit)
    total = len(lookback)
    expected = f"""\
INFO | Generating update packs of "{base.workspace.name}": {total} versions, latest={latest}
"""
    for index, old in enumerate(lookback, 1):
        expected += f"""\
INFO |   BUILD    {index}/{total}              {latest}/{old}.zip
INFO | Writing update pack: {old} -> {latest}, "{base.zip_file(old)}"
"""
    expected += f"""\
INFO | Update packs of "{base.workspace.name}" generated: {total} versions, 0 kept, {total} built, latest={latest}
"""
    with logger.mock_capture_writer() as capture:
        result = out.run()
    assert capture.concat() == expected
    return result


def run_warm_pack(out):
    """Run RepoPack.run() on a built workspace and assert the complete log."""
    base = out.base
    latest = base.latest_commit
    lookback = list(base.lookback_commit)
    total = len(lookback)
    expected = f"""\
INFO | Generating update packs of "{base.workspace.name}": {total} versions, latest={latest}
"""
    for index, old in enumerate(lookback, 1):
        size = pretty_size(os.stat(base.zip_file(old)).st_size).rjust(SIZE_COLUMN)
        expected += f"""\
INFO |   SAME    {index}/{total}    {size} {latest}/{old}.zip
"""
    expected += f"""\
INFO | Update packs of "{base.workspace.name}" generated: {total} versions, {total} kept, 0 built, latest={latest}
"""
    with logger.mock_capture_writer() as capture:
        result = out.run()
    assert capture.concat() == expected
    return result


def kept_pack(out, old, expected):
    """Run RepoPack.kept() and assert the complete log of the proof."""
    with logger.mock_capture_writer() as capture:
        result = out.kept(old)
    assert capture.concat() == expected
    return result


class TestBuild:
    def test_the_zip_holds_the_pack_and_its_idx(self, base, tool):
        """The two members a client looks up by the latest version are there, and whole."""
        build_pack(RepoPack(base, tool), 'c1')

        file = base.zip_file('c1')
        with zipfile.ZipFile(file) as archive:
            assert archive.namelist() == [f'pack-{base.latest_commit}.pack',
                                          f'pack-{base.latest_commit}.idx']
            assert archive.read(f'pack-{base.latest_commit}.pack') == tool.pack_data
            assert archive.read(f'pack-{base.latest_commit}.idx') == tool.idx_data

    def test_the_members_carry_the_commit_time(self, base, tool):
        """The zip is dated by the latest commit, never by the machine that builds it."""
        build_pack(RepoPack(base, tool), 'c1')

        with zipfile.ZipFile(base.zip_file('c1')) as archive:
            assert base.zip_time == ZIP_TIME
            for info in archive.infolist():
                assert info.date_time == ZIP_TIME

    def test_the_build_asks_git_for_the_pair(self, base, tool):
        """The pack is the range from the old version to the latest one."""
        build_pack(RepoPack(base, tool), 'c1')

        assert tool.calls == [('c2', 'c1')]

    def test_the_zip_is_touched(self, base, tool):
        """A built zip is part of the run, the cleanup of the base keeps it."""
        build_pack(RepoPack(base, tool), 'c1')

        assert base.touched() == {'c2/c1.zip'}

    def test_the_same_pair_writes_the_same_bytes(self, base, tool):
        """Fixed pack, idx and metadata produce one archive, however often it is built."""
        out = RepoPack(base, tool)
        build_pack(out, 'c1')
        first = base.zip_file('c1').atomic_read_bytes()

        build_pack(out, 'c1')

        assert base.zip_file('c1').atomic_read_bytes() == first

    def test_a_failed_build_does_not_touch_the_zip(self, base, tool, monkeypatch):
        """A zip that never reached the disk is not a file of the generation."""
        def fail(*args, **kwargs):
            raise GitPackError('git failed', cmd=['git', 'pack-objects'])

        monkeypatch.setattr(tool, 'pack', fail)

        with pytest.raises(GitPackError):
            build_pack(RepoPack(base, tool), 'c1')

        assert base.touched() == set()
        assert not base.zip_file('c1').exists()

    def test_a_failed_write_does_not_touch_the_zip(self, base, tool, monkeypatch):
        """The touch record declares a file after it is written, never before."""
        from alasio.deploy_dev.git_over_cdn import pack_zip as module

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(module, 'atomic_write_stream', fail)

        with pytest.raises(OSError, match='disk full'):
            build_pack(RepoPack(base, tool), 'c1')

        assert base.touched() == set()
        assert not base.zip_file('c1').exists()

    def test_no_record_of_the_artifacts_is_kept(self, base, tool):
        """The zips on the disk are the artifacts, the step holds no second list."""
        out = RepoPack(base, tool)

        assert not hasattr(out, 'packs')
        assert not hasattr(out, 'results')


class TestRun:
    def test_every_old_version_of_the_window_is_built(self, base, tool):
        """The window is every lookback commit, newest first, the latest is not in it."""
        out = RepoPack(base, tool)

        result = run_cold_pack(out)

        assert result is None
        assert tool.calls == [('c2', 'c1'), ('c2', 'c0')]
        assert base.zip_file('c1').exists()
        assert base.zip_file('c0').exists()
        assert base.touched() == {'c2/c1.zip', 'c2/c0.zip'}

    def test_a_window_of_the_latest_commit_only(self, fs, run_dir, tool):
        """A repo of one commit has no old version, and a run of no pair writes nothing."""
        base = GitOverCdnBase(make_repo(times=[COMMIT_TIME]), make_config())

        result = run_cold_pack(RepoPack(base, tool))

        assert result is None
        assert tool.calls == []
        assert base.touched() == set()


class TestPlan:
    def test_a_cold_workspace(self, repository):
        """Every pair of the window is one BUILD line, numbered against the window."""
        base, repo, (first, second, third) = repository

        with logger.mock_capture_writer() as capture:
            kept, missing = RepoPack(base, GitPackTool(repo.path)).plan()

        assert (kept, missing) == ([], [second, first])
        assert capture.concat() == f"""\
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 2 versions, latest={third}
INFO |   BUILD    1/2              {third}/{second}.zip
INFO |   BUILD    2/2              {third}/{first}.zip
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 0 kept, 2 to build
"""
        assert base.touched() == set()

    def test_a_warm_workspace(self, repository):
        """A zip the run would keep is one SAME line, with the size a client downloads."""
        base, repo, (first, second, third) = repository
        tool = GitPackTool(repo.path)
        run_cold_pack(RepoPack(base, tool))
        sizes = [pretty_size(os.stat(base.zip_file(old)).st_size).rjust(SIZE_COLUMN)
                 for old in (second, first)]

        with logger.mock_capture_writer() as capture:
            kept, missing = RepoPack(base, tool).plan()

        assert (kept, missing) == ([second, first], [])
        assert capture.concat() == f"""\
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 2 versions, latest={third}
INFO |   SAME    1/2    {sizes[0]} {third}/{second}.zip
INFO |   SAME    2/2    {sizes[1]} {third}/{first}.zip
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 2 kept, 0 to build
"""
        # a zip the plan keeps is a file of the generation the run would leave
        assert base.touched() == {f'{third}/{second}.zip', f'{third}/{first}.zip'}

    def test_one_zip_of_the_window_missing(self, repository):
        """The pairs are decided one by one, a kept one does not hide a missing one."""
        base, repo, (first, second, third) = repository
        tool = GitPackTool(repo.path)
        build_pack(RepoPack(base, tool), second)
        size = pretty_size(os.stat(base.zip_file(second)).st_size).rjust(SIZE_COLUMN)

        with logger.mock_capture_writer() as capture:
            kept, missing = RepoPack(base, tool).plan()

        assert (kept, missing) == ([second], [first])
        assert capture.concat() == f"""\
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 2 versions, latest={third}
INFO |   SAME    1/2    {size} {third}/{second}.zip
INFO |   BUILD    2/2              {third}/{first}.zip
INFO | Plan of update packs for "LmeSzinc_AzurLaneAutoScript_master": 1 kept, 1 to build
"""

    def test_a_run_reports_the_same_decision(self, repository):
        """run() and plan() log the same line for the same pair, the format is one."""
        base, repo, (first, second, third) = repository
        tool = GitPackTool(repo.path)
        build_pack(RepoPack(base, tool), second)
        size = pretty_size(os.stat(base.zip_file(second)).st_size).rjust(SIZE_COLUMN)

        with logger.mock_capture_writer() as capture:
            RepoPack(base, tool).run()

        assert capture.concat() == f"""\
INFO | Generating update packs of "LmeSzinc_AzurLaneAutoScript_master": 2 versions, latest={third}
INFO |   SAME    1/2    {size} {third}/{second}.zip
INFO |   BUILD    2/2              {third}/{first}.zip
INFO | Writing update pack: {first} -> {third}, "{base.zip_file(first)}"
INFO | Update packs of "LmeSzinc_AzurLaneAutoScript_master" generated: 2 versions, 1 kept, 1 built, latest={third}
"""


def require_git():
    """
    Skip a test that needs the git executable, but never on CI.

    Raises:
        pytest.fail: On CI, when git does not answer
        pytest.skip: Locally, when git does not answer
    """
    try:
        run_cmd(['git', '--version'], timeout=GIT_TIMEOUT)
    except CmdlineError:
        if env.CI:
            pytest.fail('this test needs the git executable, and CI must run it')
        pytest.skip('git is not installed')


@pytest.fixture
def repository(monkeypatch):
    """
    A repository of three commits on master, and a base of it.

    The repository is not bare: the refs of a bare repository are read from the
    folder itself, and the reader of the project looks for them below `.git`.
    The run directory is a real folder next to the clone and not the in-memory
    filesystem: the clone is on the disk, and the fake filesystem would hide it
    from the reader of the refs.

    Yields:
        tuple[GitOverCdnBase, GitRepository, list[str]]: The base of the repo,
            the repository, and its commits, oldest first
    """
    require_git()
    folder = PathStr.new(env.ALASIO_TEMP).joinpath(f'git_over_cdn_pack_{secrets.token_hex(8)}')
    folder.makedirs(exist_ok=True)
    try:
        path = folder.joinpath('server')
        git_server.git('init', '--quiet', path)
        # the machine of a developer or of a runner may have no identity
        # configured, and a commit cannot be written without one
        git_server.git('-C', path, 'config', 'user.name', 'alasio')
        git_server.git('-C', path, 'config', 'user.email', 'alasio@example.com')
        repo = git_server.GitRepository(path)
        first = repo.commit({'a.txt': b'first\n'})
        second = repo.commit({'a.txt': b'second\n'}, parent=first)
        third = repo.commit({'a.txt': b'third\n', 'b.txt': b'new\n'}, parent=second)
        repo.update_ref('refs/heads/master', third)
        monkeypatch.setattr(env, 'PROJECT_ROOT', folder.joinpath('run'))
        base = GitOverCdnBase(GitRepo(repo.path).read_lazy(), make_config())
        yield base, repo, [first, second, third]
    finally:
        git_server.remove_folder(folder)


class TestBuildWithGit:
    def test_the_pack_holds_the_range_of_the_pair(self, repository):
        """
        The artifact is the pack of `latest ^ old`, as git lists that range.

        The comparison is the object set, never the bytes: pack-objects orders
        and deltas entries its own way, and the set is the part that is stable.
        """
        base, repo, (first, second, third) = repository
        out = RepoPack(base, GitPackTool(repo.path))

        build_pack(out, second)

        assert base.latest_commit == third
        with zipfile.ZipFile(base.zip_file(second)) as archive:
            pack = archive.read(f'pack-{third}.pack')
        packed = {info.sha for info in GenIdx('')._parse_pack_info(pack)}
        expected = {
            bytes.fromhex(line.partition(b' ')[0].decode())
            for line in git_server.git(
                '-C', repo.path, 'rev-list', '--objects', third, f'^{second}').splitlines()
        }
        assert expected
        assert packed == expected

    def test_a_failing_git_leaves_no_zip(self, repository):
        """A pair git cannot pack writes nothing at all, not an empty artifact."""
        base, repo, (first, second, third) = repository
        out = RepoPack(base, GitPackTool(repo.path))
        missing = '0' * 40

        with pytest.raises(GitPackError):
            build_pack(out, missing)

        assert not base.zip_file(missing).exists()


class TestKept:
    def test_a_zip_that_is_not_there(self, repository):
        """A pair that was never built is a pair to build."""
        base, repo, (first, second, third) = repository

        assert not RepoPack(base, GitPackTool(repo.path)).kept(second)
        assert base.touched() == set()

    def test_the_zip_of_the_run_is_kept(self, repository):
        """The artifact a run just built passes its own check, and is touched."""
        base, repo, (first, second, third) = repository
        out = RepoPack(base, GitPackTool(repo.path))
        build_pack(out, second)

        assert out.kept(second)
        assert base.touched() == {f'{third}/{second}.zip'}

    def test_a_zip_of_another_pair(self, repository):
        """
        A zip of the right history but the wrong boundary is not kept.

        The zip of `c3 ^ c1` holds c2, so at the name of `c3 ^ c2` the commit
        graph is the one of a superset, and the artifact is rebuilt.
        """
        base, repo, (first, second, third) = repository
        out = RepoPack(base, GitPackTool(repo.path))
        build_pack(out, first)
        base.zip_file(second).atomic_write(base.zip_file(first).atomic_read_bytes())

        expected = f"""\
INFO | Update pack to rebuild: "{base.zip_file(second)}": the objects are not the range {third} ^{second}
"""
        assert not kept_pack(out, second, expected)

    def test_a_damaged_zip(self, repository):
        """A zip whose member no longer matches its own checksum is rebuilt."""
        base, repo, (first, second, third) = repository
        out = RepoPack(base, GitPackTool(repo.path))
        build_pack(out, second)
        touched = base.touched()
        data = bytearray(base.zip_file(second).atomic_read_bytes())
        data[len(data) // 2] ^= 0xFF
        base.zip_file(second).atomic_write(bytes(data))

        expected = f"""\
INFO | Update pack to rebuild: "{base.zip_file(second)}": Not a readable zip: "{base.zip_file(second)}": Bad CRC-32 for file 'pack-{third}.idx'
"""
        assert not kept_pack(out, second, expected)
        # the build touched the zip, the failed check does not touch it again
        assert base.touched() == touched

    def test_a_second_run_builds_nothing(self, repository, monkeypatch):
        """The run after a successful one keeps every zip and calls no git."""
        base, repo, (first, second, third) = repository
        tool = GitPackTool(repo.path)
        run_cold_pack(RepoPack(base, tool))
        calls = []
        monkeypatch.setattr(tool, 'pack', lambda *args, **kwargs: calls.append(args))

        run_warm_pack(RepoPack(base, tool))

        assert calls == []
        assert base.touched() == {f'{third}/{first}.zip', f'{third}/{second}.zip'}
