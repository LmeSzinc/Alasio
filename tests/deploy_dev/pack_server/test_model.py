"""
Tests for the pack server config models, see PackRepoModel.

PackRepoConfig reads the config of a repo from the config folder of the run
directory, the file is created from the model with the help comments when it
does not exist, and invalid values fall back to their defaults. Author, Repo,
Remote and Branch must not be empty: every user of the config needs them, so
the reader refuses an empty one and the users do not check them again.
"""
import msgspec
import pytest
from msgspecerror import ErrorType

from alasio.deploy_dev.pack_server import model
from alasio.deploy_dev.pack_server.gate import RunDirError, check_run_dir
from alasio.deploy_dev.pack_server.model import (
    STEP_GENERATE, STEP_UPLOAD, STEPS, ConfigError, EnvConfig, LookbackConfig, PackRepoConfig, PackRepoModel,
    RepoConfig, RunSteps, WheelConfig, require_formatted, require_valid
)
from alasio.ext import env
from alasio.ext.file.yamlconfig import ANY_KEY, build_help_map
from alasio.ext.file.yamlfile import yaml_loads
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_AzurLaneAutoScript.yaml'


@pytest.fixture
def run_dir(fs, monkeypatch):
    """
    A run directory of the pack server, set as env.PROJECT_ROOT.

    Returns:
        str: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path).joinpath('pack_server')
    fs.create_dir(root)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    return root


def config_file(run_dir, name=FILE):
    """
    Path of a config file in the config folder of the run directory.

    Returns:
        str:
    """
    return f'{run_dir}/config/{name}'


def read_config(file):
    """
    Read a config file of the fake filesystem

    Returns:
        Any: The parsed yaml data, in builtin types
    """
    with open(file, encoding='utf-8') as f:
        return yaml_loads(f.read().encode('utf-8'))


def iter_help_line(help_map=None):
    """
    Iter the help lines of the default PackRepoModel, the comment lines
    YamlConfig writes above the keys of the generated file

    The help map describes the model, and the default model publishes nowhere,
    so the lines of a remote have no key in the file to be written above: a
    path through ANY_KEY is skipped. The example of the group comment is the
    documentation of the remote fields instead.

    Args:
        help_map (dict): {path: help_text | None} map of the model, the whole
            map by default

    Yields:
        str: Help text line, the text after the "# " of a comment line
    """
    if help_map is None:
        help_map = build_help_map(PackRepoModel)
    for path, help_text in help_map.items():
        if help_text is None or ANY_KEY in path:
            continue
        if len(path) > 1 and path[0] == 'Publish':
            # a remote key of the empty default map: the ANY_KEY entries and
            # the tag value branches of the remote union
            continue
        yield from ([help_text] if isinstance(help_text, str) else help_text)


class TestRequireFormatted:
    """A config read from source must be the formatted output of its model."""

    SOURCE = b"""\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""

    def test_a_formatted_source_passes(self):
        """The formatted text of the model is accepted as it is."""
        config = PackRepoConfig.from_source(self.SOURCE, '.github/packconfig.yml')
        source = config.formatted_text().encode('utf-8')
        formatted = PackRepoConfig.from_source(source, '.github/packconfig.yml')
        assert require_formatted(formatted) is None

    def test_a_different_source_is_refused(self):
        """A source that differs from the formatted output names the update command."""
        config = PackRepoConfig.from_source(self.SOURCE, '.github/packconfig.yml')
        with pytest.raises(ConfigError) as e:
            require_formatted(config)
        message = str(e.value)
        assert 'not the formatted output of the current model' in message
        assert 'python -m alasio.deploy_dev.example.update .github/packconfig.yml' in message

    def test_a_crlf_source_passes(self):
        """The line endings of a checkout do not refuse an otherwise current file."""
        text = PackRepoConfig.from_source(self.SOURCE, 'pack.yaml').formatted_text()
        source = text.replace('\n', '\r\n').encode('utf-8')
        config = PackRepoConfig.from_source(source, 'pack.yaml')
        assert require_formatted(config) is None

    def test_a_file_config_is_refused(self, fs, run_dir):
        """The check needs the source; a config read from a file has none."""
        fs.create_file(config_file(run_dir), contents=self.SOURCE)
        config = PackRepoConfig(FILE)
        with pytest.raises(ConfigError, match='not read from source'):
            require_formatted(config)


