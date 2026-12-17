"""
Tests for the example files under alasio/deploy_dev/example.

The config example must stay readable by the pack model and pass the checks of
every remote driver; the workflow example must stay aligned with the required
arguments and checkout contract of the CI entry.
"""
import msgspec
import pytest

from alasio.deploy_dev.pack_server import model as model_module
from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.deploy_dev.pack_server.model import CosRemote, PackRepoConfig, PackRepoModel, WebDavRemote, require_valid
from alasio.deploy_dev.pack_server.publish.drivers import DRIVERS
from alasio.ext import env
from alasio.ext.file.yamlconfig import build_help_map, insert_comments
from alasio.ext.file.yamlfile import yaml_dumps, yaml_loads
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

EXAMPLE_DIR = env.ALASIO_ROOT.joinpath('alasio/deploy_dev/example')
PACKCONFIG_BYTES = EXAMPLE_DIR.joinpath('packconfig.yml').atomic_read_bytes()


class TestPackConfig:
    """packconfig.yml is a valid pack config of the example repository."""

    @staticmethod
    def read():
        return PackRepoConfig.from_source(PACKCONFIG_BYTES, 'packconfig.yml')

    def test_config_is_valid(self):
        """The example passes the reader, require_valid and the driver checks."""
        config = self.read()
        assert require_valid(config) is None
        assert config.errors == []
        assert config.data.Type == 'pack'
        assert config.data.workspace_name == 'LmeSzinc_AzurLaneAutoScript_master'
        for name, remote in config.data.Publish.items():
            DRIVERS[type(remote)].check(name, remote)

    def test_repo_and_remotes(self):
        """The example names the repo and one remote of each driver."""
        model = self.read().data
        assert (model.Repo.Author, model.Repo.Repo, model.Repo.Branch) == (
            'LmeSzinc', 'AzurLaneAutoScript', 'master')
        assert isinstance(model.Publish['tencent-cos'], CosRemote)
        assert isinstance(model.Publish['123pan-webdav'], WebDavRemote)
        assert model.Publish['tencent-cos'].EnvPrefix == 'ALASIO_COS'
        assert model.Publish['123pan-webdav'].EnvPrefix == 'ALASIO_123PAN_WEBDAV'

    def test_file_is_the_formatted_model(self):
        """The example is already the formatted output of the config model.

        The pack server formats a config file with the help comments of the
        model when it reads an invalid one. The example must stay in that
        format: a change of the model fields or comments fails here, so the
        example is updated together with the model.
        """
        config = self.read()
        text = yaml_dumps(msgspec.to_builtins(config.data)).decode('utf-8')
        formatted = insert_comments(text, build_help_map(PackRepoModel))
        assert formatted.encode('utf-8') == PACKCONFIG_BYTES, (
            'packconfig.yml is not the formatted output of PackRepoModel, '
            'update the example to match the current config format')

    def test_read_and_write_keeps_the_file(self, fs, monkeypatch):
        """Reading and writing the example through the config reader is a fixed point."""
        root = PathStr.new(fs.root_dir.path).joinpath('pack_server')
        fs.create_dir(root)
        monkeypatch.setattr(env, 'PROJECT_ROOT', root)
        # the run directory check runs once per process, check this test's root
        monkeypatch.setattr(model_module, 'check_run_dir', check_run_dir.__wrapped__)
        target = root.joinpath('config/packconfig.yml')
        fs.create_file(target, contents=PACKCONFIG_BYTES)
        config = PackRepoConfig('packconfig.yml')
        assert config.errors == []
        # the formatted text of the data equals the file, no write is needed
        assert config.need_write() is False
        assert config.write() is False
        assert target.atomic_read_bytes() == PACKCONFIG_BYTES


class TestPackGen:
    """packgen.yml runs the CI entry with the checkout contract it requires."""

    @staticmethod
    def read():
        source = EXAMPLE_DIR.joinpath('packgen.yml').atomic_read_bytes()
        return yaml_loads(source)

    def test_triggers(self):
        """The workflow runs on a push to the packed branch and manually."""
        workflow = self.read()
        # PyYAML reads the unquoted `on` key as the bool True (YAML 1.1)
        triggers = workflow.get('on', workflow.get(True))
        assert set(triggers) == {'push', 'workflow_dispatch'}

    def test_checkout_contract(self):
        """The checkout fetches the full history and the tags."""
        steps = self.read()['jobs']['pack']['steps']
        checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
        assert checkout['with']['fetch-depth'] == 0
        assert checkout['with']['fetch-tags'] is True

    def test_concurrency_is_not_cancelling(self):
        """One run per workspace, and a run is not cancelled in flight."""
        workflow = self.read()
        assert workflow['concurrency']['group'] == 'pack-LmeSzinc_AzurLaneAutoScript_master'
        assert workflow['concurrency']['cancel-in-progress'] is False

    def test_runner_and_python(self):
        """The workflow runs on ubuntu-latest with Python 3.14."""
        job = self.read()['jobs']['pack']
        assert job['runs-on'] == 'ubuntu-latest'
        steps = job['steps']
        setup = next(step for step in steps if step.get('uses', '').startswith('astral-sh/setup-uv@'))
        assert setup['with']['python-version'] == '3.14'
        run = steps[-1]['run']
        assert 'uv run --no-project --python 3.14' in run

    def test_ci_entry_command(self):
        """The run step calls the CI entry with every required argument."""
        steps = self.read()['jobs']['pack']['steps']
        run = steps[-1]['run']
        assert 'python -m alasio.deploy_dev.main_ci' in run
        assert '--repo .' in run
        assert '--config-file .github/packconfig.yml' in run
        assert '--work-dir "$RUNNER_TEMP/alasio-pack"' in run
        assert '--trigger-commit "$GITHUB_SHA"' in run

    def test_credentials_env(self):
        """The credentials env of the run match the EnvPrefix of the remotes."""
        steps = self.read()['jobs']['pack']['steps']
        env = steps[-1]['env']
        assert set(env) == {
            'ALASIO_COS_SECRET_ID',
            'ALASIO_COS_SECRET_KEY',
            'ALASIO_123PAN_WEBDAV_USERNAME',
            'ALASIO_123PAN_WEBDAV_PASSWORD',
        }
