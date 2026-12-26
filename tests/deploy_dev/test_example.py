"""
Tests for the example files under alasio/deploy_dev/example.

The config example must stay readable by the pack model and pass the checks of
every remote driver; the workflow example must stay aligned with the required
arguments and checkout contract of the CI entry.
"""
import ast
import re
import subprocess
import sys

import msgspec
import pytest

from alasio.deploy.simple_pip.parse_req import Requirements
from alasio.deploy_dev.example.update import main as update_main, update_config
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.pack_server import model as model_module
from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.deploy_dev.pack_server.model import (
    ConfigError, CosRemote, PackRepoConfig, PackRepoModel, WebDavRemote, require_valid
)
from alasio.deploy_dev.pack_server.publish.drivers import DRIVERS
from alasio.ext import env
from alasio.ext.file.yamlconfig import build_help_map, insert_comments
from alasio.ext.file.yamlfile import yaml_dumps, yaml_loads
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.logger import logger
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

    def test_runs_only_in_the_repo_repository(self):
        """The job runs only in the repository named by Repo, never in a fork."""
        job = self.read()['jobs']['pack']
        model = TestPackConfig.read().data
        assert job['if'] == (
            f"github.repository == '{model.Repo.Author}/{model.Repo.Repo}'")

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

    def test_alasio_version_comes_from_requirements(self):
        """The workflow pins alasio to the version its dependency file pins."""
        steps = self.read()['jobs']['pack']['steps']
        run = steps[-1]['run']
        assert "uv run --quiet --no-project --python 3.14 python -c '" in run
        assert 'ALASIO_DEPS=requirements.txt' in run
        assert '[ ! -f "$ALASIO_DEPS" ] && [ -f pyproject.toml ]' in run
        assert "' < \"$ALASIO_DEPS\")" in run
        assert '--with "alasio[backend,pack]==${ALASIO_VERSION}"' in run
        assert '--with "alasio[backend,pack]"' not in run
        # the pin is read before the step installs alasio at it
        assert run.index('< "$ALASIO_DEPS"') < run.index('--with "alasio[backend,pack]==')
        assert 'python3' not in run


