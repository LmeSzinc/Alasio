"""
Tests for GitOverCdnRun: the run of one git-over-cdn config.

The generation (Repo) is faked on the module, the config reader is real and the
publication is a recorder, so the tests check what the run decides: what it
refuses, what it generates, what it publishes, and that it works on the config
object the caller read. The publication itself is tested with a fake store in
pack_server/publish, against both records; here the question is only whether the
record of this generation reaches it.

The steps are stubbed for the tests that decide whether a record reaches the
publication. The matrix of `--action` / `--dry-run` (TestTheFiveRuns) is the one
place where a whole log is asserted: only the clone is replaced, so the
generation is the flow of Repo over the mock repo, the publication is the real
one over the fake COS service, and its transfers are one at a time.

The config folder is listed by the entry of the run directory, not here, and the
lock of the channel is held by the entry too: see tests/deploy_dev/test_main.py.
"""

import os
from types import SimpleNamespace

import pytest
import trio

import alasio.deploy_dev.git_over_cdn.run as git_run
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig, GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.repo import Repo
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE, LatestInfo, RepoLatest
from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
from alasio.deploy_dev.pack_server.model import (
    STEP_GENERATE, STEP_UPLOAD, ConfigError, LookbackConfig, RepoConfig, RunSteps
)
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from tests.deploy_dev.git_over_cdn.test_repo_pack import FixedTool, make_pair
from tests.deploy_dev.pack_server.publish import conftest as publish_fixtures
from tests.deploy_dev.pack_server.publish.conftest import REMOTE, make_remote

# the fixtures of the fake service belong to the publish package of the pack
# server: the store is layout-agnostic, so they serve this flow as they are
credentials_env = publish_fixtures.credentials_env
fake_cos = publish_fixtures.fake_cos

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_AzurLaneAutoScript_master.yaml'
CHANNEL = 'LmeSzinc_AzurLaneAutoScript_master'

# the value the barrier of a fake generation carries
COMMIT = 'c2'
INFO = LatestInfo(commit=COMMIT, time='2020-09-13 12:26:40')


def config_content(remotes=''):
    """
    The content of a valid git-over-cdn config.

    Args:
        remotes (str): Yaml of a Publish group, '' for the default (no remote)

    Returns:
        str: Yaml text
    """
    return f"""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
{remotes}"""


REMOTES = """\
Publish:
  cos-main:
    Driver: cos
    Bucket: alasio-1250000000
    Region: ap-guangzhou
"""

# a Publish group with a typo the reader cannot hold: the whole map falls back
# to empty and the error is recorded, require_valid() is what refuses the file
BROKEN_REMOTES = """\
Publish:
  cos-main:
    Driver: cosx
    Bucket: alasio-1250000000
    Region: ap-guangzhou
"""

# committer time of the mock commits of the whole-flow test, 2020-09-13 12:26:40
COMMIT_TIME = 1600000000


def make_mock_repo():
    """
    Build a mock repo of two commits on master, c1 is the latest.

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    parent = None
    for index in range(2):
        sha1 = f'c{index}'
        repo.register_commit(
            sha1, parents=[parent] if parent is not None else None,
            author_time=COMMIT_TIME - 20 + index * 10, author_tz=0)
        parent = sha1
    repo.register_branch('master', parent)
    repo.register_head(parent)
    return repo


def write_model_config(run_dir, model, name=FILE):
    """
    Write the config of a run from the model, the way the entry reads it.

    Args:
        run_dir (str): Run directory
        model (GitOverCdnModel): The config to write
        name (str): File name in the config folder. Defaults to FILE
    """
    folder = f'{run_dir}/config'
    os.makedirs(folder, exist_ok=True)
    path = f'{folder}/{name}'
    with logger.mock_capture_writer() as capture:
        YamlConfig(path, model=GitOverCdnModel).write_data(model)
    assert capture.concat() == f"""\
