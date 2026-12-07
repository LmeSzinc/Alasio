"""
Tests for PackRun: one config is generated and then published, in that order.

The generation (PackRepo / Repo) is faked on the run module, the config reader is
real and the publication runs over the in-process COS service, so the tests check
the chain itself: a config that fails to generate is not published, a failed
publication is reported, and the two halves see the same config object.

`run_config()` takes a config object that the caller read and runs under a lock
the caller holds: the entry of the run directory lists the folder, reads each
file and takes the lock, so the order of the configs, the per-config log files
and the lock are tested there.
"""

from types import SimpleNamespace

import pytest

import alasio.deploy_dev.pack_server.run as run_module
from alasio.deploy_dev.pack_server.model import (
    STEP_GENERATE, STEP_UPLOAD, ConfigError, PackRepoConfig, PackRepoModel, RepoConfig, RunSteps
)
from alasio.deploy_dev.pack_server.publish.channel import ChannelUpload
from alasio.deploy_dev.pack_server.run import PackRun
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import use_memory_lock
from tests.deploy_dev.pack_server.publish import conftest as publish_fixtures
from tests.deploy_dev.pack_server.publish.conftest import (
    AUTHOR, BRANCH, BROKEN_VALUE_CONFIG, CHANNEL, REPO, Generation, make_model, make_remote, write_text_config
)

# the fixtures of the publication, reused here: the services of the mirror and the
# credentials belong to that package, and the run drives the real publication
credentials_env = publish_fixtures.credentials_env
fake_cos = publish_fixtures.fake_cos

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_Repo_master.yaml'


