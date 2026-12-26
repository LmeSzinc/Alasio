"""
Tests of `RepoLatest`, the info summary and the barrier of a generation.

The step is tested with a mock repo of three commits and the in-memory
filesystem, so the bytes of both files are readable in the assertion. What is
pinned here is the clock (the commit time, never the clock of the machine), the
order (info, then the barrier), the idempotency (a run that changes nothing
writes nothing, so the mtime the remote grace is measured from does not move),
the touch (a file is declared once it is on the disk), and the content of
info.json (the window and the disk, never the state of the run).
"""
import pytest

from alasio.deploy_dev.git_over_cdn import repo_latest as module
from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.repo_latest import LatestInfo, RepoLatest
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'

# committer time of the mock commits, 2020-09-13 12:26:40 UTC
COMMIT_TIME = 1600000000
TIME = '2020-09-13 12:26:40'

# the barrier msgspec writes for the latest commit of the default repo
BARRIER = b'{"commit":"c2","time":"2020-09-13 12:26:40"}'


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


def make_config():
    """
    Build the config of a repo whose window has no restriction.

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE, Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'),
        Lookback=LookbackConfig(MaxCommitCount=0, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
    )


@pytest.fixture
def base(fs, run_dir):
    """
    A base of a three commit mock repo, the newest commit is c2.

    Returns:
        GitOverCdnBase: Workspace, window and the touch record
    """
    return GitOverCdnBase(make_repo(), make_config())


def put_zips(base, sizes=None):
    """
    Put the zip of every old version of the window on the disk.

    Args:
        base (GitOverCdnBase): Base of the repo
        sizes (dict[str, int]): Size of every zip, 10 bytes by default
    """
    sizes = sizes or {}
    for old in base.lookback_commit:
        base.zip_file(old).atomic_write(b'x' * sizes.get(old, 10))


def count_writes(monkeypatch):
    """
    Record every atomic write of the module, and still perform it.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test

    Returns:
        list[tuple]: Arguments of every write
    """
    calls = []
    real = module.atomic_write

    def write(*args, **kwargs):
        calls.append(args)
        real(*args, **kwargs)

    monkeypatch.setattr(module, 'atomic_write', write)
    return calls


def run_latest(out):
    """Run RepoLatest.run() and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        info = out.run()
    if capture.concat():
        assert capture.concat() == f"""\
INFO | Writing latest info: commit={out.info.commit}, "{out.file}"
"""
    else:
        assert capture.concat() == ''
    return info


def write_info(out):
    """Run RepoLatest.write_info() and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        file = out.write_info()
    if capture.concat():
        assert capture.concat() == f"""\