INFO | Write config {path}
"""


def write_config(run_dir, content, name=FILE):
    """
    Write a config file into the config folder of the run directory.

    Args:
        run_dir (str): Run directory
        content (str): Yaml text of the config
        name (str): File name of the config. Defaults to FILE
    """
    folder = f'{run_dir}/config'
    os.makedirs(folder, exist_ok=True)
    with open(f'{folder}/{name}', 'w', encoding='utf-8') as f:
        f.write(content)


def read_config(run_dir, name=FILE):
    """
    Read the config file of the test the way the entry does.

    Args:
        run_dir (str): Run directory
        name (str): File name in the config folder. Defaults to FILE

    Returns:
        GitOverCdnConfig: The reader of the file
    """
    return GitOverCdnConfig(name)


class FakeRun:
    """The publication of a run, recording what it was handed."""

    calls = []

    def __init__(self, workspace, remotes, latest, client=None, source=''):
        self.workspace = workspace
        self.remotes = remotes
        self.latest = latest
        self.client = client
        self.source = source
        self.dry_runs = []
        FakeRun.calls.append(self)

    async def run(self, remotes=None, dry_run=False):
        self.dry_runs.append(dry_run)
        return []


@pytest.fixture
def fake_run(monkeypatch):
    """
    Replace the publication of a generation with the recorder.

    Returns:
        list[FakeRun]: One entry per publication built
    """
    FakeRun.calls = []
    monkeypatch.setattr(git_run, 'GenerationRun', FakeRun)
    return FakeRun.calls


def write_barrier(workspace):
    """
    Write the barrier of a generation that an earlier run made.

    Args:
        workspace (str | PathStr): Folder of the workspace
    """
    workspace.makedirs(exist_ok=True)
    workspace.joinpath(LATEST_FILE).atomic_write(
        b'{"commit":"c2","time":"2020-09-13 12:26:40"}')


def write_corrupt_barrier(workspace, content=b'not json'):
    """
    Write a barrier file that cannot be decoded as a latest.json barrier.

    Args:
        workspace (str | PathStr): Folder of the workspace
        content (bytes): Broken content. Defaults to b'not json'
    """
    workspace.makedirs(exist_ok=True)
    workspace.joinpath(LATEST_FILE).atomic_write(content)


def stub_generate(monkeypatch, calls):
    """
    Replace the generation of a config with one that writes a fixed generation.

    The stub writes the barrier of a version, the one file the run reads of a
    generation it made itself, and answers the record of it: the record a real
    generation hands over is the same object, read back from the same file.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): Record of the configs generated

    Returns:
        list: The same record
    """

    def fake(self):
        calls.append(('generate', self.config))
        workspace = env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        write_barrier(workspace)

        return SimpleNamespace(
            base=SimpleNamespace(workspace=workspace),
            latest=RepoLatest(workspace.joinpath(LATEST_FILE)),
        )

    def plan(self):
        calls.append(('plan', self.config))
        return [], []

    monkeypatch.setattr(GitOverCdnRun, '_generate', fake)
    monkeypatch.setattr(GitOverCdnRun, '_plan', plan)
    return calls


def run(awaitable):
    """
    Run one awaitable on a trio loop.

    Args:
        awaitable: Coroutine of the test

    Returns:
        Any: What the coroutine returned
    """
    return trio.run(lambda: awaitable)


class TestRunConfig:
    """Generate one config, from the object the caller read."""

    def test_a_config_that_publishes_nowhere(self, fs, run_dir, monkeypatch, fake_run):
        """An empty Publish map is generation and a publication of nothing."""
        write_config(run_dir, config_content())
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)

        with logger.mock_capture_writer() as capture:
            assert run(GitOverCdnRun(config).run_config()) == INFO
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is done, version=c2
"""
        assert calls == [('generate', config)]
        assert fake_run[0].remotes == {}
        assert fake_run[0].dry_runs == [False]

    def test_a_plan_of_an_upload_without_a_generation(self, fs, run_dir, monkeypatch, fake_run):
        """A planned upload of a workspace that has no barrier is skipped, not failed."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun(config).run_config(
                steps=RunSteps(dry_run=STEP_UPLOAD)))
        assert result is None
        assert calls == []
        assert fake_run == []
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
INFO | Config "{config.file}": the upload is planned, nothing is written
WARNING | Config "{config.file}": the workspace holds no barrier, the upload is skipped
"""

    def test_a_pack_config_is_refused(self, fs, run_dir, monkeypatch):
        """A file that does not declare this Type is not read by this reader."""
        write_config(run_dir, config_content().replace('Type: git', 'Type: pack'))
        calls = stub_generate(monkeypatch, [])
        with pytest.raises(ConfigError, match='declares Type "pack"'):
            read_config(run_dir)
        assert calls == []

    @pytest.mark.parametrize('steps', [
        None,
        RunSteps(action=STEP_UPLOAD),
        RunSteps(dry_run=STEP_UPLOAD),
    ])
    def test_a_value_that_fell_back_is_refused(self, fs, run_dir, monkeypatch, fake_run, steps):
        """A typo in the file stops the run before the generation or the upload.

        The model falls back to an empty Publish for a bad Driver and records the
        error; the run must not generate and report success for publishing
        nowhere, so require_valid() refuses the file first.
        """
        write_config(run_dir, config_content(BROKEN_REMOTES))
        calls = stub_generate(monkeypatch, [])
        path = f'{run_dir}/config/{FILE}'
        with logger.mock_capture_writer() as capture:
            config = read_config(run_dir)
        assert capture.concat() == f"""\
WARNING | Invalid git-over-cdn config value: ErrorInfoDetail(msg="Invalid value 'cosx' - at `$.Publish[...].Driver`", type=<ErrorType.INVALID_TAG_VALUE>, loc=('Publish', 'cos-main', 'Driver'), ctx=ErrorCtx(), error_value=UNSET, loc_resolved=True, error_value_resolved=False), file={path}
INFO | Write config {path}
"""
        assert config.data.Publish == {}
        with pytest.raises(ConfigError, match='Driver'):
            run(GitOverCdnRun(config).run_config(steps=steps))
        assert calls == []
        assert fake_run == []
        assert not os.path.exists(str(workspace_of()))

    def test_the_folder_is_not_listed_here(self):
        """The entry of the run directory lists the config folder; the run takes one config."""
        assert not hasattr(GitOverCdnRun, 'iter_config')
        assert not hasattr(GitOverCdnRun, 'run')