@pytest.fixture
def run_dir(fs, monkeypatch):
    """
    A run directory of the pack server, set as env.PROJECT_ROOT.

    The lock of a channel is swapped for the in-memory lock of the tests, see
    the conftest of the pack server.

    Returns:
        PathStr: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path).joinpath('pack_server')
    root.makedirs(exist_ok=True)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    use_memory_lock(monkeypatch)
    return root


def write_config(root, name=FILE, remotes=None, branch=BRANCH):
    """
    Write a config file of a run directory.

    Args:
        root (PathStr): Run directory
        name (str): File name in the config folder. Defaults to FILE
        remotes (dict): The remotes of the config, one fake COS by default
        branch (str): Branch of the repo, the last part of the workspace name.
            Defaults to BRANCH
    """
    folder = root.joinpath('config')
    folder.makedirs(exist_ok=True)
    model = make_model(remotes)
    model.Repo.Branch = branch
    YamlConfig(folder.joinpath(name), model=PackRepoModel).write_data(model)


def read_config(root, name=FILE):
    """
    Read the config file of the test the way the entry does.

    Args:
        root (PathStr): Run directory
        name (str): File name in the config folder. Defaults to FILE

    Returns:
        PackRepoConfig: The reader of the file
    """
    return PackRepoConfig(name)


def stub_generation(monkeypatch, calls=None, fail=()):
    """
    Replace the two steps of a generation with ones that record the call.

    The generate step writes a generation on the disk, so the upload that
    follows it finds a workspace; the plan step only records the call.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): ('generate' | 'plan', workspace name) of every call,
            filled here
        fail (tuple): Config names whose generation fails
    """
    calls = [] if calls is None else calls

    def generate(config):
        name = config.data.workspace_name
        if name in fail:
            raise ValueError(f'cannot pack {name}')
        # the generator writes pack/{workspace}; the name of the fixture channel
        # is the one of make_model()
        generation = Generation(env.PROJECT_ROOT.joinpath('pack').joinpath(name))
        generation.write('aaaaaaaa', {
            'packrepo/aaaaaaaa/full.pack': b'full pack',
        })
        calls.append(('generate', name))
        # the record of the generation, None for the publication to read the
        # one the workspace holds, as a real generation writes it
        return SimpleNamespace(latest=None)

    def plan(config):
        calls.append(('plan', config.data.workspace_name))
        return {'latest': '', 'window': 0, 'present': 0, 'barrier': ''}

    monkeypatch.setattr(run_module, '_generate', generate)
    monkeypatch.setattr(run_module, '_plan', plan)
    return calls


class TestPackRun:
    """Generate then publish, for the one config the caller read."""

    @pytest.mark.trio
    async def test_the_two_halves_see_the_config_object(self, run_dir, credentials_env,
                                                       monkeypatch):
        """The generation and the publication read the object the caller read.

        One file, one read: the caller's reader is what both halves use, so an
        edit of the file between the read and the run does not reach the run.
        """
        write_config(run_dir)
        stub_generation(monkeypatch)
        seen = []
        generate = run_module._generate

        def checked_generate(config):
            seen.append(config)
            return generate(config)

        original = ChannelUpload.run

        async def checked_upload(self, dry_run=False):
            seen.append(self.local.workspace)
            return await original(self, dry_run)

        monkeypatch.setattr(run_module, '_generate', checked_generate)
        monkeypatch.setattr(ChannelUpload, 'run', checked_upload)
        config = read_config(run_dir)
        await PackRun(client=credentials_env.client()).run_config(config)
        # the generation gets the object, the publication the folder of the same
        # workspace: one file, one read
        assert seen[0] is config
        assert seen[1] == env.PROJECT_ROOT.joinpath('pack').joinpath(
            config.data.workspace_name)

    @pytest.mark.trio
    async def test_a_failed_generation_is_not_published(self, run_dir, credentials_env,
                                                        monkeypatch):
        """A config whose generation failed is reported and its mirror untouched."""
        write_config(run_dir)
        stub_generation(monkeypatch, fail=(CHANNEL,))
        with pytest.raises(ValueError, match=f'cannot pack {CHANNEL}'):
            await PackRun(client=credentials_env.client()).run_config(read_config(run_dir))
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_a_value_that_fell_back_is_refused(self, run_dir, credentials_env):
        """A value the reader replaced with its default stops the config.

        YamlConfig falls back to the default of a value that fails validation
        and records the failure; the run must not publish with a value nobody
        wrote, so require_valid() refuses the file before the first request.
        """
        write_text_config(run_dir, BROKEN_VALUE_CONFIG, FILE)
        with pytest.raises(ConfigError, match='Concurrency'):
            await PackRun(client=credentials_env.client()).run_config(read_config(run_dir))
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_a_broken_config_is_refused(self, run_dir, credentials_env, monkeypatch):
        """A config that has to be edited fails before the generation.

        It is a ConfigError, not a failed config: another attempt cannot fix a
        value the operator has to fill in.
        """
        folder = run_dir.joinpath('config')
        folder.makedirs(exist_ok=True)
        YamlConfig(folder.joinpath(FILE), model=PackRepoModel).write_data(
            PackRepoModel(Repo=RepoConfig(Remote='u', Author='', Repo=REPO, Branch=BRANCH)))
        generated = stub_generation(monkeypatch)
        # the reader refuses the empty Author, before a run is built
        with pytest.raises(ConfigError, match='Empty Author'):
            read_config(run_dir)
        assert generated == []
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_config_of_another_server_is_refused(self, run_dir, credentials_env):
        """A git config never reaches the pack reader, and its mirror is untouched."""
        folder = run_dir.joinpath('config')
        folder.makedirs(exist_ok=True)
        with open(folder.joinpath(FILE), 'w', encoding='utf-8') as f:
            f.write(f"""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/{REPO}
  Author: {AUTHOR}
  Repo: {REPO}
  Branch: {BRANCH}
