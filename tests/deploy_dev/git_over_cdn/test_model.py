"""
Tests for the git-over-cdn config models, see GitOverCdnModel.

The model reuses RepoConfig, LookbackConfig and the RemoteConfig union of the
pack server, and adds no output group of its own: the local side keeps the
current generation only, the previous one is the business of the remote and its
GraceSeconds. GitOverCdnConfig reads the file from the config folder of the run
directory, creates a missing one from the model, and refuses an empty Author,
Repo, Remote or Branch.
"""
import msgspec
import pytest
from msgspecerror import ErrorType

from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig, GitOverCdnModel
from alasio.deploy_dev.pack_server.model import (
    ConfigError, CosRemote, LookbackConfig, RepoConfig, WebDavRemote, require_formatted, require_valid
)
from alasio.ext.file.yamlconfig import ANY_KEY, build_help_map
from alasio.ext.file.yamlfile import yaml_loads
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_AzurLaneAutoScript_master.yaml'

VALID = """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  MaxCommitCount: 90
  MaxCommitDay: 0
"""


def config_file(run_dir, name=FILE):
    """
    Path of a config file in the config folder of the run directory.

    Args:
        run_dir (str): Run directory
        name (str): File name. Defaults to FILE

    Returns:
        str: Path of the config file
    """
    return f'{run_dir}/config/{name}'


def read_config(file):
    """
    Read a config file of the fake filesystem.

    Args:
        file (str): Path of the yaml file

    Returns:
        Any: The parsed yaml data, in builtin types
    """
    with open(file, encoding='utf-8') as f:
        return yaml_loads(f.read().encode('utf-8'))


def iter_help_line(help_map=None):
    """
    Iter the help lines of GitOverCdnModel, the comments YamlConfig writes.

    The help map describes the model, and the default model publishes nowhere,
    so the lines of a remote have no key in the file to be written above: a
    path through ANY_KEY is skipped. The help of the Publish group documents
    the remote fields instead.

    Args:
        help_map (dict): {path: help_text | None} map of the model, the whole
            map by default

    Yields:
        str: Help text line, the text after the "# " of a comment line
    """
    if help_map is None:
        help_map = build_help_map(GitOverCdnModel)
    for path, help_text in help_map.items():
        if help_text is None or ANY_KEY in path:
            continue
        if len(path) > 1 and path[0] == 'Publish':
            # a remote key of the empty default map: the ANY_KEY entries and
            # the tag value branches of the remote union
            continue
        yield from ([help_text] if isinstance(help_text, str) else help_text)