class TestCorruptBarrier:
    """A barrier that cannot be decoded is refused with the barrier named."""

    @pytest.mark.parametrize('content', [
        b'not json',
        b'{}',
        b'{"commit": 1, "time": "2020-09-13 12:26:40"}',
    ])
    def test_an_upload_with_a_corrupt_barrier_is_refused(
            self, fs, run_dir, monkeypatch, fake_run, content):
        """A corrupted barrier is an error that names it, not a missing barrier."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        workspace = workspace_of()
        write_corrupt_barrier(workspace, content)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError) as e:
                run(GitOverCdnRun(config).run_config(steps=RunSteps(action=STEP_UPLOAD)))
        assert str(e.value).startswith(
            f'Config "{config.file}": the workspace barrier '
            f'"{workspace.joinpath(LATEST_FILE)}" is corrupt: ')
        assert capture.concat() == (
            f'INFO | Config "{config.file}": the generation is skipped\n')
        assert calls == []
        assert fake_run == []

    def test_a_planned_upload_with_a_corrupt_barrier_is_refused(
            self, fs, run_dir, monkeypatch, fake_run):
        """A planned upload refuses a corrupted barrier too."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        workspace = workspace_of()
        write_corrupt_barrier(workspace)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError) as e:
                run(GitOverCdnRun(config).run_config(steps=RunSteps(dry_run=STEP_UPLOAD)))
        assert str(e.value).startswith(
            f'Config "{config.file}": the workspace barrier '
            f'"{workspace.joinpath(LATEST_FILE)}" is corrupt: ')
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
INFO | Config "{config.file}": the upload is planned, nothing is written
"""
        assert calls == []
        assert fake_run == []

    def test_a_generation_plan_with_a_corrupt_barrier_is_refused(
            self, fs, run_dir, monkeypatch, fake_run):
        """A skipped upload that reads the barrier refuses a corrupted one too."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        workspace = workspace_of()
        write_corrupt_barrier(workspace)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError) as e:
                run(GitOverCdnRun(config).run_config(steps=RunSteps(dry_run=STEP_GENERATE)))
        assert str(e.value).startswith(
            f'Config "{config.file}": the workspace barrier '
            f'"{workspace.joinpath(LATEST_FILE)}" is corrupt: ')
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is planned, nothing is written
INFO | Config "{config.file}": the upload is skipped
"""
        assert calls == [('plan', config)]
        assert fake_run == []


class TestTheClone:
    """The clone is built from the config reader, whose file names its folder."""

    def test_the_config_reader_reaches_the_clone(self, run_dir, monkeypatch):
        """The generation hands the reader to the clone of its repo, once per run."""
        write_config(run_dir, config_content())
        seen = []
        repo = object()

        class FakePackRepo:
            def __init__(self, config):
                seen.append(config)

            def run(self):
                return repo

        class FakeRepo:
            def __init__(self, repo, config):
                pass

            def run(self):
                pass

            def plan(self):
                return [], []

            def commit(self):
                pass

        monkeypatch.setattr(git_run, 'PackRepo', FakePackRepo)
        monkeypatch.setattr(git_run, 'Repo', FakeRepo)
        config = read_config(run_dir)
        runner = GitOverCdnRun(config)
        runner._generate()
        runner._plan()
        assert seen == [config]
        assert runner.repo is repo

    def test_the_repo_cache_is_used_when_set(self, run_dir, monkeypatch):
        """A repo set on the run, the way CI sets its checkout, skips the clone."""
        write_config(run_dir, config_content())
        repo = object()
        seen = []

        class FakePackRepo:
            def __init__(self, config):
                raise AssertionError('PackRepo must not be built when repo is set')

        class FakeRepo:
            def __init__(self, repo, config):
                seen.append(repo)

            def run(self):
                pass

            def plan(self):
                return [], []

            def commit(self):
                pass

        monkeypatch.setattr(git_run, 'PackRepo', FakePackRepo)
        monkeypatch.setattr(git_run, 'Repo', FakeRepo)
        config = read_config(run_dir)
        runner = GitOverCdnRun(config)
        runner.repo = repo
        runner._generate()
        runner._plan()
        assert seen == [repo, repo]


def model_of():
    """
    The config of the whole-flow tests: the mock repo, one lookback version.

    The publication runs one transfer in flight, so the lines of its report come
    in the order of the manifest and a whole log can be asserted line by line.

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(
            Remote='https://github.com/LmeSzinc/AzurLaneAutoScript',
            Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'),
        Lookback=LookbackConfig(MaxCommitCount=2, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
        Publish={REMOTE: make_remote(Concurrency=1)},
    )


def workspace_of():
    """
    The workspace of the config of the tests: {run directory}/pack/{channel}

    Returns:
        PathStr: Absolute path of the folder
    """
    return env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)


