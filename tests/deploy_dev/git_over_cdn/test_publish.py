"""
The publication of a git-over-cdn generation, over the shared upload flow.

The generation is built on the in-memory filesystem with the record of the git
server (see git_over_cdn/repo_latest), and the flow runs against the in-process
COS service of the pack server's publish tests: the record and the workspace are
the only git-specific inputs, so what this module pins is that they are enough.
The steps of the flow itself are tested with the pack record in
pack_server/publish; here the git barrier key, the version folder and the
contract travel through the same code.
"""

import pytest

from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE, RepoLatest
from alasio.deploy_dev.pack_server.manifest import Manifest, ManifestWriter
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.deploy_dev.pack_server.publish.channel import STATUS_OK
from alasio.deploy_dev.pack_server.publish.upload import GenerationRun
from alasio.ext.path.atomic import file_remove
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from tests.deploy_dev.pack_server.publish import conftest as publish_fixtures
from tests.deploy_dev.pack_server.publish.conftest import REMOTE, REMOTE_PREFIX, make_remote

# the fixtures of the fake service belong to the publish package of the pack
# server: the store is layout-agnostic, so they serve this flow as they are
credentials_env = publish_fixtures.credentials_env
fake_cos = publish_fixtures.fake_cos

pytestmark = [
    pytest.mark.parallel,
]

REMOTE_URL = 'https://github.com/LmeSzinc/AzurLaneAutoScript'

# committer time of the mock commits, 2020-09-13 12:26:40 UTC
COMMIT_TIME = 1600000000


def make_repo():
    """
    Build a mock repo of three commits on master, c2 is the latest.

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    parent = None
    for index in range(3):
        sha1 = f'c{index}'
        repo.register_commit(
            sha1, parents=[parent] if parent is not None else None,
            author_time=COMMIT_TIME - 20 + index * 10, author_tz=0)
        parent = sha1
    repo.register_branch('master', parent)
    repo.register_head(parent)
    return repo


def make_config():
    """
    Build the config of the repo, the window of every commit.

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE_URL, Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'),
        Lookback=LookbackConfig(MaxCommitCount=0, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
    )


@pytest.fixture
def generation(run_dir):
    """
    A git generation on the disk: the zips, the info, the records and the barrier.

    Returns:
        tuple[GitOverCdnBase, RepoLatest]: Seed of the flow and its record
    """
    base = GitOverCdnBase(make_repo(), make_config())
    for old in base.lookback_commit:
        file = base.zip_file(old)
        file.atomic_write(b'x' * 10)
        # the step that builds a zip declares it, the manifest is the touch record
        base.touch(file)
    latest = RepoLatest(base)
    with logger.mock_capture_writer() as capture:
        latest.write_info()
    channel = base.workspace.name
    workspace = base.workspace
    assert capture.concat() == (
        f'INFO | Writing version info of "{channel}": 2 update packs, "{workspace}/c2/info.json"\n')
    with logger.mock_capture_writer() as capture:
        ManifestWriter(base, latest=latest).run()
    assert capture.concat() == f"""\
INFO | Manifest of "{channel}": version=c2, 4 files, 0 private
INFO | Write local manifest: "{workspace}/.manifest.json"
INFO | Write manifest: "{workspace}/manifest.json"
"""
    with logger.mock_capture_writer() as capture:
        latest.run()
    assert capture.concat() == (
        f'INFO | Writing latest info: commit=c2, "{workspace}/latest.json"\n')
    return base, latest


def prefix_of(base):
    """
    The key prefix of the workspace on the fake service.

    Args:
        base (GitOverCdnBase): Base of the generation

    Returns:
        str: E.g. 'pack/LmeSzinc_AzurLaneAutoScript_master/'
    """
    return f'{REMOTE_PREFIX}/{base.workspace.name}/'


