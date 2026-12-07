"""
Tests for GitOverCdnRun: the run of one git-over-cdn config.

The generation (Repo) is faked on the module, the config reader is real and the
publication is a recorder, so the tests check what the run decides: what it
refuses, what it generates, what it publishes, and that it works on the config
object the caller read. The publication itself is tested with a fake store in
pack_server/publish, against both records; here the question is only whether the
record of this generation reaches it.

The config folder is listed by the entry of the run directory, not here, and the
lock of the channel is held by the entry too: see tests/deploy_dev/test_main.py.
"""

import os
from types import SimpleNamespace

import pytest
import trio

import alasio.deploy_dev.git_over_cdn.run as git_run
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
from alasio.deploy_dev.pack_server.model import STEP_GENERATE, STEP_UPLOAD, ConfigError, RunSteps
from alasio.ext import env
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_AzurLaneAutoScript_master.yaml'
CHANNEL = 'LmeSzinc_AzurLaneAutoScript_master'

# the value a record of a fake generation answers
INFO = 'info of the generation'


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


def stub_generate(monkeypatch, calls):
    """
    Replace the generation of a config with one that answers a fake generation.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): Record of the configs generated

    Returns:
        list: The same record
    """

    def fake(config):
        calls.append(('generate', config))

        return SimpleNamespace(
            base=SimpleNamespace(workspace=env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)),
            latest=SimpleNamespace(info=INFO),
        )

    def plan(config):
        calls.append(('plan', config))
        return [], []

    monkeypatch.setattr(git_run, '_generate', fake)
    monkeypatch.setattr(git_run, '_plan', plan)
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

        assert run(GitOverCdnRun().run_config(config)) == INFO
        assert calls == [('generate', config)]
        assert fake_run[0].remotes == {}
        assert fake_run[0].dry_runs == [False]

    def test_a_plan_of_an_upload_without_a_generation(self, fs, run_dir, monkeypatch, fake_run):
        """A planned upload of a workspace that has no barrier is skipped, not failed."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun().run_config(
                config, steps=RunSteps(dry_run=STEP_UPLOAD)))
        assert result is None
        assert calls == []
        assert fake_run == []
        assert 'the workspace holds no barrier, the upload is skipped' in capture.concat()

    def test_a_pack_config_is_refused(self, fs, run_dir, monkeypatch):
        """A file that does not declare this Type is not read by this reader."""
        write_config(run_dir, config_content().replace('Type: git', 'Type: pack'))
        calls = stub_generate(monkeypatch, [])
        with pytest.raises(ConfigError, match='declares Type "pack"'):
            read_config(run_dir)
        assert calls == []

    def test_the_folder_is_not_listed_here(self):
        """The entry of the run directory lists the config folder; the run takes one config."""
        assert not hasattr(GitOverCdnRun, 'iter_config')
        assert not hasattr(GitOverCdnRun, 'run')


def write_barrier(workspace):
    """
    Write the barrier of a generation that an earlier run made.

    Args:
        workspace (str): Folder of the workspace
    """
    workspace.makedirs(exist_ok=True)
    workspace.joinpath('latest.json').atomic_write(
        b'{"commit":"c2","time":"2020-09-13 12:26:40"}')


class TestTheFiveRuns:
    """The five things one call can be, each with the whole log it writes.

    The generation and the publication are stubbed, so the log is the one the
    run adds around them: each step of the publication writes its own lines
    (see pack_server/publish).
    """

    def test_the_whole_flow(self, fs, run_dir, monkeypatch, fake_run):
        """No argument: the generation, then the publication of its record."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        client = object()
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun(client=client).run_config(config))
        assert calls == [('generate', config)]
        assert capture.concat() == """\
============================================= GENERATE =============================================
INFO | GENERATE
"""
        assert result == INFO
        assert len(fake_run) == 1
        publication = fake_run[0]
        assert publication.workspace == env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        assert publication.remotes == config.data.Publish
        assert publication.latest.info == INFO
        assert publication.client is client
        assert publication.source == config.file
        assert publication.dry_runs == [False]

    def test_the_generation_alone(self, fs, run_dir, monkeypatch, fake_run):
        """--action=generate writes the workspace, and publishes nothing."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun().run_config(
                config, steps=RunSteps(action=STEP_GENERATE)))
        assert calls == [('generate', config)]
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the upload is skipped
"""
        assert result == INFO
        assert fake_run == []

    def test_the_upload_alone(self, fs, run_dir, monkeypatch, fake_run):
        """--action=upload publishes the workspace the disk holds, and generates nothing."""
        write_config(run_dir, config_content(REMOTES))
        workspace = env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        write_barrier(workspace)
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun().run_config(
                config, steps=RunSteps(action=STEP_UPLOAD)))
        assert calls == []
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
"""
        assert result.commit == 'c2'
        assert len(fake_run) == 1
        assert fake_run[0].workspace == workspace
        assert fake_run[0].latest.version == 'c2'
        assert fake_run[0].dry_runs == [False]

    def test_the_plan_of_the_generation(self, fs, run_dir, monkeypatch, fake_run):
        """--dry-run=generate reports the generation, and writes nothing."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun().run_config(
                config, steps=RunSteps(dry_run=STEP_GENERATE)))
        assert calls == [('plan', config)]
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is planned, nothing is written
INFO | Config "{config.file}": the upload is skipped
"""
        assert result is None
        assert fake_run == []

    def test_the_plan_of_the_upload(self, fs, run_dir, monkeypatch, fake_run):
        """--dry-run=upload reports the publication, and sends nothing."""
        write_config(run_dir, config_content(REMOTES))
        workspace = env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        write_barrier(workspace)
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            result = run(GitOverCdnRun().run_config(
                config, steps=RunSteps(dry_run=STEP_UPLOAD)))
        assert calls == []
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
INFO | Config "{config.file}": the upload is planned, nothing is written
"""
        assert result.commit == 'c2'
        assert len(fake_run) == 1
        assert fake_run[0].workspace == workspace
        assert fake_run[0].latest.version == 'c2'
        assert fake_run[0].dry_runs == [True]