def real_generation(monkeypatch):
    """
    Replace the clone with the mock repo, and keep both steps of it real.

    The clone is the one step a test cannot run, it reaches the network: the
    generation of the config is then the flow of Repo over the mock repo, and
    its plan is the plan of the same flow, so the log of a run is the log of
    the real thing. The pack bytes are fixed, so a whole log is stable.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
    """

    def generate(self):
        gen = Repo(make_mock_repo(), self.config.data, tool=FixedTool(*make_pair()))
        gen.run()
        gen.commit()
        return gen

    def plan(self):
        return Repo(make_mock_repo(), self.config.data, tool=FixedTool(*make_pair())).plan()

    monkeypatch.setattr(GitOverCdnRun, '_generate', generate)
    monkeypatch.setattr(GitOverCdnRun, '_plan', plan)
    # the whole log of a run is asserted: the local generation is warmed in
    # prepare(), so the completion line stays out of the capture
    publish_fixtures.prewarm_upload_runs(monkeypatch)


def generate_workspace(config):
    """
    Write the generation of the config before the call under test.

    Args:
        config (GitOverCdnConfig): The config of the repo

    Returns:
        Repo: The flow that ran
    """
    gen = Repo(make_mock_repo(), config.data, tool=FixedTool(*make_pair()))
    gen.run()
    gen.commit()
    return gen