class TestLookbackConfig:
    """The lookback restrictions of a repo."""

    def test_default(self):
        """The default restrictions are 0 / 90 / 0 / 365 days, and no branch or commit."""
        lookback = LookbackConfig()
        assert lookback.MaxCommitCount == 0
        assert lookback.MaxCommitDay == 90
        assert lookback.MaxTagCount == 0
        assert lookback.MaxTagDay == 365
        assert lookback.Parent == 'parent-all'
        assert lookback.LookbackBranch == []
        assert lookback.AdditionalCommit == []

    def test_default_not_shared(self):
        """The default list is not shared among instances, a filled one stays empty."""
        first = LookbackConfig()
        first.AdditionalCommit.append('abc')
        assert LookbackConfig().AdditionalCommit == []

    @pytest.mark.parametrize('field', [
        'MaxCommitCount',
        'MaxCommitDay',
        'MaxTagCount',
        'MaxTagDay',
    ])
    def test_a_negative_bound_is_refused(self, field):
        """A negative bound would silently give an empty window, so the model refuses it."""
        with pytest.raises(msgspec.ValidationError):
            msgspec.convert({field: -1}, type=LookbackConfig)

    @pytest.mark.parametrize('field', [
        'MaxCommitCount',
        'MaxCommitDay',
        'MaxTagCount',
        'MaxTagDay',
    ])
    def test_zero_is_allowed(self, field):
        """Zero means no limit, a value the model accepts."""
        assert getattr(msgspec.convert({field: 0}, type=LookbackConfig), field) == 0


class TestEnvConfig:
    """The environment of the machine the pack server runs on."""

    def test_default(self):
        """No proxy by default: the downloads of the server go out directly."""
        assert EnvConfig().Proxy == ''


class TestWheelConfig:
    """The wheels of the provided pins the pack server downloads."""

    def test_default(self):
        """No filter by default: every wheel of a version is downloaded."""
        wheel = WheelConfig()
        assert wheel.Python == []
        assert wheel.System == []

    def test_default_not_shared(self):
        """The default lists are not shared among instances."""
        first = WheelConfig()
        first.Python.append('cp38')
        first.System.append('windows_x64')
        assert WheelConfig().Python == []
        assert WheelConfig().System == []

    def test_valid_values(self):
        """The supported Python versions and systems are read from the config."""
        config = PackRepoConfig.from_source(b"""\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Wheel:
  Python:
    - cp38
    - cp39
    - cp314
    - cp314t
  System:
    - windows_x64
""")
        assert config.data.Wheel.Python == ['cp38', 'cp39', 'cp314', 'cp314t']
        assert config.data.Wheel.System == ['windows_x64']

    @pytest.mark.parametrize('field, value', [
        ('Python', 'cp37'),
        ('Python', 'cp38t'),
        ('Python', 'cp316'),
        ('System', 'windows'),
        ('System', 'linux'),
    ])
    def test_invalid_values(self, field, value):
        """An unknown version or system is refused by the model validation."""
        source = f"""\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Wheel:
  {field}:
    - {value}
""".encode('utf-8')
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig.from_source(source)
        error, = config.errors
        assert error.loc == ('Wheel', field, 0)
        assert error.type is ErrorType.INVALID_ENUM_VALUE
        assert capture.concat() == f'WARNING | Invalid pack config value: {error}, file=<config>\n'
        with pytest.raises(ConfigError, match=value):
            require_valid(config)

    @pytest.mark.parametrize('tag', [
        'cp38', 'cp39', 'cp310', 'cp311', 'cp312', 'cp313', 'cp314', 'cp315',
        'cp313t', 'cp314t', 'cp315t',
    ])
    def test_every_supported_python_tag(self, tag):
        """The model constraints accept every supported Python version tag."""
        wheel = msgspec.convert({'Python': [tag]}, type=WheelConfig)
        assert wheel.Python == [tag]

    @pytest.mark.parametrize('system', [
        'windows_x64', 'windows_arm64', 'linux_x64',
        'linux_arm64', 'darwin_x64', 'darwin_arm64',
    ])
    def test_every_supported_system(self, system):
        """The model constraints accept every supported system."""
        wheel = msgspec.convert({'System': [system]}, type=WheelConfig)
        assert wheel.System == [system]


class TestPackRepoModel:
    """The pack config of a repo."""

    def test_default(self):
        """The default config of a repo is empty, with the default restrictions and no proxy."""
        model = PackRepoModel()
        assert model.Repo == RepoConfig()
        assert model.Lookback == LookbackConfig()
        assert model.Env == EnvConfig()
        assert model.Env.Proxy == ''
        assert model.Wheel == WheelConfig()

    def test_no_python_deps_group(self):
        """The python dependencies are declared by the mod entry, not by the config."""
        assert not hasattr(PackRepoModel(), 'PythonDeps')