""")
        with pytest.raises(ConfigError, match='declares Type "git"'):
            read_config(run_dir)
        assert credentials_env.objects == {}


def make_workspace(run_dir):
    """
    Put the generation of one version in the workspace of the fixture.

    Args:
        run_dir (PathStr): Run directory
    """
    Generation(run_dir.joinpath('pack').joinpath(CHANNEL)).write('aaaaaaaa', {
        'packrepo/aaaaaaaa/full.pack': b'full pack',
    })


# one transfer in flight, so the lines of a publication come in the order of the
# manifest, which is what the log of a run is asserted against
ONE_AT_A_TIME = {'cos-main': make_remote(Concurrency=1)}


class TestTheFiveRuns:
    """The five things one call can be, each with the whole log it writes.

    The two steps are stubbed: their own reports are tested with the steps, and
    the log here is the one the run adds around them.
    """

    @pytest.mark.trio
    async def test_the_whole_flow(self, run_dir, credentials_env, monkeypatch):
        """No argument: the generation, then its publication."""
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        calls = stub_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(client=credentials_env.client()).run_config(config)
        assert calls == [('generate', CHANNEL)]
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO |   PUT 1/3    9.00B packrepo/aaaaaaaa/full.pack
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 3 to upload (284.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT 2/3   28.00B packrepo/latest.pack  barrier
INFO |   PUT 3/3  247.00B manifest.json  manifest
"""
        # the content file, the barrier and the manifest
        assert [result.status for result in results] == ['ok']
        assert results[0].uploaded == 3
        assert f'pack/{CHANNEL}/manifest.json' in credentials_env.objects

    @pytest.mark.trio
    async def test_the_generation_alone(self, run_dir, credentials_env, monkeypatch):
        """--action=generate writes the workspace, and publishes nothing."""
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        calls = stub_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(client=credentials_env.client()).run_config(
                config, steps=RunSteps(action=STEP_GENERATE))
        assert calls == [('generate', CHANNEL)]
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the upload is skipped
"""
        assert results is None
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_upload_alone(self, run_dir, credentials_env, monkeypatch):
        """--action=upload publishes the workspace on the disk, and generates nothing."""
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        make_workspace(run_dir)
        config = read_config(run_dir)
        calls = stub_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(client=credentials_env.client()).run_config(
                config, steps=RunSteps(action=STEP_UPLOAD))
        assert calls == []
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO |   PUT 1/3    9.00B packrepo/aaaaaaaa/full.pack
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 3 to upload (284.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT 2/3   28.00B packrepo/latest.pack  barrier
INFO |   PUT 3/3  247.00B manifest.json  manifest
"""
        assert [result.status for result in results] == ['ok']

    @pytest.mark.trio
    async def test_the_plan_of_the_generation(self, run_dir, credentials_env, monkeypatch):
        """--dry-run=generate reports the generation, and writes nothing."""
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        calls = stub_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(client=credentials_env.client()).run_config(
                config, steps=RunSteps(dry_run=STEP_GENERATE))
        assert calls == [('plan', CHANNEL)]
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is planned, nothing is written
INFO | Config "{config.file}": the upload is skipped
"""
        assert results is None
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_plan_of_the_upload(self, run_dir, credentials_env, monkeypatch):
        """--dry-run=upload reports the publication, and sends nothing."""
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        make_workspace(run_dir)
        config = read_config(run_dir)
        calls = stub_generation(monkeypatch)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(client=credentials_env.client()).run_config(
                config, steps=RunSteps(dry_run=STEP_UPLOAD))
        assert calls == []
        assert capture.concat() == f"""\
INFO | Config "{config.file}": the generation is skipped
INFO | Config "{config.file}": the upload is planned, nothing is written
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO |   PUT 1/3    9.00B packrepo/aaaaaaaa/full.pack
INFO | [cos-main] LmeSzinc_Repo_master: version=aaaaaaaa 3 to upload (284.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT 2/3   28.00B packrepo/latest.pack  barrier
INFO |   PUT 3/3  247.00B manifest.json  manifest
"""
        assert [result.status for result in results] == ['dry-run']
        assert credentials_env.objects == {}
