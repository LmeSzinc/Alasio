"""
Tests of the manifest step of this server, the contract of a generation.

The mechanism is `ManifestWriter`, shared with the pack server and tested there
for what it owns: the published set of the touch record, the local record, the
write order and the touch. What is pinned here is the wiring of this server: the
contract lives in the folder of the version, it attests the bytes of
latest.json, and it names the barrier before the barrier is written.

The proof that the output matches its contract is a test and not a step of the
run: verify_generation() reads every file and hashes the barrier, and both are
paid once here instead of on every run of the server.
"""
import hashlib

import pytest

from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE, RepoLatest
from alasio.deploy_dev.pack_server import manifest as manifest_module
from alasio.deploy_dev.pack_server.manifest import LOCAL_MANIFEST_FILE, LocalManifest, Manifest, ManifestWriter
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.ext.path.atomic import file_remove
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.git_over_cdn.conftest import verify_generation

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'

# committer time of the mock commits, 2020-09-13 12:26:40 UTC
COMMIT_TIME = 1600000000

CHANNEL = 'LmeSzinc_AzurLaneAutoScript_master'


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
    Put the zip of every old version of the window on the disk and touch it.

    The touch is what RepoPack does after it writes or keeps a zip, so the
    manifest step sees the set a real run declares.

    Args:
        base (GitOverCdnBase): Base of the repo
        sizes (dict[str, int]): Size of every zip, 10 bytes by default
    """
    sizes = sizes or {}
    for old in base.lookback_commit:
        file = base.zip_file(old)
        file.atomic_write(b'x' * sizes.get(old, 10))
        base.touch(file)


def make_latest(base):
    """
    Build the barrier step of the base and write its info.json.

    Args:
        base (GitOverCdnBase): Base of the repo

    Returns:
        RepoLatest: The barrier of the generation, its data is the bytes the
            manifest attests
    """
    latest = RepoLatest(base)
    with logger.mock_capture_writer() as capture:
        latest.write_info()
    assert capture.concat() == f"""\
INFO | Writing version info of "{latest.base.workspace.name}": {len(latest.base.lookback_commit)} update packs, "{latest.base.info_file(latest.base.latest_commit)}"
"""
    return latest


def contract_file(base):
    """
    The contract of the generation of the base.

    Args:
        base (GitOverCdnBase): Base of the repo

    Returns:
        PathStr: {workspace}/manifest.json
    """
    return base.manifest_file


def write_manifest(base, latest):
    """
    Write the contract of the generation, wired the way Repo.commit() wires it.

    Args:
        base (GitOverCdnBase): Base of the repo
        latest (RepoLatest): The barrier of the generation

    Returns:
        Manifest: The contract written
    """
    local_existed = base.workspace.joinpath(LOCAL_MANIFEST_FILE).exists()
    manifest_existed = base.manifest_file.exists()
    with logger.mock_capture_writer() as capture:
        manifest = ManifestWriter(
            base,
            latest=latest,
        ).run()
    if local_existed and manifest_existed:
        assert capture.concat() == f"""\
INFO | Manifest of "{base.workspace.name}": version={manifest.version}, {len(manifest.files)} files, 0 private
INFO | Local manifest exists, skipped: "{base.workspace.joinpath(LOCAL_MANIFEST_FILE)}"
INFO | Manifest exists, skipped: "{base.manifest_file}"
"""
    else:
        assert capture.concat() == f"""\
INFO | Manifest of "{base.workspace.name}": version={manifest.version}, {len(manifest.files)} files, 0 private
INFO | Write local manifest: "{base.workspace.joinpath(LOCAL_MANIFEST_FILE)}"
INFO | Write manifest: "{base.manifest_file}"
"""
    return manifest


def run_latest(out):
    """Run a RepoLatest and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        info = out.run()
    assert capture.concat() == f"""\
INFO | Writing latest info: commit={out.info.commit}, "{out.file}"
"""
    return info