INFO | Writing version info of "{out.base.workspace.name}": {len(out.base.lookback_commit)} update packs, "{file}"
"""
    else:
        assert capture.concat() == ''
    return file


class TestContent:
    def test_the_barrier_names_the_latest_commit(self, base):
        """The content is the commit a client updates to, with the commit time."""
        out = RepoLatest(base)

        assert out.info == LatestInfo(commit='c2', time=TIME)
        assert out.data == BARRIER
        assert not out.file.exists()
        assert base.touched() == set()

    def test_the_content_is_cached(self, base, monkeypatch):
        """Both values are computed once, so the manifest and the write agree."""
        out = RepoLatest(base)
        info = out.info
        data = out.data

        def fail(*args, **kwargs):
            raise AssertionError('the content is computed again')

        monkeypatch.setattr(module, 'LatestInfo', fail)

        assert out.info is info
        assert out.data is data

    def test_the_version_is_the_commit(self, base):
        """The record names the version with the field a client switches at."""
        assert RepoLatest(base).version == 'c2'

    def test_parse_data_reads_a_copy(self, base):
        """A copy of the barrier is read into the values it carries."""
        assert RepoLatest.parse_data(BARRIER) == LatestInfo(commit='c2', time=TIME)

    def test_barrier_matches_compares_values(self, base):
        """A copy is compared by its values, not by its bytes."""
        out = RepoLatest(base)

        assert out.barrier_matches(BARRIER)
        # another formatting of the same values is the same barrier
        assert out.barrier_matches(b'{\n  "commit": "c2",\n  "time": "2020-09-13 12:26:40"\n}')
        # another version or another time is not
        assert not out.barrier_matches(b'{"commit":"c1","time":"2020-09-13 12:26:40"}')
        assert not out.barrier_matches(b'{"commit":"c2","time":"2020-09-13 12:26:30"}')
        # a file that cannot be read as a barrier is not this one
        assert not out.barrier_matches(b'not json')

    def test_the_bytes_are_the_value_of_the_struct(self, base):
        """data is the encoding of info, and nothing else."""
        out = RepoLatest(base)

        assert out.data == b'{"commit":"c2","time":"2020-09-13 12:26:40"}'


class TestRun:
    def test_run_writes_the_barrier(self, base):
        """The bytes read by the manifest are the bytes of latest.json."""
        out = RepoLatest(base)

        info = run_latest(out)

        assert info == LatestInfo(commit='c2', time=TIME)
        assert out.file.atomic_read_bytes() == out.data

    def test_run_touches_the_barrier(self, base):
        """A written barrier is a file of the generation."""
        out = RepoLatest(base)

        run_latest(out)

        assert base.touched() == {'latest.json'}

    def test_the_second_run_does_not_rewrite(self, base, monkeypatch):
        """A no-change run keeps the mtime the remote grace is measured from."""
        out = RepoLatest(base)
        run_latest(out)
        stat = out.file.stat()
        calls = count_writes(monkeypatch)

        run_latest(out)

        assert calls == []
        assert out.file.stat().st_mtime == stat.st_mtime

    def test_the_second_run_still_touches(self, base):
        """A barrier that was already current is a file of this run too."""
        run_latest(RepoLatest(base))
        # the next run starts with an empty record, and the barrier is there
        second = GitOverCdnBase(base.repo, base.config)
        again = RepoLatest(second)

        run_latest(again)

        assert again.info.commit == 'c2'
        assert second.touched() == {'latest.json'}

    def test_a_failed_write_is_not_touched(self, base, monkeypatch):
        """The touch declares a file that is on the disk, and a failed write leaves none."""
        out = RepoLatest(base)

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(module, 'atomic_write', fail)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(OSError, match='disk full'):
                out.run()
        assert capture.concat() == f"""\
INFO | Writing latest info: commit={out.info.commit}, "{out.file}"
"""
        assert base.touched() == set()
        assert not out.file.exists()

    def test_a_file_of_another_commit_is_replaced(self, base):
        """The barrier of an older version is not this generation's barrier."""
        base.workspace.joinpath('latest.json').atomic_write(
            b'{"commit":"c0","time":"2020-09-13 12:26:20"}')
        out = RepoLatest(base)

        run_latest(out)

        assert out.file.atomic_read_bytes() == BARRIER

    def test_a_broken_file_is_replaced(self, base):
        """A file that is not a barrier is replaced, not trusted."""
        base.workspace.joinpath('latest.json').atomic_write(b'not json')
        out = RepoLatest(base)

        run_latest(out)

        assert out.file.atomic_read_bytes() == BARRIER

    def test_a_file_of_the_same_commit_is_rewritten_to_these_bytes(self, base):
        """The file must hold the bytes the manifest names, formatting included."""
        other = b'{\n  "commit": "c2",\n  "time": "2020-09-13 12:26:40"\n}'
        base.workspace.joinpath('latest.json').atomic_write(other)
        out = RepoLatest(base)

        run_latest(out)

        assert out.file.atomic_read_bytes() == out.data == BARRIER

    def test_a_new_commit_replaces_the_barrier(self, base):
        """The barrier names the latest commit of the run."""
        run_latest(RepoLatest(base))
        # the next generation of the same workspace, one commit further
        next_base = GitOverCdnBase(
            make_repo(times=(COMMIT_TIME - 20, COMMIT_TIME - 10, COMMIT_TIME, COMMIT_TIME + 10)),
            make_config())
        out = RepoLatest(next_base)

        run_latest(out)

        assert out.info.commit == 'c3'
        assert out.file.atomic_read_bytes() == b'{"commit":"c3","time":"2020-09-13 12:26:50"}'


