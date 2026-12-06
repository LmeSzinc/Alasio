"""
Tests for GitOverCdnRun: the run of one git-over-cdn config.

The generation of a generation (Repo) is faked on the module, the config reader
is real, so the tests check what the run decides: what it refuses, what it
generates, and that it works on the config object the caller read. The
publication of a git generation is not implemented yet, so a config that
declares a remote is refused with a message that says so instead of reported as
published.

The config folder is listed by the entry of the run directory, not here, and the
lock of the channel is held by the entry too: see tests/deploy_dev/test_main.py.
"""

import os

import pytest
import trio

import alasio.deploy_dev.git_over_cdn.run as git_run
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
from alasio.deploy_dev.pack_server.model import ConfigError
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_AzurLaneAutoScript_master.yaml'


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


def stub_generate(monkeypatch, calls):
    """
    Replace the generation of a config with one that records the call.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): Record of the configs generated

    Returns:
        list: The same record
    """

    def fake(config):
        calls.append(config)
        return f'info {config.data.Repo.Repo}'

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

    def test_a_remote_is_refused(self, fs, run_dir, monkeypatch):
        """A config that declares a remote cannot be published yet, and is not generated."""
        write_config(run_dir, config_content(REMOTES))
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with pytest.raises(ConfigError, match='publication .* is not implemented yet') as e:
            run(GitOverCdnRun().run_config(config))
        assert calls == []
        # the message names the remote and the file the operator has to edit
        message = str(e.value)
        assert 'cos-main' in message
        assert f'file="{config.file}"' in message

    def test_the_workspace_is_generated(self, fs, run_dir, monkeypatch):
        """A config that publishes nowhere is the generation alone, and returns the barrier."""
        write_config(run_dir, config_content())
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        assert run(GitOverCdnRun().run_config(config)) == 'info AzurLaneAutoScript'
        assert calls == [config]

    def test_a_dry_run_generates_nothing(self, fs, run_dir, monkeypatch):
        """A dry run prints the plan and leaves the workspace alone."""
        write_config(run_dir, config_content())
        calls = stub_generate(monkeypatch, [])
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            assert run(GitOverCdnRun().run_config(config, dry_run=True)) is None
        assert calls == []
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