class TestWorkflowAlasioVersion:
    """The inline script of packgen.yml reads the alasio pin before installation."""

    PIN_FORMS = [
        ('alasio==2.0.8\n', '2.0.8'),
        ('alasio == 2.0.8\n', '2.0.8'),
        ('alasio[backend,pack]==2.0.8\n', '2.0.8'),
        ('alasio==2.0.8; python_version < "3.9"\n', '2.0.8'),
        ('alasio==2.0.8  # pinned by the lock\n', '2.0.8'),
        ('alasio==2.0.8#comment\n', '2.0.8'),
        ('alasio==2.0.8 \\\n    --hash=sha256:abcd\n', '2.0.8'),
        ('alasio==2.0.8\r\n', '2.0.8'),
        ('AlAsio==2.0.8\n', '2.0.8'),
        ('  alasio==2.0.8\n', '2.0.8'),
        ('alasio==2.0.8rc1\n', '2.0.8rc1'),
    ]

    NON_PIN_FORMS = [
        'httpx==0.28.1\ntrio==0.34.0\n',
        '# alasio==2.0.8\n',
        '--extra-index-url https://example.com/alasio==2.0.8\n',
        'notalasio==2.0.8\nalasio-extra==2.0.8\n',
        'alasio>=2.0.8\n',
        'alasio\n',
        'alasio==2.0.*\n',
        'alasio===2.0.8\n',
        'alasio @ https://example.com/alasio-2.0.8-py3-none-any.whl\n',
    ]

    PYPROJECT_PINS = [
        ('[project]\ndependencies = ["adbutils==0.11.0", "AlAsio[backend,pack]==2.0.8", "trio==0.34.0"]\n',
         '2.0.8'),
        ('[project]\ndependencies = ["alasio==2.0.8 ; python_version < \'3.12\'"]\n', '2.0.8'),
        ('[project.optional-dependencies]\nbackend = ["alasio[backend,pack]==2.0.8"]\n', '2.0.8'),
        ('[dependency-groups]\ntest = ["pytest==8.3.4", "alasio==2.0.8", {include-group = "lint"}]\n',
         '2.0.8'),
        ('[tool.poetry.dependencies]\npython = "==3.8.20"\nalasio = "==2.0.8"\ntrio = "0.27.0"\n',
         '2.0.8'),
        ('[tool.poetry.dependencies]\nalasio = "2.0.8"\n', '2.0.8'),
        ('[tool.poetry.dependencies]\nalasio = "=2.0.8"\n', '2.0.8'),
        ('[tool.poetry.group.dev.dependencies]\nalasio = "0.2.8"\n', '0.2.8'),
        ('[tool.poetry.dev-dependencies]\nalasio = "==2.0.8"\n', '2.0.8'),
        ('[tool.poetry.extras]\nfull = ["alasio==2.0.8"]\n', '2.0.8'),
        ('[project]\ndependencies = ["httpx==0.28.1"]\n\n[tool.poetry.dependencies]\nalasio = "==2.0.8"\n',
         '2.0.8'),
        # the same version named twice is still one pin
        ('alasio==2.0.8\nalasio==2.0.8\n', '2.0.8'),
        ('[project]\ndependencies = ["alasio==2.0.8"]\n\n[tool.poetry.dependencies]\nalasio = "2.0.8"\n',
         '2.0.8'),
    ]

    CONFLICT_FORMS = [
        'alasio==2.0.8\nalasio==2.0.9\n',
        'alasio==2.0.8\nAlAsio[backend,pack]==2.0.9\n',
        '[project]\ndependencies = ["alasio==2.0.8"]\n\n[project.optional-dependencies]\nfull = ["alasio==2.0.9"]\n',
        '[project]\ndependencies = ["alasio==2.0.8"]\n\n[tool.poetry.dependencies]\nalasio = "2.0.9"\n',
    ]

    PYPROJECT_NON_PINS = [
        '[project]\ndependencies = ["alasio>=2.0.8"]\n',
        '[tool.poetry.dependencies]\nalasio = "^2.0"\n',
        '[tool.poetry.dependencies]\nalasio = "~2.0"\n',
        '[tool.poetry.dependencies]\nalasio = ">=2.0.8"\n',
        '[tool.poetry.dependencies]\nalasio = "2.0.*"\n',
        '[tool.poetry.dependencies]\nalasio = { git = "https://example.com/alasio.git" }\n',
        '[tool.poetry.dependencies]\nalasio = { path = "../alasio" }\n',
        '# alasio == 2.0.8\n[project]\ndependencies = []\n',
    ]

    @staticmethod
    def code():
        """The Python code the workflow runs, cut out of the packgen.yml run step."""
        workflow = yaml_loads(EXAMPLE_DIR.joinpath('packgen.yml').atomic_read_bytes())
        run = workflow['jobs']['pack']['steps'][-1]['run']
        _, sep, rest = run.partition("uv run --quiet --no-project --python 3.14 python -c '")
        assert sep, 'the workflow reads the alasio pin inline with the uv-installed Python'
        code, sep, _ = rest.partition("' < \"$ALASIO_DEPS\")")
        assert sep, 'the inline script reads the dependency file from stdin'
        return code

    @staticmethod
    def pattern():
        """The regular expression of the inline script, read out of its AST."""
        for node in ast.walk(ast.parse(TestWorkflowAlasioVersion.code())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == 'findall' and node.args \
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                return node.args[0].value
        raise AssertionError('the inline script carries no re.findall() of the pin')

    @staticmethod
    def run(content):
        """Run the inline script in a child process with `content` on stdin."""
        return subprocess.run(
            [sys.executable, '-c', TestWorkflowAlasioVersion.code()],
            input=content, capture_output=True, encoding='utf-8', timeout=60)

    def test_the_uv_style_file(self):
        """The pins, the via and from annotations and the options of a uv lock."""
        content = """\
--extra-index-url https://py38deps.github.io/py38deps/simple/

adbutils==0.11.0
    # via
    #   azurlaneautoscript (pyproject.toml)
    # from https://pypi.org/simple
AlAsio[backend,image]==2.0.8
    # via azurlaneautoscript (pyproject.toml)
    # from https://pypi.org/simple
trio==0.34.0
"""
        result = self.run(content)
        assert result.returncode == 0, result.stderr
        assert result.stdout == '2.0.8\n'
        assert result.stderr == ''
        # the inline regex reads the pin the client parser reads
        with logger.mock_capture_writer() as capture:
            assert Requirements(content).dict_deps['alasio'] == '2.0.8'
        assert capture.concat() == """\
WARNING | 3 pins have no provided source, treated as official: the requirements file declares the extra index "https://py38deps.github.io/py38deps/simple/"
"""

    @pytest.mark.parametrize('content, expected', PIN_FORMS)
    def test_pin_forms(self, content, expected):
        """The forms of an exact pin in a requirements file are read."""
        result = self.run(content)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f'{expected}\n'
        assert result.stderr == ''

    @pytest.mark.parametrize('content', NON_PIN_FORMS)
    def test_a_missing_pin_fails(self, content):
        """A file without an exact pin fails the command with the reason."""
        result = self.run(content)
        assert result.returncode != 0
        assert result.stdout == ''
        assert 'not pinned in requirements.txt' in result.stderr

    @pytest.mark.parametrize('content, expected', PIN_FORMS)
    def test_the_regex_matches_the_pin(self, content, expected):
        """The regex of the inline script matches each exact pin on its own."""
        assert re.findall(self.pattern(), content) == [expected]

    @pytest.mark.parametrize('content', NON_PIN_FORMS)
    def test_the_regex_ignores_non_pins(self, content):
        """The regex of the inline script matches no other line of the file."""
        # the inline script strips the comments of the file before the search
        text = re.sub(r'(?m)#.*$', '', content)
        assert re.findall(self.pattern(), text) == []

    @pytest.mark.parametrize('content', CONFLICT_FORMS)
    def test_pins_of_the_same_version_pass(self, content):
        """Two lines naming the same version are one pin, the command passes."""
        result = self.run(content.replace('2.0.9', '2.0.8'))
        assert result.returncode == 0, result.stderr
        assert result.stdout == '2.0.8\n'
        assert result.stderr == ''

    @pytest.mark.parametrize('content', CONFLICT_FORMS)
    def test_pins_of_different_versions_fail(self, content):
        """Two pins naming different versions fail the command before anything installs."""
        result = self.run(content)
        assert result.returncode != 0
        assert result.stdout == ''
        assert 'alasio is pinned to more than one version: 2.0.8, 2.0.9' in result.stderr

    def test_uses_the_standard_library_only(self):
        """The script runs before alasio is installed, so it imports no alasio module."""
        imported = set()
        for node in ast.walk(ast.parse(self.code())):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split('.')[0])
        assert imported == {'re', 'sys'}

    @pytest.mark.parametrize('content, expected', PYPROJECT_PINS)
    def test_pyproject_pins(self, content, expected):
        """An exact pin of a pyproject.toml is read by the same line regex."""
        result = self.run(content)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f'{expected}\n'
        assert result.stderr == ''

    @pytest.mark.parametrize('content', PYPROJECT_NON_PINS)
    def test_pyproject_non_pins_fail(self, content):
        """A pyproject.toml without an exact pin fails with the reason."""
        result = self.run(content)
        assert result.returncode != 0
        assert result.stdout == ''
        assert 'not pinned in requirements.txt or pyproject.toml' in result.stderr