class TestPublication:
    @pytest.mark.trio
    async def test_the_generation_reaches_the_mirror(self, generation, credentials_env, monkeypatch):
        """Every file the contract names, the barrier and the contract are stored."""
        base, latest = generation
        publish_fixtures.prewarm_upload_runs(monkeypatch)
        run = GenerationRun(
            base.workspace, {REMOTE: make_remote(Concurrency=1)}, latest,
            client=credentials_env.client(), concurrency=1)

        with logger.mock_capture_writer() as capture:
            results = await run.run()

        assert [result.status for result in results] == [STATUS_OK]
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_AzurLaneAutoScript_master
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/5       10.00B c2/c0.zip
INFO |   PUT     2/5       10.00B c2/c1.zip
INFO |   PUT     3/5      189.00B c2/info.json
INFO | [cos-main] LmeSzinc_AzurLaneAutoScript_master: version=c2 5 to upload (518.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       44.00B latest.json  barrier
INFO |   PUT     5/5      265.00B manifest.json  manifest
"""
        manifest = Manifest.from_file(base.manifest_file)
        prefix = prefix_of(base)
        expected = sorted(manifest.files + ['manifest.json'])
        assert sorted(
            key[len(prefix):] for key in credentials_env.objects if key.startswith(prefix)
        ) == expected
        # the bytes on the mirror are the bytes of the generation
        stored = credentials_env.objects[f'{prefix}{LATEST_FILE}']
        assert stored.data == latest.file.atomic_read_bytes()

    @pytest.mark.trio
    async def test_a_second_run_writes_nothing(self, generation, credentials_env, monkeypatch):
        """The record of a warm generation is already on the mirror."""
        base, latest = generation
        publish_fixtures.prewarm_upload_runs(monkeypatch)
        first = GenerationRun(
            base.workspace, {REMOTE: make_remote(Concurrency=1)}, latest,
            client=credentials_env.client(), concurrency=1)
        with logger.mock_capture_writer() as capture:
            await first.run()
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_AzurLaneAutoScript_master
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/5       10.00B c2/c0.zip
INFO |   PUT     2/5       10.00B c2/c1.zip
INFO |   PUT     3/5      189.00B c2/info.json
INFO | [cos-main] LmeSzinc_AzurLaneAutoScript_master: version=c2 5 to upload (518.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     4/5       44.00B latest.json  barrier
INFO |   PUT     5/5      265.00B manifest.json  manifest
"""
        second = GenerationRun(
            base.workspace, {REMOTE: make_remote(Concurrency=1)}, latest,
            client=credentials_env.client(), concurrency=1)

        with logger.mock_capture_writer() as capture:
            results = await second.run()

        assert [result.status for result in results] == [STATUS_OK]
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              LmeSzinc_AzurLaneAutoScript_master
INFO | Update listing done
INFO | Update sync
INFO |   SAME    1/5       10.00B c2/c0.zip
INFO |   SAME    2/5       10.00B c2/c1.zip
INFO |   SAME    3/5      189.00B c2/info.json
INFO | [cos-main] LmeSzinc_AzurLaneAutoScript_master: version=c2 0 to upload (0.00B), 5 unchanged, 0 to retire (0.00B)
INFO |   SAME    4/5       44.00B latest.json  barrier
INFO |   SAME    5/5      265.00B manifest.json  manifest
"""
        assert results[0].uploaded == 0
        assert results[0].skipped == len(Manifest.from_file(base.manifest_file).files) + 1

    @pytest.mark.trio
    async def test_a_workspace_without_a_contract_is_skipped(self, generation, credentials_env):
        """A workspace whose record is missing is refused before the first request."""
        base, latest = generation
        file_remove(base.manifest_file)

        run = GenerationRun(
            base.workspace, {REMOTE: make_remote()}, latest,
            client=credentials_env.client())
        with logger.mock_capture_writer() as capture:
            results = await run.run()

        assert [result.status for result in results] == ['skipped']
        assert capture.concat() == """\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | [cos-main] LmeSzinc_AzurLaneAutoScript_master: skipped, manifest.json is not there yet
"""
        assert 'not there yet' in results[0].reason
        assert list(credentials_env.objects) == []