class TestGitOverCdnModel:
    """The config of one repo, before the file is read."""

    def test_default(self):
        """The default config has the default repo, lookback and no remote."""
        model = GitOverCdnModel()
        assert model.Repo == RepoConfig()
        assert model.Lookback == LookbackConfig()
        assert model.Publish == {}

    def test_no_output_group(self):
        """How many folders the disk keeps is not a choice of the operator."""
        assert not hasattr(GitOverCdnModel(), 'Output')

    def test_no_env_group(self):
        """The server downloads nothing, so it has no proxy to configure."""
        assert not hasattr(GitOverCdnModel(), 'Env')

    def test_workspace_name(self):
        """The workspace is named after the author, the repo and the branch."""
        model = GitOverCdnModel(Repo=RepoConfig(
            Remote='https://github.com/LmeSzinc/AzurLaneAutoScript',
            Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'))
        assert model.workspace_name == 'LmeSzinc_AzurLaneAutoScript_master'

    @pytest.mark.parametrize('author, repo, branch', [
        ('LmeSzinc', 'AzurLaneAutoScript', 'feature/x'),
        ('Lme:Szinc', 'AzurLaneAutoScript', 'master'),
        ('LmeSzinc', 'Azur/LaneAutoScript', 'master'),
        ('LmeSzinc', 'AzurLaneAutoScript', 'master:'),
    ])
    def test_workspace_name_is_a_single_component(self, author, repo, branch):
        """A name with a separator or a refused character would nest or escape the pack folder."""
        model = GitOverCdnModel(Repo=RepoConfig(
            Remote='https://github.com/LmeSzinc/AzurLaneAutoScript',
            Author=author, Repo=repo, Branch=branch))
        with pytest.raises(ConfigError) as e:
            _ = model.workspace_name
        assert str(e.value).startswith('Invalid workspace name ')


class TestGitOverCdnConfig:
    """Reading the config of a repo from the config folder of the run directory."""

    def test_read_missing_file(self, fs, run_dir):
        """A file that does not exist is created from the model, then the empty config is refused."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError, match='Empty Author'):
                GitOverCdnConfig(FILE)
        file = config_file(run_dir)
        assert capture.concat() == f"""\
WARNING | Invalid git-over-cdn config value: [Errno 2] No such file or directory: '{file}', file={file}
INFO | Write config {file}
"""
        # the created file holds the default config, the operator fills it
        assert read_config(file) == msgspec.to_builtins(GitOverCdnModel())

    def test_read_values(self, fs, run_dir):
        """The values of the file are read into the model, including the remotes."""
        fs.create_file(config_file(run_dir), contents="""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: dev
Lookback:
  MaxCommitCount: 57
  MaxCommitDay: 0
  MaxTagCount: 3
  MaxTagDay: 30
  Parent: parent-0
  LookbackBranch:
    - master
  AdditionalCommit:
    - 4f3a8b2c1d5e6f708192a3b4c5d6e7f8091a2b3c
Publish:
  cos-main:
    Driver: cos
    Bucket: alasio-1250000000
    Region: ap-guangzhou
    Prefix: git
    GraceSeconds: 1800
    Concurrency: 2
  nas:
    Driver: webdav
    BaseUrl: https://nas.example:5006/dav/pack
""")
        config = GitOverCdnConfig(FILE)
        assert config.errors == []
        assert config.data.Repo.Remote == 'https://github.com/LmeSzinc/AzurLaneAutoScript'
        assert config.data.Repo.Author == 'LmeSzinc'
        assert config.data.Repo.Repo == 'AzurLaneAutoScript'
        assert config.data.Repo.Branch == 'dev'
        assert config.data.Lookback.MaxCommitCount == 57
        assert config.data.Lookback.MaxCommitDay == 0
        assert config.data.Lookback.MaxTagCount == 3
        assert config.data.Lookback.MaxTagDay == 30
        assert config.data.Lookback.Parent == 'parent-0'
        assert config.data.Lookback.LookbackBranch == ['master']
        assert config.data.Lookback.AdditionalCommit == [
            '4f3a8b2c1d5e6f708192a3b4c5d6e7f8091a2b3c']
        # the remotes are the union of the pack server, picked by Driver
        assert isinstance(config.data.Publish['cos-main'], CosRemote)
        assert config.data.Publish['cos-main'].Bucket == 'alasio-1250000000'
        assert config.data.Publish['cos-main'].Region == 'ap-guangzhou'
        assert config.data.Publish['cos-main'].Prefix == 'git'
        assert config.data.Publish['cos-main'].GraceSeconds == 1800
        assert config.data.Publish['cos-main'].Concurrency == 2
        assert isinstance(config.data.Publish['nas'], WebDavRemote)
        assert config.data.Publish['nas'].BaseUrl == 'https://nas.example:5006/dav/pack'
        assert config.data.Publish['nas'].GraceSeconds == 3600

    @pytest.mark.parametrize('empty, contents', [
        ('Empty Author', """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Repo: AzurLaneAutoScript
  Branch: master
"""),
        ('Empty Repo name', """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Branch: master
"""),
        ('Empty Remote', """\
Type: git
Repo:
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""),
        ('Empty Branch', """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: ''
"""),
    ])
    def test_empty_repo_value(self, fs, run_dir, empty, contents):
        """An empty Author / Repo / Remote / Branch is refused, every user needs them."""
        fs.create_file(config_file(run_dir), contents=contents)
        with pytest.raises(ConfigError, match=f'{empty}.*{FILE}'):
            GitOverCdnConfig(FILE)

    def test_invalid_value_is_named_in_the_empty_field_error(self, fs, run_dir):
        """A broken value is reported with the empty field it fell back over."""
        fs.create_file(config_file(run_dir), contents="""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  MaxCommitDay: abc
""")
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError) as e:
                GitOverCdnConfig(FILE)
        message = str(e.value)
        assert message.startswith('Empty Author in the git-over-cdn config')
        assert 'the file holds invalid values' in message
        assert 'MaxCommitDay' in message

    def test_stale_output_group_is_refused(self, fs, run_dir):
        """An Output group of an earlier version is an unknown field and refuses the config."""
        fs.create_file(config_file(run_dir), contents=VALID + """\
Output:
  KeepVersions: 3
""")
        with logger.mock_capture_writer():
            config = GitOverCdnConfig(FILE)
        assert config.data.Repo.Author == 'LmeSzinc'
        # the model declares no output group, so the value reached nothing
        assert not hasattr(config.data, 'Output')
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('Output',)
        with pytest.raises(ConfigError, match='Output'):
            require_valid(config)

    def test_an_unknown_section_is_refused(self, fs, run_dir):
        """A typo of a top-level key is refused instead of publishing nowhere."""
        fs.create_file(config_file(run_dir), contents=VALID + """\
Publishh:
  cos-main:
    Driver: cos
    Bucket: alasio-1250000000
    Region: ap-guangzhou
""")
        with logger.mock_capture_writer():
            config = GitOverCdnConfig(FILE)
        assert config.data.Publish == {}
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('Publishh',)
        with pytest.raises(ConfigError, match='Publishh'):
            require_valid(config)

    def test_a_git_config_must_be_formatted(self):
        """A git config read from source passes the format check only when current."""
        config = GitOverCdnConfig.from_source(VALID.encode('utf-8'), 'git.yaml')
        with pytest.raises(ConfigError, match='not the formatted output'):
            require_formatted(config)
        formatted = config.formatted_text().encode('utf-8')
        config = GitOverCdnConfig.from_source(formatted, 'git.yaml')
        assert require_formatted(config) is None

    def test_write_template(self, fs, run_dir):
        """The template is written, an up to date one is left alone, and it has no Output."""
        file = config_file(run_dir, GitOverCdnConfig.TEMPLATE_FILE)
        with logger.mock_capture_writer() as capture:
            assert GitOverCdnConfig.write_template() is True
        assert capture.concat() == f"""\
INFO | Write config {file}
"""
        # the template holds the default config and the help of the model
        assert read_config(file) == msgspec.to_builtins(GitOverCdnModel())
        with open(file, encoding='utf-8') as f:
            text = f.read()
        help_lines = list(iter_help_line())
        assert help_lines
        for line in help_lines:
            assert f'# {line}' in text
        assert 'Output' not in text
        # the second write finds the template up to date and leaves it alone
        assert GitOverCdnConfig.write_template() is False

    def test_iter_files_is_not_here(self):
        """The reader reads one file: the entry of the run directory lists the folder."""
        assert not hasattr(GitOverCdnConfig, 'iter_files')

    def test_file_outside_config_folder(self, fs, run_dir):
        """A path that escapes the config folder is refused."""
        fs.create_file(f'{run_dir}/{FILE}', contents=VALID)
        with pytest.raises(ConfigError):
            GitOverCdnConfig(f'../{FILE}')

    def test_config_of_each_file(self, fs, run_dir):
        """Every file has its own config, the reader is not bound to a single file."""
        other = 'LmeSzinc_StarRailCopilot_master.yaml'
        fs.create_file(config_file(run_dir), contents=VALID)
        fs.create_file(config_file(run_dir, other), contents=VALID.replace(
            'AzurLaneAutoScript', 'StarRailCopilot'))
        first = GitOverCdnConfig(FILE)
        second = GitOverCdnConfig(other)
        assert first.file == config_file(run_dir)
        assert second.file == config_file(run_dir, other)
        assert first.data.Repo.Repo == 'AzurLaneAutoScript'
        assert second.data.Repo.Repo == 'StarRailCopilot'