def generation_log(config, workspace):
    """
    The log of one generation, the whole flow of Repo.

    Args:
        config (GitOverCdnConfig): The config the run read
        workspace (PathStr): Folder of the workspace

    Returns:
        str: The log, one line per file the flow writes
    """
    return f"""\
============================================= GENERATE =============================================
INFO | GENERATE
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Generating update packs of "{CHANNEL}": 1 versions, latest=c1
INFO |   BUILD    1/1              c1/c0.zip
INFO | Writing update pack: c0 -> c1, "{workspace}/c1/c0.zip"
INFO | Update packs of "{CHANNEL}" generated: 1 versions, 0 kept, 1 built, latest=c1
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Exporting the release tree of "{CHANNEL}": version=c1
INFO | Exported the working tree of c1 to "{workspace}/.repo": 0 files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
INFO | Touched 0 release files of "{workspace}/.repo"
------------------------------------------- VERSION INFO -------------------------------------------
INFO | VERSION INFO
INFO | Writing version info of "{CHANNEL}": 1 update packs, "{workspace}/c1/info.json"
--------------------------------------------- MANIFEST ---------------------------------------------
INFO | MANIFEST
INFO | Manifest of "{CHANNEL}": version=c1, 3 files, 0 private
INFO | Write local manifest: "{workspace}/.manifest.json"
INFO | Write manifest: "{workspace}/manifest.json"
------------------------------------------- LATEST INFO --------------------------------------------
INFO | LATEST INFO
INFO | Writing latest info: commit=c1, "{workspace}/latest.json"
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Cleaned up "{CHANNEL}": 5 files kept, 0 removed
INFO | Repo "{CHANNEL}" committed
INFO | Config "{config.file}": the generation is done, version=c1
"""


def generated_workspace_log(config, workspace):
    """The log of generate_workspace(), the Repo flow without the run wrapper."""
    lines = generation_log(config, workspace).splitlines()
    return "\n".join(lines[2:-1]) + "\n"


def generation_plan_log(config, workspace):
    """
    The log of one plan of a generation, the whole plan of Repo.

    Args:
        config (GitOverCdnConfig): The config the run read
        workspace (PathStr): Folder of the workspace

    Returns:
        str: The log, one line per entry the plan names
    """
    return f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is planned, nothing is written
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Plan of update packs for "{CHANNEL}": 1 versions, latest=c1
INFO |   BUILD    1/1              c1/c0.zip
INFO | Plan of update packs for "{CHANNEL}": 0 kept, 1 to build
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Would export the working tree of c1 to "{workspace}/.repo": 0 files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
--------------------------------------------- RECORDS ----------------------------------------------
INFO | RECORDS
INFO |   WOULD WRITE    1/4              c1/info.json
INFO |   WOULD WRITE    2/4              .manifest.json  local
INFO |   WOULD WRITE    3/4              manifest.json
INFO |   WOULD WRITE    4/4              latest.json  barrier
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Plan of stale files for "{CHANNEL}": nothing to remove
"""


def upload_log():
    """
    The log of one publication, the real flow over the fake COS service.

    Returns:
        str: The log, one line per key the mirror receives
    """
    return f"""\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/4      341.00B c1/c0.zip