class TestRun:
    def test_the_files_of_the_generation(self, base):
        """The contract names the barrier, the info and every zip, and never itself."""
        put_zips(base)
        latest = make_latest(base)

        manifest = write_manifest(base, latest)

        assert manifest.files == [
            'c2/c0.zip',
            'c2/c1.zip',
            'c2/info.json',
            LATEST_FILE,
        ]
        assert 'manifest.json' not in manifest.files

    def test_the_local_record_of_the_generation(self, base):
        """Both servers write both files of the record: here the private half is empty."""
        put_zips(base)
        latest = make_latest(base)

        manifest = write_manifest(base, latest)

        local = LocalManifest.from_file(base.workspace.joinpath(LOCAL_MANIFEST_FILE))
        assert local.private == []
        assert (local.channel, local.version, local.checksum) == (
            manifest.channel, manifest.version, manifest.checksum)
        # the published contract carries the published half only, so a mirror
        # that serves the file as it is never sees the local record
        assert b'"private"' not in base.workspace.joinpath('manifest.json').atomic_read_bytes()

    def test_the_identity_of_the_generation(self, base):
        """The contract names the channel, the version and the barrier checksum."""
        put_zips(base)
        latest = make_latest(base)

        manifest = write_manifest(base, latest)

        assert manifest.channel == CHANNEL
        assert manifest.version == 'c2'
        assert manifest.checksum == hashlib.sha1(latest.data).hexdigest()

    def test_the_checksum_names_the_written_barrier(self, base):
        """The bytes attested are the bytes latest.json ends up holding."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)

        run_latest(latest)

        assert hashlib.sha1(latest.file.atomic_read_bytes()).hexdigest() == manifest.checksum

    def test_the_generation_matches_its_contract(self, base):
        """Every file named is on the disk, and the barrier is the one attested."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)
        # before the barrier is written, the contract is checked against the
        # bytes the barrier step holds
        assert verify_generation(manifest, base.workspace, barrier_data=latest.data) == 4
        run_latest(latest)

        assert verify_generation(manifest, base.workspace) == 4

    def test_the_barrier_is_named_before_it_is_written(self, base):
        """The contract is written before the barrier, against the bytes it holds."""
        put_zips(base)
        latest = make_latest(base)

        write_manifest(base, latest)

        assert contract_file(base).exists()
        assert not latest.file.exists()

    def test_the_manifest_is_touched(self, base):
        """The contract of the generation survives the cleanup of the run."""
        put_zips(base)
        latest = make_latest(base)

        write_manifest(base, latest)

        assert base.touched() == {
            'c2/c0.zip', 'c2/c1.zip', 'c2/info.json', 'manifest.json', '.manifest.json'}

    def test_the_same_generation_writes_the_same_bytes(self, base):
        """A warm run keeps the file, and generated_at with it."""
        put_zips(base)
        latest = make_latest(base)
        first = write_manifest(base, latest)
        file = contract_file(base)
        data = file.atomic_read_bytes()

        second = write_manifest(base, latest)

        assert file.atomic_read_bytes() == data
        assert second.generated_at == first.generated_at
        assert second.files == first.files

    def test_a_failed_write_is_not_touched(self, base, monkeypatch):
        """A contract that never reached the disk is not a file of the generation."""
        put_zips(base)
        latest = make_latest(base)
        before = base.touched()

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(manifest_module, 'atomic_write', fail)

        with pytest.raises(OSError, match='disk full'):
            write_manifest(base, latest)

        assert base.touched() == before
        assert not contract_file(base).exists()

    def test_the_contract_is_read_by_the_pack_server_reader(self, base):
        """The file is a Manifest of the shared schema, not a copy of it."""
        put_zips(base)
        latest = make_latest(base)
        written = write_manifest(base, latest)

        manifest = Manifest.from_file(contract_file(base))

        assert manifest == written


class TestVerifyGeneration:
    def test_a_generation_that_lost_a_file(self, base):
        """A contract that names a file the disk does not hold is caught."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)
        run_latest(latest)
        file_remove(base.info_file('c2'))

        with pytest.raises(AssertionError, match='c2/info.json'):
            verify_generation(manifest, base.workspace)

    def test_a_barrier_of_another_generation(self, base):
        """The bytes of latest.json must be the ones the checksum names."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)
        latest.file.atomic_write(b'{"commit":"c0","time":"2020-09-13 12:26:20"}')

        with pytest.raises(AssertionError, match=LATEST_FILE):
            verify_generation(manifest, base.workspace)

    def test_the_barrier_bytes_of_the_writer(self, base):
        """The bytes about to be written must hash to the checksum of the contract."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)

        with pytest.raises(AssertionError, match=LATEST_FILE):
            verify_generation(manifest, base.workspace, barrier_data=b'other bytes')

    def test_a_missing_barrier(self, base):
        """A barrier the contract names but the disk does not hold is caught."""
        put_zips(base)
        latest = make_latest(base)
        manifest = write_manifest(base, latest)

        with pytest.raises(FileNotFoundError):
            verify_generation(manifest, base.workspace)