class TestConfigType:
    """The Type field: which server owns a config file, read before any model."""

    def test_the_model_declares_its_type(self):
        """The default config of this server says so, and the template says so too."""
        assert GitOverCdnModel().Type == 'git'
        assert GitOverCdnConfig.TYPE == 'git'

    def test_the_template_has_a_name_of_its_own(self):
        """The two servers write two templates: neither overwrites the other."""
        assert GitOverCdnConfig.TEMPLATE_FILE == 'template_git.yaml'

    def test_a_file_without_the_key_is_refused(self, fs, run_dir):
        """This server is new, its configs declare the Type; the message says how."""
        content = VALID.replace('Type: git\n', '')
        fs.create_file(config_file(run_dir), contents=content)
        with pytest.raises(ConfigError, match='add "Type: git"') as e:
            GitOverCdnConfig(FILE)
        assert str(config_file(run_dir)) in str(e.value)
        # the file is not a config of this server, so it is not written either
        assert read_config(config_file(run_dir)) == yaml_loads(content.encode('utf-8'))

    def test_a_pack_config_is_refused_and_not_rewritten(self, fs, run_dir):
        """The pack config would lose Env and its own values if a model read it."""
        content = VALID.replace('Type: git', 'Type: pack')
        fs.create_file(config_file(run_dir), contents=content)
        with pytest.raises(ConfigError, match='declares Type "pack"'):
            GitOverCdnConfig(FILE)
        with open(config_file(run_dir), encoding='utf-8') as f:
            assert f.read() == content

    def test_an_unknown_type_is_refused(self, fs, run_dir):
        """A Type this server does not know names the value and the file."""
        fs.create_file(config_file(run_dir), contents=VALID.replace('Type: git', 'Type: wheel'))
        with pytest.raises(ConfigError, match="Unknown Type 'wheel'"):
            GitOverCdnConfig(FILE)

    def test_a_broken_file_is_not_rewritten(self, fs, run_dir):
        """A file that cannot be read as yaml is reported, never repaired."""
        content = 'Type: git\nLookback: [unclosed\n'
        fs.create_file(config_file(run_dir), contents=content)
        with pytest.raises(ConfigError, match='not readable yaml'):
            GitOverCdnConfig(FILE)
        with open(config_file(run_dir), encoding='utf-8') as f:
            assert f.read() == content