INFO |   PUT     2/4      114.00B c1/info.json
INFO | [cos-main] {CHANNEL}: version=c1 4 to upload (747.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     3/4       44.00B latest.json  barrier
INFO |   PUT     4/4      248.00B manifest.json  manifest
"""


def upload_plan_log():
    """
    The log of one planned publication: the same entries, nothing written.

    Returns:
        str: The log, one WOULD PUT line per key the mirror would receive
    """
    return f"""\
============================================== UPLOAD ==============================================
INFO | UPLOAD
---------------------- PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN ----------------------
INFO | PUBLISH LMESZINC_AZURLANEAUTOSCRIPT_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   WOULD PUT    1/4      341.00B c1/c0.zip
INFO |   WOULD PUT    2/4      114.00B c1/info.json
INFO | [cos-main] {CHANNEL}: version=c1 4 to upload (747.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   WOULD PUT    3/4       44.00B latest.json  barrier
INFO |   WOULD PUT    4/4      248.00B manifest.json  manifest
"""


class TestTheFiveRuns:
    """The five things one call can be, each with the whole log it writes.

    Only the clone is replaced: the generation is the flow of Repo over the mock
    repo, and the publication is the real one over the fake COS service, one
    transfer in flight, so the lines of the log come in the order of the
    manifest and a whole log can be asserted line by line.
    """

    @pytest.mark.trio
    async def test_the_whole_flow(self, fs, run_dir, credentials_env, monkeypatch):
        """No argument: the generation, then the publication of its record."""
        write_model_config(run_dir, model_of())
        config = read_config(run_dir)
        real_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            result = await GitOverCdnRun(config, client=credentials_env.client()).run_config()
        assert capture.concat() == generation_log(config, workspace_of()) + upload_log()
        assert result == LatestInfo(commit='c1', time='2020-09-13 12:26:30')

    @pytest.mark.trio
    async def test_the_generation_alone(self, fs, run_dir, credentials_env, monkeypatch):
        """--action=generate writes the workspace, and publishes nothing."""
        write_model_config(run_dir, model_of())
        config = read_config(run_dir)
        real_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            result = await GitOverCdnRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(action=STEP_GENERATE))
        assert capture.concat() == (
            generation_log(config, workspace_of())
            + f'INFO | Config "{config.file}": the upload is skipped\n')
        assert result == LatestInfo(commit='c1', time='2020-09-13 12:26:30')
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_upload_alone(self, fs, run_dir, credentials_env, monkeypatch):
        """--action=upload publishes the workspace the disk holds, and generates nothing."""
        write_model_config(run_dir, model_of())
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        real_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            result = await GitOverCdnRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD))
        assert capture.concat() == (
            f'INFO | Config "{config.file}": the generation is skipped\n' + upload_log())
        assert result.commit == 'c1'

    @pytest.mark.trio
    async def test_the_plan_of_the_generation(self, fs, run_dir, credentials_env, monkeypatch):
        """--dry-run=generate reports the generation, and writes nothing."""
        write_model_config(run_dir, model_of())
        config = read_config(run_dir)
        real_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            result = await GitOverCdnRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(dry_run=STEP_GENERATE))
        assert capture.concat() == (
            generation_plan_log(config, workspace_of())
            + f'INFO | Config "{config.file}": the upload is skipped\n')
        assert result is None
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_plan_of_the_upload(self, fs, run_dir, credentials_env, monkeypatch):
        """--dry-run=upload reports the publication, and sends nothing."""
        write_model_config(run_dir, model_of())
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        real_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            result = await GitOverCdnRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(dry_run=STEP_UPLOAD))
        assert capture.concat() == (
            f'INFO | Config "{config.file}": the generation is skipped\n'
            f'INFO | Config "{config.file}": the upload is planned, nothing is written\n'
            + upload_plan_log())
        assert result.commit == 'c1'
        assert credentials_env.objects == {}
