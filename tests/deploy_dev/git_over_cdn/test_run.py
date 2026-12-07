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
from alasio.deploy_dev.pack_server.model import ConfigError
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
        calls.append(config)

        return SimpleNamespace(
            base=SimpleNamespace(workspace=env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)),
            latest=SimpleNamespace(info=INFO),
        )

    monkeypatch.setattr(git_run, '_generate', fake)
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

    def test_a_config_is_generated_then_published(self, fs, run_dir, monkeypatch, fake_run):
        """The record of the generation reaches the publication of the config."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        client = object()

        result = run(GitOverCdnRun(client=client).run_config(config))

        assert result == INFO
        assert calls == [config]
        assert len(fake_run) == 1
        publication = fake_run[0]
        assert publication.workspace == env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        assert publication.remotes == config.data.Publish
        assert publication.latest.info == INFO
        assert publication.client is client
        assert publication.source == config.file
        assert publication.dry_runs == [False]

    def test_a_config_that_publishes_nowhere(self, fs, run_dir, monkeypatch, fake_run):
        """An empty Publish map is generation and a publication of nothing."""
        write_config(run_dir, config_content())
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)

        assert run(GitOverCdnRun().run_config(config)) == INFO
        assert calls == [config]
        assert fake_run[0].remotes == {}
        assert fake_run[0].dry_runs == [False]

    def test_a_dry_run_generates_nothing(self, fs, run_dir, monkeypatch, fake_run):
        """A dry run prints the plan and leaves the workspace alone."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            assert run(GitOverCdnRun().run_config(config, dry_run=True)) is None
        assert calls == []
        assert fake_run == []
        assert 'dry run, the generation is skipped' in capture.concat()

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