class TestPackRepoConfig:
    """Reading the config of a repo from the config folder of the run directory."""

    def test_read_missing_file(self, fs, run_dir):
        """A file that does not exist is created from the model, then the empty config is refused."""
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError, match='Empty Author'):
                PackRepoConfig(FILE)
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: [Errno 2] No such file or directory: '{run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml', file={run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
INFO | Write config {run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
"""
        # the created file holds the default config, the operator fills it
        assert read_config(config_file(run_dir)) == msgspec.to_builtins(PackRepoModel())
        # and the help comments of every field of the model, the comment text
        # is taken from the model so that a change of the help texts does not
        # need a change of this test
        with open(config_file(run_dir), encoding='utf-8') as f:
            text = f.read()
        help_lines = list(iter_help_line())
        assert help_lines
        for line in help_lines:
            assert f'# {line}' in text

    @pytest.mark.parametrize('empty, contents', [
        ('Empty Author', """\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Repo: AzurLaneAutoScript
  Branch: master
"""),
        ('Empty Repo name', """\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Branch: master
"""),
        ('Empty Remote', """\
Repo:
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""),
        ('Empty Branch', """\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: ''
"""),
    ])
    def test_empty_repo_value(self, fs, run_dir, empty, contents):
        """An empty Author / Repo / Remote / Branch is refused, every user of the config needs them."""
        fs.create_file(config_file(run_dir), contents=contents)
        with pytest.raises(ConfigError, match=f'{empty}.*{FILE}'):
            PackRepoConfig(FILE)

    def test_write_template(self, fs, run_dir):
        """The template of a config file is written, an up to date one is left alone."""
        file = f'{run_dir}/config/{PackRepoConfig.TEMPLATE_FILE}'
        with logger.mock_capture_writer() as capture:
            assert PackRepoConfig.write_template() is True
        assert capture.concat() == f"""\
INFO | Write config {run_dir}/config/template.yaml
"""
        # the template holds the default config and the help comments of the model
        assert read_config(file) == msgspec.to_builtins(PackRepoModel())
        with open(file, encoding='utf-8') as f:
            text = f.read()
        for line in iter_help_line():
            assert f'# {line}' in text
        # the second write finds the template up to date and leaves it alone
        assert PackRepoConfig.write_template() is False

    def test_write_template_updates(self, fs, run_dir):
        """A template that is not up to date, e.g. an edit of the operator, is replaced."""
        file = f'{run_dir}/config/{PackRepoConfig.TEMPLATE_FILE}'
        fs.create_file(file, contents='Repo:\n  Author: LmeSzinc\n')
        with logger.mock_capture_writer() as capture:
            assert PackRepoConfig.write_template() is True
        assert capture.concat() == f'INFO | Write config {run_dir}/config/template.yaml\n'
        assert read_config(file) == msgspec.to_builtins(PackRepoModel())

    def test_write_template_bad_encoding(self, fs, run_dir):
        """A template that is not valid utf-8 is replaced, the file is generated again."""
        file = f'{run_dir}/config/{PackRepoConfig.TEMPLATE_FILE}'
        fs.create_file(file, contents=b'\xff\xff\xff\xff')
        with logger.mock_capture_writer() as capture:
            assert PackRepoConfig.write_template() is True
        assert capture.concat() == f'INFO | Write config {run_dir}/config/template.yaml\n'
        assert read_config(file) == msgspec.to_builtins(PackRepoModel())

    def test_read_values(self, fs, run_dir):
        """The values of the file in the config folder are read into the model."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: dev
Lookback:
  MaxCommitCount: 5
  MaxCommitDay: 0
  MaxTagCount: 1
  MaxTagDay: 30
  LookbackBranch:
    - master
  Parent: parent-0
  AdditionalCommit:
    - 4f3a8b2c1d5e6f708192a3b4c5d6e7f8091a2b3c
""")
        config = PackRepoConfig(FILE)
        assert config.errors == []
        assert config.data.Repo.Remote == 'https://github.com/LmeSzinc/AzurLaneAutoScript'
        assert config.data.Repo.Author == 'LmeSzinc'
        assert config.data.Repo.Repo == 'AzurLaneAutoScript'
        assert config.data.Repo.Branch == 'dev'
        assert config.data.Lookback.MaxCommitCount == 5
        assert config.data.Lookback.MaxCommitDay == 0
        assert config.data.Lookback.MaxTagCount == 1
        assert config.data.Lookback.MaxTagDay == 30
        assert config.data.Lookback.LookbackBranch == ['master']
        assert config.data.Lookback.Parent == 'parent-0'
        assert config.data.Lookback.AdditionalCommit == ['4f3a8b2c1d5e6f708192a3b4c5d6e7f8091a2b3c']

    def test_stale_python_deps_is_refused(self, fs, run_dir):
        """A group of an earlier version is an unknown field, not a silent drop."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
PythonDeps:
  RequirementFiles:
    - requirements.txt
  PypiMirror: https://mirrors.aliyun.com/pypi/simple
""")
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert len(config.errors) == 1
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('PythonDeps',)
        # the dependency file and the mirrors are declared by the mod entry
        assert not hasattr(config.data, 'PythonDeps')
        with pytest.raises(ConfigError, match='PythonDeps'):
            require_valid(config)

    def test_a_typo_of_a_section_is_refused(self):
        """A typo of a top-level key is refused instead of publishing nowhere."""
        content = """\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Publishh:
  cos-main:
    Driver: cos
    Bucket: alasio-1250000000
    Region: ap-guangzhou
"""
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig.from_source(content.encode(), '.github/packconfig.yml')
        assert config.data.Publish == {}
        assert len(config.errors) == 1
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert capture.concat() == f'WARNING | Invalid pack config value: {error}, file=.github/packconfig.yml\n'
        assert error.loc == ('Publishh',)
        with pytest.raises(ConfigError, match='Publishh'):
            require_valid(config)

    def test_a_typo_of_a_lookback_key_is_refused(self, fs, run_dir):
        """A typo of a key of Lookback is refused instead of silently dropping the branches."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  LookbackBranchh:
    - dev
""")
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert config.data.Lookback.LookbackBranch == []
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('Lookback', 'LookbackBranchh')
        with pytest.raises(ConfigError, match='LookbackBranchh'):
            require_valid(config)

    def test_a_typo_of_a_repo_key_is_refused(self, fs, run_dir):
        """A typo of a key of Repo is refused instead of packing another branch."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branchh: dev
""")
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert config.data.Repo.Branch == 'master'
        error, = config.errors
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('Repo', 'Branchh')
        with pytest.raises(ConfigError, match='Branchh'):
            require_valid(config)

    def test_read_invalid_parent_rule(self, fs, run_dir):
        """A parent rule that is not one of the model values falls back to the default."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  Parent: parent-1
""")
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(FILE)
        assert len(config.errors) == 1
        # the line carries the error as the installed msgspecerror reports it: a
        # newer version adds the located value and the resolution flags to it
        error, = config.errors
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: {error}, file={run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
INFO | Write config {run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
"""
        # the fields every version of the library reports
        assert error.msg == "Invalid enum value 'parent-1' - at `$.Lookback.Parent`"
        assert error.type is ErrorType.INVALID_ENUM_VALUE
        assert error.loc == ('Lookback', 'Parent')
        assert config.data.Lookback.Parent == 'parent-all'

    @pytest.mark.parametrize('field, default', [
        ('MaxCommitCount', 0),
        ('MaxCommitDay', 90),
        ('MaxTagCount', 0),
        ('MaxTagDay', 365),
    ])
    def test_a_negative_lookback_bound_is_refused(self, fs, run_dir, field, default):
        """A negative Lookback bound falls back and require_valid() refuses it."""
        fs.create_file(config_file(run_dir), contents=f"""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  {field}: -1
""")
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert getattr(config.data.Lookback, field) == default
        with pytest.raises(ConfigError, match=field):
            require_valid(config)

    def test_read_valid_file_keeps_content(self, fs, run_dir):
        """A valid file is not written back, the comments are added only when needed."""
        content = """\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""
        fs.create_file(config_file(run_dir), contents=content)
        config = PackRepoConfig(FILE)
        assert config.errors == []
        assert config.data.Repo.Author == 'LmeSzinc'
        with open(config.file, encoding='utf-8') as f:
            assert f.read() == content

    def test_write_list_style(self, fs, run_dir):
        """A list is written back as "- item", not as "[item]"."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  MaxCommitDay: abc
  AdditionalCommit:
    - abc
    - def
""")
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert config.data.Lookback.AdditionalCommit == ['abc', 'def']
        with open(config.file, encoding='utf-8') as f:
            lines = f.read().splitlines()
        # the items are written as block style list items, whatever the indent is
        assert [line.strip() for line in lines if line.strip() in ('- abc', '- def')] == ['- abc', '- def']
        assert '[abc' not in '\n'.join(lines)
        # the written file is read back into the same list
        config = PackRepoConfig(FILE)
        assert config.errors == []
        assert config.data.Lookback.AdditionalCommit == ['abc', 'def']

    def test_write_remote_comments(self, fs, run_dir):
        """A remote of the Publish map is written with the help of its fields.

        The keys of the map are chosen by the operator, so the help of a field
        of a remote is matched through a wildcard at the depth of the key: a
        remote written back gets the comments of the fields it holds.
        """
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  MaxCommitDay: abc
Publish:
  cos-main:
    Driver: cos
    Bucket: alasio-1250000000
    Region: ap-guangzhou
  nas:
    Driver: webdav
    BaseUrl: https://nas.example/dav/pack
""")
        # the invalid lookback value forces the file to be written back
        with logger.mock_capture_writer():
            config = PackRepoConfig(FILE)
        assert len(config.errors) == 1
        with open(config.file, encoding='utf-8') as f:
            text = f.read()
        assert text[text.index('\nPublish:\n') + 1:] == '''\
Publish:
  cos-main:
    # Driver selects the variant of this entry
    Driver: cos
    # Concurrent transfers in flight to the origin of this remote, 1 to 16
    # Past 16 the queue only moves into the connection pool, the uplink is the limit
    Concurrency: 8
    # Retire grace of this remote in seconds
    # A generation the mirror no longer serves is kept for this long after the
    # generation replacing it was published, so a client that read the old
    # barrier a moment before the switch can finish its update
    # Must cover the CDN TTL plus one full client update
    # Must be positive: 0 would delete a generation a client may still be reading
    GraceSeconds: 3600
    # Environment variable prefix of the credentials of this remote
    # '' for the default prefix of the driver: ALASIO_COS for 'cos', ALASIO_123PAN_WEBDAV for 'webdav'
    # 'ALASIO_COS_BACKUP' -> ALASIO_COS_BACKUP_SECRET_ID / _SECRET_KEY
    # 'ALASIO_123PAN_WEBDAV' -> ALASIO_123PAN_WEBDAV_USERNAME / _PASSWORD
    EnvPrefix: ''
    # Read/write timeout of one request
    # A 100 MB pack on a 10 Mbit/s uplink takes about 80 s
    TimeoutSeconds: 120
    # COS bucket name with the APPID suffix, e.g. 'alasio-1250000000'
    Bucket: alasio-1250000000
    # COS region, e.g. 'ap-guangzhou'
    Region: ap-guangzhou
    # Custom origin endpoint, '' for https://{Bucket}.cos.{Region}.myqcloud.com
    # A host only, never a CDN domain: the publication lists and writes the origin
    Endpoint: ''
    # Key prefix inside the bucket, 'pack' by default
    # The object key is {Prefix}/{workspace}/{relative path}
    # '' publishes at the root of the bucket: {workspace}/{relative path}
    Prefix: pack
  nas:
    # Driver selects the variant of this entry
    Driver: webdav
    # Concurrent transfers in flight to the origin of this remote, 1 to 16
    # Past 16 the queue only moves into the connection pool, the uplink is the limit
    # For 123pan WebDAV, changing this is not recommended: the real concurrency is
    # limited by the server-side concurrency limit of the 123pan service
    Concurrency: 10
    # Retire grace of this remote in seconds
    # A generation the mirror no longer serves is kept for this long after the
    # generation replacing it was published, so a client that read the old
    # barrier a moment before the switch can finish its update
    # Must cover the CDN TTL plus one full client update
    # Must be positive: 0 would delete a generation a client may still be reading
    GraceSeconds: 3600
    # Environment variable prefix of the credentials of this remote
    # '' for the default prefix of the driver: ALASIO_COS for 'cos', ALASIO_123PAN_WEBDAV for 'webdav'
    # 'ALASIO_COS_BACKUP' -> ALASIO_COS_BACKUP_SECRET_ID / _SECRET_KEY
    # 'ALASIO_123PAN_WEBDAV' -> ALASIO_123PAN_WEBDAV_USERNAME / _PASSWORD
    EnvPrefix: ''
    # Read/write timeout of one request
    # A 100 MB pack on a 10 Mbit/s uplink takes about 80 s
    TimeoutSeconds: 120
    # URL of the collection that holds the workspaces, no trailing slash
    # The object URL is {BaseUrl}/{workspace}/{relative path}
    # The origin, never a CDN domain: the publication lists and writes the origin
    # Example: 'https://webdav.123pan.cn/webdav'
    BaseUrl: https://nas.example/dav/pack
    # Direct-link base url of the public readback channel, no trailing slash
    # Example: 'https://vip.123pan.cn/{uid}/pack'
    # Optional: '' disables CDN readback: every object is proven through the server digest
    # The publication still works without it, just slower (no readback channel)
    # Must include the uid and the extra pack/ collection below BaseUrl
    # Must be http(s) and carry no query, fragment or credentials
    DirectBaseUrl: ''
    # Concurrent direct-link readbacks in flight to the CDN, 1 to 16
    # Separate from Concurrency: the CDN is another host with its own budget
    # Only used when DirectBaseUrl enables the direct-link channel
    ReadbackConcurrency: 8
    # Read/write timeout of one direct-link readback in seconds
    # Separate from TimeoutSeconds, which covers one WebDAV request
    # Only used when DirectBaseUrl enables the direct-link channel
    ReadbackTimeoutSeconds: 30
    # Maximum bytes read back per file through the direct link; 0 disables it
    # It is only the upper bound of the readback channel, not a static split:
    # WebDAV proves the largest pending objects and CDN the smallest ones
    ReadbackMaxBytes: 1048576
'''

    def test_invalid_value_falls_back(self, fs, run_dir):
        """A value that fails the validation falls back to the default and is written back."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Lookback:
  MaxCommitDay: abc
""")
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(FILE)
        assert len(config.errors) == 1
        # the error is logged with the file name, the file is named by the caller
        error, = config.errors
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: {error}, file={run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
INFO | Write config {run_dir}/config/LmeSzinc_AzurLaneAutoScript.yaml
"""
        # the fields every version of the library reports
        assert error.msg == 'Expected `int`, got `str` - at `$.Lookback.MaxCommitDay`'
        assert error.type is ErrorType.TYPE_MISMATCH
        assert error.loc == ('Lookback', 'MaxCommitDay')
        assert error.ctx.expected == 'int'
        assert error.ctx.got == 'str'
        assert config.data.Lookback.MaxCommitDay == 90
        # the file is written back with the default value
        expected = PackRepoModel(Repo=RepoConfig(
            Remote='https://github.com/LmeSzinc/AzurLaneAutoScript',
            Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'))
        assert read_config(config.file) == msgspec.to_builtins(expected)

    def test_invalid_yaml_is_not_repaired(self, fs, run_dir):
        """A file that is not valid yaml is refused as it is, the file is not written back.

        The Type of a file is read from the raw yaml, so a file that cannot be
        parsed cannot be classified: writing the defaults of one model over it
        could destroy the values of the other server.
        """
        content = 'Lookback: [unclosed\n'
        fs.create_file(config_file(run_dir), contents=content)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError, match='not readable yaml'):
                PackRepoConfig(FILE)
        # nothing is logged and nothing is written: the operator fixes the file
        assert capture.concat() == ''
        with open(config_file(run_dir), encoding='utf-8') as f:
            assert f.read() == content

    @pytest.mark.parametrize('proxy', [
        'http://127.0.0.1:7890',
        'https://user:pass@proxy.example:8080',
        'socks5://127.0.0.1:7890',
        'socks5h://127.0.0.1:7890',
    ])
    def test_read_proxy(self, fs, run_dir, proxy):
        """A proxy url the http client can use is read as it is."""
        fs.create_file(config_file(run_dir), contents=f"""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Env:
  Proxy: {proxy}
""")
        config = PackRepoConfig(FILE)
        assert config.errors == []
        assert config.data.Env.Proxy == proxy

    @pytest.mark.parametrize('proxy', [
        '127.0.0.1:7890',
        'ftp://127.0.0.1:7890',
        'http://',
    ])
    def test_invalid_proxy(self, fs, run_dir, proxy):
        """A value the http client cannot use fails the config, the run never starts."""
        fs.create_file(config_file(run_dir), contents=f"""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Env:
  Proxy: {proxy}
""")
        with pytest.raises(ConfigError) as e:
            PackRepoConfig(FILE)
        assert str(e.value).startswith('Invalid Env.Proxy of the pack config')
        assert config_file(run_dir) in str(e.value)
        # the value of the operator is kept, the operator fixes the file
        assert read_config(config_file(run_dir))['Env']['Proxy'] == proxy

    def test_invalid_proxy_empty_host(self, fs, run_dir):
        """A proxy url without a host is refused with its own message."""
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
Env:
  Proxy: http://
""")
        with pytest.raises(ConfigError) as e:
            PackRepoConfig(FILE)
        assert str(e.value) == (
            "Invalid Env.Proxy of the pack config, the host is empty: 'http://', "
            f'file="{config_file(run_dir)}"')

    def test_config_of_each_file(self, fs, run_dir):
        """Every file has its own config, the reader is not bound to a single file."""
        other = 'LmeSzinc_StarRailCopilot.yaml'
        fs.create_file(config_file(run_dir), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
""")
        fs.create_file(config_file(run_dir, other), contents="""\
Repo:
  Remote: https://github.com/LmeSzinc/StarRailCopilot
  Author: LmeSzinc
  Repo: StarRailCopilot
  Branch: master
""")
        first = PackRepoConfig(FILE)
        second = PackRepoConfig(other)
        assert first.file == config_file(run_dir)
        assert second.file == config_file(run_dir, other)
        assert first.data.Repo.Repo == 'AzurLaneAutoScript'
        assert second.data.Repo.Repo == 'StarRailCopilot'

    def test_file_outside_config_folder(self, fs, run_dir):
        """A path that escapes the config folder is refused."""
        fs.create_file(f'{run_dir}/{FILE}', contents='Repo:\n  Author: LmeSzinc\n')
        with pytest.raises(ConfigError):
            PackRepoConfig(f'../{FILE}')

    def test_run_dir_is_a_mod(self, fs, run_dir, monkeypatch):
        """The pack server refuses to read the config of a mod directory."""
        fs.create_file(f'{run_dir}/module/config/_index/mod_entry.yaml', contents='name: m\n')
        # check_run_dir runs once per process (init_once), the bare check runs
        # the gate for the run directory of this test
        monkeypatch.setattr(model, 'check_run_dir', check_run_dir.__wrapped__)
        with pytest.raises(RunDirError):
            PackRepoConfig(FILE)


PACK_CONTENT = """\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""

GIT_CONTENT = """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/StarRailCopilot
  Author: LmeSzinc
  Repo: StarRailCopilot
  Branch: master
"""


def read_text(file):
    """
    Read a file of the fake filesystem as text.

    Args:
        file (str): Path of the file

    Returns:
        str: Content of the file
    """
    with open(file, encoding='utf-8') as f:
        return f.read()


class TestRunSteps:
    """Which steps a call runs, which it plans, which it leaves out."""

    def test_no_argument_runs_both_steps(self):
        """The plain run is the whole flow."""
        steps = RunSteps()

        assert [steps.runs(step) for step in STEPS] == [True, True]
        assert [steps.plans(step) for step in STEPS] == [False, False]
        assert [steps.skips(step) for step in STEPS] == [False, False]

    @pytest.mark.parametrize('action, runs', [
        (STEP_GENERATE, [True, False]),
        (STEP_UPLOAD, [False, True]),
    ])
    def test_an_action_runs_one_step(self, action, runs):
        """--action runs the step it names and leaves the other one out."""
        steps = RunSteps(action=action)

        assert [steps.runs(step) for step in STEPS] == runs
        assert [steps.plans(step) for step in STEPS] == [False, False]
        assert [steps.skips(step) for step in STEPS] == [not run for run in runs]

    @pytest.mark.parametrize('dry_run, plans', [
        (STEP_GENERATE, [True, False]),
        (STEP_UPLOAD, [False, True]),
    ])
    def test_a_dry_run_plans_one_step(self, dry_run, plans):
        """--dry-run plans the step it names, and runs none of them.

        There is no plan of both steps: the upload reads the workspace the disk
        holds, and a planned generation is a workspace that does not exist yet.
        """
        steps = RunSteps(dry_run=dry_run)

        assert [steps.runs(step) for step in STEPS] == [False, False]
        assert [steps.plans(step) for step in STEPS] == plans
        assert [steps.skips(step) for step in STEPS] == [not plan for plan in plans]

    def test_a_plan_names_one_step(self):
        """A plan that names no step, or both, is not a state a run can have."""
        for dry_run in ('all', 'both', 'generate,upload'):
            with pytest.raises(ValueError, match='Unknown dry run'):
                RunSteps(dry_run=dry_run)

    def test_an_action_and_a_dry_run_are_exclusive(self):
        """A call either runs a step or plans one."""
        with pytest.raises(ValueError, match='one run does one of the two'):
            RunSteps(action=STEP_GENERATE, dry_run=STEP_GENERATE)

    @pytest.mark.parametrize('field, value', [
        ('action', 'publish'),
        ('action', 'all'),
        ('dry_run', 'publish'),
        ('dry_run', 'run'),
    ])
    def test_an_unknown_value(self, field, value):
        """A value outside the steps is a mistake of the caller."""
        with pytest.raises(ValueError, match='Unknown'):
            RunSteps(**{field: value})

    def test_the_two_values_are_equal_when_they_name_the_same_work(self):
        """The CLI compares parsed values, so equality is on the two fields."""
        assert RunSteps() == RunSteps(action='', dry_run='')
        assert RunSteps(action=STEP_GENERATE) == RunSteps(action=STEP_GENERATE)
        assert RunSteps(action=STEP_GENERATE) != RunSteps(action=STEP_UPLOAD)
        assert RunSteps() != 'run'


class TestConfigType:
    """The Type field: which server owns a config file, read before any model."""

    def test_the_runtime_values_match_the_literal(self):
        """The tuple the readers accept is the Literal the models declare."""
        from typing import get_args

        assert model.CONFIG_TYPES == get_args(model.ConfigType)
        assert model.CONFIG_TYPES == (PackRepoConfig.TYPE, 'git')

    def test_the_default_model_is_a_pack_model(self):
        """A config written before the field existed reads as a pack config."""
        assert PackRepoModel().Type == 'pack'
        assert PackRepoConfig.TYPE == 'pack'

    def test_a_missing_file_has_no_type(self, fs, run_dir):
        """A file that does not exist is classified by its reader, not by the disk."""
        assert model.read_config_type(f'{run_dir}/config/none.yaml') is None

    @pytest.mark.parametrize('content, expected', [
        # a file the operator emptied, or one that holds comments only
        ('', ''),
        ('# note\n', ''),
        ('Repo:\n  Author: LmeSzinc\n', ''),
        ('Type: pack\n', 'pack'),
        ('Type: git\n', 'git'),
        ('Type: \'\'\n', ''),
        ('Type:\n', ''),
    ])
    def test_read_type(self, fs, run_dir, content, expected):
        """The Type of the raw yaml is read as it is, without a model."""
        fs.create_file(config_file(run_dir), contents=content)
        assert model.read_config_type(config_file(run_dir)) == expected

    @pytest.mark.parametrize('content, match', [
        ('Type: wheel\n', 'Unknown Type'),
        ('Type: 3\n', 'Unknown Type'),
        ('- a\n- b\n', 'not a yaml mapping'),
        ('Lookback: [unclosed\n', 'not readable yaml'),
    ])
    def test_read_type_refused(self, fs, run_dir, content, match):
        """A file that cannot be classified is reported, and is not written."""
        fs.create_file(config_file(run_dir), contents=content)
        with pytest.raises(ConfigError, match=match) as e:
            model.read_config_type(config_file(run_dir))
        assert str(config_file(run_dir)) in str(e.value)
        assert read_text(config_file(run_dir)) == content

    @pytest.mark.parametrize('type_value, expected, matches', [
        (None, 'pack', True),
        ('', 'pack', True),
        ('pack', 'pack', True),
        ('git', 'pack', False),
        ('git', 'git', True),
        ('pack', 'git', False),
        # only the git reader sees a missing Type: it is a pack config
        ('', 'git', False),
    ])
    def test_config_type_matches(self, type_value, expected, matches):
        """A file without the key belongs to the pack server, nothing else."""
        assert model.config_type_matches(type_value, expected) is matches

    def test_a_pack_config_is_read_by_the_pack_reader(self, fs, run_dir):
        """The Type of the file is its own: the reader takes it and reads the values."""
        fs.create_file(config_file(run_dir), contents=PACK_CONTENT)
        config = PackRepoConfig(FILE)
        assert config.data.Type == 'pack'
        assert config.data.Repo.Repo == 'AzurLaneAutoScript'

    def test_a_file_without_the_key_is_a_pack_config(self, fs, run_dir):
        """The pack configs written before the field existed keep running."""
        fs.create_file(config_file(run_dir), contents=PACK_CONTENT.replace('Type: pack\n', ''))
        config = PackRepoConfig(FILE)
        assert config.data.Type == 'pack'

    def test_the_pack_reader_refuses_a_git_config(self, fs, run_dir):
        """The other Type is refused before the model reads the file, and the file is not rewritten."""
        fs.create_file(config_file(run_dir), contents=GIT_CONTENT)
        with pytest.raises(ConfigError, match='declares Type "git"'):
            PackRepoConfig(FILE)
        assert read_text(config_file(run_dir)) == GIT_CONTENT

    def test_the_pack_reader_refuses_an_unknown_type(self, fs, run_dir):
        """An unknown Type names the value and the file."""
        fs.create_file(config_file(run_dir), contents='Type: wheel\n')
        with pytest.raises(ConfigError, match="Unknown Type 'wheel'"):
            PackRepoConfig(FILE)

    def test_a_broken_file_is_not_rewritten(self, fs, run_dir):
        """A file that cannot be read as yaml is reported, never repaired."""
        content = 'Type: pack\nLookback: [unclosed\n'
        fs.create_file(config_file(run_dir), contents=content)
        with pytest.raises(ConfigError, match='not readable yaml'):
            PackRepoConfig(FILE)
        assert read_text(config_file(run_dir)) == content

    def test_iter_files_is_not_here(self):
        """The reader reads one file: the entry of the run directory lists the folder."""
        assert not hasattr(PackRepoConfig, 'iter_files')