class TestWriteInfo:
    def test_info_lists_every_old_version(self, base):
        """info.json holds one entry per old version, newest first, with the disk size."""
        put_zips(base, {'c1': 10, 'c0': 21})
        out = RepoLatest(base)

        file = write_info(out)

        assert file == base.info_file('c2')
        assert file.atomic_read_bytes() == b"""\
{
  "latest": "c2",
  "packs": [
    {
      "old": "c1",
      "file": "c2/c1.zip",
      "size": 10
    },
    {
      "old": "c0",
      "file": "c2/c0.zip",
      "size": 21
    }
  ]
}"""

    def test_info_of_a_window_without_an_old_version(self, fs, run_dir):
        """A repo of one commit has no packs, and still gets its info."""
        base = GitOverCdnBase(make_repo(times=[COMMIT_TIME]), make_config())
        out = RepoLatest(base)

        file = write_info(out)

        assert file == base.info_file('c0')
        assert file.atomic_read_bytes() == b"""\
{
  "latest": "c0",
  "packs": []
}"""

    def test_info_of_a_missing_zip(self, base):
        """The info of a window whose zips are not on the disk is not written."""
        out = RepoLatest(base)

        with pytest.raises(FileNotFoundError, match='not on the disk'):
            out.write_info()

        assert not out.base.info_file('c2').exists()

    def test_info_is_touched(self, base):
        """The info of the generation survives the cleanup of the run."""
        put_zips(base)
        out = RepoLatest(base)

        write_info(out)

        assert base.touched() == {'c2/info.json'}

    def test_a_failed_write_is_not_touched(self, base, monkeypatch):
        """An info that never reached the disk is not a file of the generation."""
        put_zips(base)
        out = RepoLatest(base)

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(module, 'atomic_write', fail)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(OSError, match='disk full'):
                out.write_info()
        assert capture.concat() == f"""\
INFO | Writing version info of "{out.base.workspace.name}": {len(out.base.lookback_commit)} update packs, "{out.base.info_file('c2')}"
"""
        assert base.touched() == set()
        assert not base.info_file('c2').exists()

    def test_info_is_not_rewritten(self, base, monkeypatch):
        """A warm run writes the same bytes, and does not write them again."""
        put_zips(base)
        out = RepoLatest(base)
        file = write_info(out)
        stat = file.stat()
        calls = count_writes(monkeypatch)

        again = write_info(out)

        assert again == file
        assert calls == []
        assert file.stat().st_mtime == stat.st_mtime

    def test_info_does_not_carry_the_state_of_the_run(self, base):
        """The bytes do not depend on whether a zip was kept or built."""
        put_zips(base)
        out = RepoLatest(base)
        write_info(out)
        first = base.info_file('c2').atomic_read_bytes()

        write_info(RepoLatest(base))

        assert base.info_file('c2').atomic_read_bytes() == first


class TestOrder:
    def test_info_then_barrier(self, base, monkeypatch):
        """info.json is written before the barrier, and the barrier last."""
        put_zips(base)
        calls = count_writes(monkeypatch)
        out = RepoLatest(base)

        write_info(out)
        run_latest(out)

        assert [args[0] for args in calls] == [
            base.info_file('c2'),
            out.file,
        ]

    def test_reads_alone_write_nothing(self, base):
        """The content of the barrier is a value: reading it writes no file."""
        out = RepoLatest(base)

        _ = out.info
        _ = out.data

        assert not out.file.exists()
        assert base.touched() == set()

    def test_write_info_alone_keeps_the_old_barrier(self, base):
        """A run that stops after info.json still serves the previous version."""
        old = b'{"commit":"c0","time":"2020-09-13 12:26:20"}'
        base.workspace.joinpath('latest.json').atomic_write(old)
        put_zips(base)
        out = RepoLatest(base)

        write_info(out)

        assert out.file.atomic_read_bytes() == old
        assert base.touched() == {'c2/info.json'}

    def test_no_cleanup_of_its_own(self, base):
        """The removal of the workspace has one entry, base.cleanup.run()."""
        out = RepoLatest(base)

        assert not hasattr(out, 'cleanup')

    def test_the_public_interface(self, base):
        """Two steps, the bytes of the info, and the record interface both servers share."""
        steps = {
            name for name in dir(RepoLatest)
            if not name.startswith('_') and callable(getattr(RepoLatest, name))
        }

        assert steps == {'run', 'write_info', 'info_data', 'parse_data', 'barrier_matches'}