MINIMAL_PACK = b"""\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""

MINIMAL_GIT = b"""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""


class TestUpdateConfig:
    """update.py rewrites one deploy config to the current model format."""

    def test_the_example_packconfig_is_up_to_date(self, fs):
        """The shipped example is already the formatted output of the model."""
        fs.create_file('/packconfig.yml', contents=PACKCONFIG_BYTES)
        assert update_config('/packconfig.yml') is False
        assert atomic_read_bytes('/packconfig.yml') == PACKCONFIG_BYTES

    def test_a_pack_config_is_rewritten_once(self, fs):
        """A valid config that differs from the model output is rewritten once."""
        fs.create_file('/packconfig.yml', contents=MINIMAL_PACK)
        with logger.mock_capture_writer() as capture:
            assert update_config('/packconfig.yml') is True
        assert capture.concat() == 'INFO | Write config /packconfig.yml\n'
        expected = PackRepoConfig.from_source(MINIMAL_PACK, '/packconfig.yml').formatted_text()
        assert open('/packconfig.yml', encoding='utf-8').read() == expected
        with logger.mock_capture_writer() as capture:
            assert update_config('/packconfig.yml') is False
        assert capture.concat() == ''

    def test_a_git_config_is_rewritten_once(self, fs):
        """A git-over-cdn config is updated with the git model format."""
        fs.create_file('/git.yml', contents=MINIMAL_GIT)
        with logger.mock_capture_writer() as capture:
            assert update_config('/git.yml') is True
        assert capture.concat() == 'INFO | Write config /git.yml\n'
        expected = GitOverCdnConfig.from_source(MINIMAL_GIT, '/git.yml').formatted_text()
        assert open('/git.yml', encoding='utf-8').read() == expected
        assert 'Type: git' in expected
        assert update_config('/git.yml') is False

    @pytest.mark.parametrize('extra, match', [
        (b'Lookback:\n  Parent: parent-1\n', 'Parent'),
        (b'Publishh:\n  cos-main:\n    Driver: cos\n', 'Publishh'),
    ])
    def test_an_invalid_config_is_not_overwritten(self, fs, extra, match):
        """A file the model refuses stays as it is, never replaced by defaults."""
        content = MINIMAL_PACK + extra
        fs.create_file('/packconfig.yml', contents=content)
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError, match=match):
                update_config('/packconfig.yml')
        assert atomic_read_bytes('/packconfig.yml') == content

    def test_line_endings_are_rewritten(self, fs):
        """A CRLF file holding the current text is still written, to the LF model text."""
        text = PackRepoConfig.from_source(MINIMAL_PACK, '/packconfig.yml').formatted_text()
        content = text.replace('\n', '\r\n').encode('utf-8')
        fs.create_file('/packconfig.yml', contents=content)
        with logger.mock_capture_writer() as capture:
            assert update_config('/packconfig.yml') is True
        assert capture.concat() == 'INFO | Write config /packconfig.yml\n'
        assert atomic_read_bytes('/packconfig.yml') == text.encode('utf-8')
        assert update_config('/packconfig.yml') is False

    def test_a_missing_file_is_refused(self, fs):
        """A path that does not exist is reported as a ConfigError."""
        with pytest.raises(ConfigError, match='Cannot read deploy config'):
            update_config('/missing.yml')

    def test_main_returns_zero_and_updates(self, fs):
        """The command line entry updates the file, and stays zero when current."""
        fs.create_file('/packconfig.yml', contents=MINIMAL_PACK)
        with logger.mock_capture_writer():
            assert update_main(['/packconfig.yml']) == 0
        assert update_main(['/packconfig.yml']) == 0

    def test_main_reports_a_config_error(self, fs, capsys):
        """A config the model refuses returns exit code 2 with the reason on stderr."""
        fs.create_file('/broken.yml', contents=b'Type: wheel\n')
        assert update_main(['/broken.yml']) == 2
        assert "Unknown Type 'wheel'" in capsys.readouterr().err
