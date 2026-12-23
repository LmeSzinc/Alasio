from typing import Dict, List, Literal, Union

import httpx2
import yaml
from msgspec import Meta, Struct, field
from typing_extensions import Annotated

from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.file.yamlfile import yaml_loads
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.ext.path.validate import validate_filename, validate_resolve_filepath
from alasio.logger import logger

# folder of the config files of a run directory, the folder of every server
CONFIG_FOLDER = 'config'

# the prefix of the template files of the config folder: template.yaml of the
# pack server, template_git.yaml of the git-over-cdn server. A template is the
# file the operator copies and fills, no template is a config itself
TEMPLATE_PREFIX = 'template'

# the value of the Type field of a config: the server that runs the file
ConfigType = Literal['pack', 'git']

# every value of ConfigType in runtime form. The readers accept a Type only when
# it is in here, and a test pins this tuple to the Literal above
CONFIG_TYPES = ('pack', 'git')

# the two steps of a run of one config, in the order a run does them: the
# workspace is generated, then its generation is published. `--action` runs one
# of them alone, `--dry-run` plans one of them alone. There is no "plan both":
# the upload reads the workspace as it is on the disk, and a generation plan is
# a generation that has not happened yet, so a plan of the two together would
# describe a state that never exists
STEP_GENERATE = 'generate'
STEP_UPLOAD = 'upload'
STEPS = (STEP_GENERATE, STEP_UPLOAD)


class RunSteps:
    """
    What one run of a config does: which step runs, or which step only plans.

    The two steps are independent on purpose: a workspace can be generated
    without publishing it, and a generation can be published by a machine that
    did not generate it (see publish.upload.GenerationRun). The plan of a step
    reads its inputs and writes nothing, the run of one writes.

    The two arguments are exclusive: `--action` runs a step for real, `--dry_run`
    only plans it, and asking for both in the same run is a mistake of the
    caller, refused here rather than interpreted. A plan names one step as well:
    the upload reads the workspace the disk holds, so a plan of an upload over a
    generation that is only planned would report a generation that does not
    exist.

    Attributes:
        action (str): '' for both steps, or the one step that runs
        dry_run (str): '' for no plan, or the one step that only plans
    """

    def __init__(self, action='', dry_run=''):
        """
        Args:
            action (str): '' for both steps, or one of STEPS. Defaults to ''
            dry_run (str): '' for no plan, or one of STEPS. Defaults to ''

        Raises:
            ValueError: If a value is unknown, or both are set
        """
        if action and action not in STEPS:
            raise ValueError(f'Unknown action "{action}", expected one of {STEPS}')
        if dry_run and dry_run not in STEPS:
            raise ValueError(f'Unknown dry run "{dry_run}", expected one of {STEPS}')
        if action and dry_run:
            raise ValueError(
                f'--action "{action}" runs a step and --dry-run "{dry_run}" plans one: '
                f'one run does one of the two')
        self.action = action
        self.dry_run = dry_run

    def __repr__(self):
        return f'<RunSteps action={self.action!r} dry_run={self.dry_run!r}>'

    def __eq__(self, other):
        if not isinstance(other, RunSteps):
            return NotImplemented
        return (self.action, self.dry_run) == (other.action, other.dry_run)

    def runs(self, step):
        """
        Whether a step does its work in this run.

        Args:
            step (str): STEP_GENERATE or STEP_UPLOAD

        Returns:
            bool: True when the step runs for real
        """
        if self.dry_run:
            return False
        return self.action in ('', step)

    def plans(self, step):
        """
        Whether a step only reports what it would do.

        Args:
            step (str): STEP_GENERATE or STEP_UPLOAD

        Returns:
            bool: True when the step plans
        """
        return self.dry_run == step

    def skips(self, step):
        """
        Whether a step is left out of this run entirely.

        Args:
            step (str): STEP_GENERATE or STEP_UPLOAD

        Returns:
            bool: True when the step neither runs nor plans
        """
        return not self.runs(step) and not self.plans(step)


# the Type field of the two config models. The text is declared once, so the
# help comments of the two templates say the same thing
ConfigTypeField = Annotated[ConfigType, Meta(extra={"help": [
    "Server that runs this repo: 'pack' or 'git'",
    "[pack] packrepo / packdep / wheel / latest.pack, the pack server",
    "[git] latest.json / manifest.json / {old}.zip, the git-over-cdn server",
    "A file without this key is a pack config, the git server requires the key",
]})]

# The Python versions and systems the Wheel filter accepts, from the tags of
# the compile: CPython 3.8 to 3.15, the free-threaded builds from 3.13, and
# the six forks of alasio.deploy_dev.compile.markers
WheelPython = Literal[
    'cp38', 'cp39', 'cp310', 'cp311', 'cp312', 'cp313', 'cp314', 'cp315',
    'cp313t', 'cp314t', 'cp315t',
]
WheelSystem = Literal[
    'windows_x64', 'windows_arm64', 'linux_x64',
    'linux_arm64', 'darwin_x64', 'darwin_arm64',
]


class ConfigError(Exception):
    """
    Raised when a config file, a credential or a remote setting is not usable.

    Every check of the configuration raises this one error, so a caller tells
    "a value the operator has to edit" from every other failure by its type:
    an unknown key, an empty required field, a malformed proxy, a remote the
    driver cannot serve, a credential the environment does not hold, a bucket
    that does not exist. A run stops at the first one instead of retrying,
    because another attempt cannot change a value of a file.

    The message names the field and the file, never a credential.
    """


def require_valid(config):
    """
    Refuse a config file that the reader could not validate.

    YamlConfig falls back to the default of a field that fails the validation,
    which is what the generator can live with (a broken Lookback value still
    generates the packs it can) but not what a run of the config can: a typo in
    Publish would drop a remote, publish nowhere, and report success. The errors
    of the file are read here, so the run refuses it.

    Args:
        config (YamlConfig): The config of a repo, its data is read here

    Raises:
        ConfigError: If any value of the file failed the validation
    """
    # the errors are filled by the read of the data, see YamlConfig.data
    _ = config.data
    errors = [error for error in config.errors if not isinstance(error, FileNotFoundError)]
    if errors:
        reasons = '; '.join(str(error) for error in errors)
        raise ConfigError(f'Cannot read "{config.file}": {reasons}')


def require_formatted(config):
    """
    Refuse a config whose source is not the formatted output of its model.

    A deploy config is kept in the repository as the formatted output of its
    model: every field with its value and the help comments of every field. A
    model that adds a field or changes the help of a field makes a config
    written by an earlier version differ; the CI entry refuses such a file
    before any step, so the file is updated and committed instead of drifting
    silently from the model.

    The comparison ignores the newline style of the source: a checkout with
    CRLF line endings holds the same text as the LF text the model writes.
    Update a file with ``python -m alasio.deploy_dev.example.update <file>``
    or call update_config() of the same module from a config generator.

    Args:
        config (YamlConfig): Config read from source, see YamlConfig.from_source

    Raises:
        ConfigError: If the config was not read from source, or its source
            differs from the formatted text of the current model
    """
    source = config.source
    if source is None:
        raise ConfigError(
            f'Cannot check the format of "{config.file}": the config was not read from source')
    if isinstance(source, str):
        old = source
    else:
        try:
            old = source.decode('utf-8')
        except UnicodeDecodeError:
            old = None
    if old is not None and old.replace('\r\n', '\n').replace('\r', '\n') == config.formatted_text():
        return
    raise ConfigError(
        f'Config "{config.file}" is not the formatted output of the current model: '
        f'run "python -m alasio.deploy_dev.example.update {config.file}" to update it, '
        f'then commit the change')


def read_config_type_source(source, source_name='<config>'):
    """
    Read the Type of a config from raw yaml bytes, and nothing else.

    Args:
        source (bytes): Raw yaml content
        source_name (str): Name of the config used in error messages. Defaults
            to '<config>'

    Returns:
        str: 'pack' or 'git' for a config that declares one, '' for a config
            that holds no Type key

    Raises:
        ConfigError: If the content is not a readable yaml mapping, or declares
            a Type that is not one of CONFIG_TYPES
    """
    try:
        content = yaml_loads(source)
    except yaml.YAMLError as e:
        raise ConfigError(
            f'Cannot read the Type of "{source_name}", the file is not readable yaml: {e}') from None
    if content is None:
        # an empty file, or one that holds comments only
        return ''
    if not isinstance(content, dict):
        raise ConfigError(
            f'Cannot read the Type of "{source_name}", the file is not a yaml mapping')
    value = content.get('Type')
    if value is None or value == '':
        return ''
    if value not in CONFIG_TYPES:
        raise ConfigError(
            f'Unknown Type {value!r} in "{source_name}", '
            f'expected one of {", ".join(CONFIG_TYPES)}')
    return value


def read_config_type(file):
    """
    Read the Type of a config file, from the raw yaml and nothing else.

    YamlConfig writes a file back with the defaults of its model when the file
    is missing, unreadable, or holds a value the model refuses. The two config
    models share Repo, Lookback and Publish, so a file read with the model of
    the other server is rewritten with the values of that server. The Type is
    therefore read here, before any model sees the file, and a file that cannot
    be classified is reported instead of being repaired.

    Args:
        file (str): Absolute path of the yaml file

    Returns:
        str | None: 'pack' or 'git' for a file that declares one, '' for a file
            that holds no Type key, e.g. a pack config written before the field
            existed, and None for a file that does not exist yet: the reader
            creates it from its own model, and the new file carries the Type of
            that model

    Raises:
        ConfigError: If the file is not a readable yaml mapping, or declares a
            Type that is not one of CONFIG_TYPES
    """
    try:
        data = atomic_read_bytes(file)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConfigError(f'Cannot read the Type of "{file}": {e}') from None
    return read_config_type_source(data, file)


def _check_config_type_value(type_value, expected, file):
    """
    Refuse a config Type that does not belong to the expected server.

    Args:
        type_value (str): The Type of the file, '' when missing
        expected (str): 'pack' or 'git', the TYPE of the reader
        file (str): Name of the config, for the message

    Raises:
        ConfigError: If the config belongs to the other Type
    """
    if config_type_matches(type_value, expected):
        return
    if not type_value:
        # only the git reader gets here: a missing Type is a pack config
        raise ConfigError(
            f'The config holds no Type, a "{expected}" config declares it, '
            f'add "Type: {expected}" to the file, file="{file}"')
    raise ConfigError(
        f'The config declares Type "{type_value}", this server reads '
        f'"{expected}" configs only, file="{file}"')


def config_type_matches(type_value, expected):
    """
    Whether a config of this Type is read by the reader of the expected server.

    A file without the key is a pack config: the pack configs written before
    the field existed must keep running. The git server is new, its configs are
    new files too, so it requires the key to be declared.

    Args:
        type_value (str | None): The Type of the file, see read_config_type
        expected (str): 'pack' or 'git', the TYPE of the reader

    Returns:
        bool: True if the file belongs to the expected server
    """
    return (type_value or 'pack') == expected


def check_config_type(file, expected):
    """
    Refuse a config file that belongs to the other server, before the model
    reads it.

    The check runs before the first read of YamlConfig.data: a file of the
    other server that the wrong model reads would be written back with the
    defaults of that model, losing the values of the file.

    Args:
        file (str): Absolute path of the yaml file
        expected (str): 'pack' or 'git', the TYPE of the reader

    Raises:
        ConfigError: If the file declares the other Type; the file is not
            written in that case
    """
    type_value = read_config_type(file)
    if type_value is None:
        # the file does not exist, the reader creates it from its own model and
        # the created file carries the Type of that model
        return
    _check_config_type_value(type_value, expected, file)


def check_config_type_source(source, expected, source_name='<config>'):
    """
    Refuse config bytes that belong to the other server.

    Args:
        source (bytes): Raw yaml content
        expected (str): 'pack' or 'git', the TYPE of the reader
        source_name (str): Name of the config in error messages. Defaults to
            '<config>'

    Raises:
        ConfigError: If the content declares the other Type or cannot be read
    """
    type_value = read_config_type_source(source, source_name)
    _check_config_type_value(type_value, expected, source_name)


class RepoConfig(Struct, forbid_unknown_fields=True):
    """
    Clone repo to repo/{config file name}
    set git remote "origin" to {Remote}
    """
    Remote: Annotated[str, Meta(extra={"help": [
        "Remote url, example: 'https://github.com/LmeSzinc/AzurLaneAutoScript'",
    ]})] = ""
    Author: Annotated[str, Meta(extra={"help": [
        "Example: LmeSzinc",
    ]})] = ""
    Repo: Annotated[str, Meta(extra={"help": [
        "Example: AzurLaneAutoScript",
    ]})] = ""
    Branch: Annotated[str, Meta(extra={"help": [
        "Example: master",
    ]})] = "master"


class LookbackConfig(Struct, forbid_unknown_fields=True):
    """
    Generate update packs from lookback commits to latest commit.
    The strictest restriction below will be followed
    """
    MaxCommitCount: Annotated[int, Meta(ge=0, extra={"help": [
        "Lookback commits with maximum count, 0 for no limit, example: 0",
    ]})] = 0
    MaxCommitDay: Annotated[int, Meta(ge=0, extra={"help": [
        "Lookback commits before X days at maximum, 0 for no limit, example: 90",
    ]})] = 90
    MaxTagCount: Annotated[int, Meta(ge=0, extra={"help": [
        "Lookback tags with maximum count, 0 for no limit, example: 0",
    ]})] = 0
    MaxTagDay: Annotated[int, Meta(ge=0, extra={"help": [
        "Lookback tags before X days at maximum, 0 for no limit, example: 365",
    ]})] = 365
    Parent: Annotated[Literal['parent-0', 'parent-all'], Meta(extra={"help": [
        "Rule of the parent lookup of the commits to lookback",
        "[parent-all] Walk every parent of every commit, the versions of a branch",
        "merged into the branch are lookback versions too, use it for a branch",
        "that receives the merges of the released branches, e.g. dev",
        "[parent-0] Walk the first parent of every commit only, the versions of the",
        "merged branches are not lookback versions, use it for a main branch that",
        "only receives the merges of the feature branches, e.g. master",
        "[In most cases] parent-all",
    ]})] = 'parent-all'
    LookbackBranch: Annotated[List[str], Meta(extra={"help": [
        "Branches to lookback, in addition to the branch of RepoConfig",
        "The head of RepoConfig.Branch is the latest version, the only latest one.",
        "The version of every branch listed here is an ordinary lookback version",
        "Their history is walked as a whole, so the versions of a branch merged",
        "into another one are lookback versions too",
        "Example: ['master', 'dev', 'bug_fix']",
    ]})] = field(default_factory=list)
    AdditionalCommit: Annotated[List[str], Meta(extra={"help": [
        "List of additional commits to lookback, ignoring lookback restrictions",
    ]})] = field(default_factory=list)
    StopCommit: Annotated[str, Meta(extra={"help": [
        "Oldest commit to lookback, '' for no limit, example: '6a1f2e0', or full commit sha1",
        "Every commit older than it is not a lookback version, on any branch. The commit itself is kept.",
        "It applies to the commits of the branches and of the tags alike,",
        "so a tag pointing at an older commit is dropped too.",
    ]})] = ""


class EnvConfig(Struct, forbid_unknown_fields=True):
    """
    The environment of the machine the pack server runs on
    """
    Proxy: Annotated[str, Meta(extra={"help": [
        "Proxy of the index pages and wheels the server downloads, '' for a direct connection",
        "Example: 'http://127.0.0.1:7890', 'socks5://127.0.0.1:7890'",
        "The wheels are downloaded from the index the pin declares (PyPI, py38deps, ...),",
        "never from the mirror a client installs from: the mirror is generated by the pack",
        "server itself, so it cannot be the source of the server (chicken and egg).",
        "Set the proxy when the indexes are not reachable from this machine.",
    ]})] = ""


class WheelConfig(Struct, forbid_unknown_fields=True):
    """
    The wheels of the provided pins the pack server downloads and publishes

    An empty list leaves that dimension unrestricted: both lists empty downloads
    every wheel of a version, the default of the pack server.
    """
    Python: Annotated[List[WheelPython], Meta(extra={"help": [
        "Python versions of the wheels to download, [] for every version",
        "Supported: 'cp38' to 'cp315' and the free-threaded 'cp313t' to 'cp315t'",
        "Example: ['cp38', 'cp39', 'cp314', 'cp314t']",
        "A wheel of a pure python package is downloaded for every Python version",
    ]})] = field(default_factory=list)
    System: Annotated[List[WheelSystem], Meta(extra={"help": [
        "Systems of the wheels to download, [] for every system",
        "Supported: windows_x64, windows_arm64, linux_x64, linux_arm64, darwin_x64, darwin_arm64",
        "Example: ['windows_x64', 'linux_x64']",
        "A pure python wheel is downloaded for every system",
    ]})] = field(default_factory=list)


class RemoteBase(Struct, forbid_unknown_fields=True):
    """
    The publish settings every remote has, whatever its driver
    """
    Concurrency: Annotated[int, Meta(ge=1, le=16, extra={"help": [
        "Concurrent transfers in flight to the origin of this remote, 1 to 16",
        "Past 16 the queue only moves into the connection pool, the uplink is the limit",
    ]})] = 8
    GraceSeconds: Annotated[int, Meta(ge=1, extra={"help": [
        "Retire grace of this remote in seconds",
        "A generation the mirror no longer serves is kept for this long after the",
        "generation replacing it was published, so a client that read the old",
        "barrier a moment before the switch can finish its update",
        "Must cover the CDN TTL plus one full client update",
        "Must be positive: 0 would delete a generation a client may still be reading",
    ]})] = 3600
    EnvPrefix: Annotated[str, Meta(extra={"help": [
        "Environment variable prefix of the credentials of this remote",
        "'' for the default prefix of the driver: ALASIO_COS for 'cos', ALASIO_123PAN_WEBDAV for 'webdav'",
        "'ALASIO_COS_BACKUP' -> ALASIO_COS_BACKUP_SECRET_ID / _SECRET_KEY",
        "'ALASIO_123PAN_WEBDAV' -> ALASIO_123PAN_WEBDAV_USERNAME / _PASSWORD",
    ]})] = ""
    TimeoutSeconds: Annotated[int, Meta(ge=1, extra={"help": [
        "Read/write timeout of one request",
        "A 100 MB pack on a 10 Mbit/s uplink takes about 80 s",
    ]})] = 120


class CosRemote(RemoteBase, tag='cos', tag_field='Driver'):
    """
    A Tencent COS bucket; the Driver key of the file reads 'cos'
    """
    Bucket: Annotated[str, Meta(extra={"help": [
        "COS bucket name with the APPID suffix, e.g. 'alasio-1250000000'",
    ]})] = ""
    Region: Annotated[str, Meta(extra={"help": [
        "COS region, e.g. 'ap-guangzhou'",
    ]})] = ""
    Endpoint: Annotated[str, Meta(extra={"help": [
        "Custom origin endpoint, '' for https://{Bucket}.cos.{Region}.myqcloud.com",
        "A host only, never a CDN domain: the publication lists and writes the origin",
    ]})] = ""
    Prefix: Annotated[str, Meta(extra={"help": [
        "Key prefix inside the bucket, 'pack' by default",
        "The object key is {Prefix}/{workspace}/{relative path}",
        "'' publishes at the root of the bucket: {workspace}/{relative path}",
    ]})] = "pack"


class WebDavRemote(RemoteBase, tag='webdav', tag_field='Driver'):
    """
    A 123pan WebDAV collection; the Driver key of the file reads 'webdav'

    The credentials are USERNAME / PASSWORD under EnvPrefix (default
    ALASIO_123PAN_WEBDAV). DirectBaseUrl enables the public direct-link channel of
    the skip proof; it is optional: '' keeps every proof on the WebDAV digest
    (slower, the publication still works).

    Concurrency defaults to 10, above the sum of the get (5), upload (2) and
    mkcol (2) operation limits of the WebDAV channel: the proofs, uploads and
    MKCOLs of a publication do not queue on the channel-wide limiter itself.
    """
    Concurrency: Annotated[int, Meta(ge=1, le=16, extra={"help": [
        "Concurrent transfers in flight to the origin of this remote, 1 to 16",
        "Past 16 the queue only moves into the connection pool, the uplink is the limit",
        "For 123pan WebDAV, changing this is not recommended: the real concurrency is",
        "limited by the server-side concurrency limit of the 123pan service",
    ]})] = 10
    BaseUrl: Annotated[str, Meta(extra={"help": [
        "URL of the collection that holds the workspaces, no trailing slash",
        "The object URL is {BaseUrl}/{workspace}/{relative path}",
        "The origin, never a CDN domain: the publication lists and writes the origin",
        "Example: 'https://webdav.123pan.cn/webdav'",
    ]})] = ""
    DirectBaseUrl: Annotated[str, Meta(extra={"help": [
        "Direct-link base url of the public readback channel, no trailing slash",
        "Example: 'https://vip.123pan.cn/{uid}/pack'",
        "Optional: '' disables CDN readback: every object is proven through the server digest",
        "The publication still works without it, just slower (no readback channel)",
        "Must include the uid and the extra pack/ collection below BaseUrl",
        "Must be http(s) and carry no query, fragment or credentials",
    ]})] = ""
    ReadbackConcurrency: Annotated[int, Meta(ge=1, le=16, extra={"help": [
        "Concurrent direct-link readbacks in flight to the CDN, 1 to 16",
        "Separate from Concurrency: the CDN is another host with its own budget",
        "Only used when DirectBaseUrl enables the direct-link channel",
    ]})] = 8
    ReadbackTimeoutSeconds: Annotated[int, Meta(ge=1, extra={"help": [
        "Read/write timeout of one direct-link readback in seconds",
        "Separate from TimeoutSeconds, which covers one WebDAV request",
        "Only used when DirectBaseUrl enables the direct-link channel",
    ]})] = 30
    ReadbackMaxBytes: Annotated[int, Meta(ge=0, extra={"help": [
        "Maximum bytes read back per file through the direct link; 0 disables it",
        "It is only the upper bound of the readback channel, not a static split:",
        "WebDAV proves the largest pending objects and CDN the smallest ones",
    ]})] = 1 << 20


# the discriminant is the Driver key: msgspec picks the variant from it and
# writes it back, so the file keeps saying which driver a remote is
RemoteConfig = Union[CosRemote, WebDavRemote]


class PackRepoModel(Struct, forbid_unknown_fields=True):
    """
    1. Workspace is always `pack/{Author}_{Repo}_{Branch}`
    2. Generate full packs and update packs for repo
      - [2.1] Generate full packs to: {workspace}/packrepo/{commit}/full.pack
        only latest commit will have full pack
      - [2.2] Generate update packs to: {workspace}/packrepo/{commit}/update_{old}.pack
        update packs will update from lookback commit to latest commit
    3. Download pypi dep index page https://.../{dep_name}/
      to {workspace}/.wheel_cache/{dep_name}/{dep_version}/index.html
    4. Download wheels to: {workspace}/.wheel_cache/{dep_name}/{dep_version}/*.whl
      If wheels already exists, validate sha256 from {dep_name}/{dep_version}/index.html
      {dep_name}/{dep_version} comes from:
      - [4.1] deps that declared in `ModEntry.requirements_file` and its name hits `ModEntry.pack_deps`
        from both latest commit and lookback commits
      - [4.2] deps that declared in `ModEntry.requirements_file` and its source hits
        `ModEntry.provide_wheel`
        from latest commit only
    5. Sync wheels from [4.2] to {workspace}/wheel/{dep_name}/{dep_version}/*.whl
    6. Generate full packs and update packs for deps that declared in `ModEntry.provide_wheel`
      - [6.1] Generate full packs to: {workspace}/packdep/{dep_name}/{dep_version}/full.pack
        only the deps defined in latest commit will have full pack
      - [6.2] Generate update packs to: {workspace}/packdep/{dep_name}/{dep_version}/update_{old}.pack
        update packs will update from old version to latest version
    7. Generate latest info to: {workspace}/packrepo/latest.pack
      content is {new} version and the sha1 checksum of latest full pack
      Replacing `latest.pack` indicates repo version switch

    The index pages and the wheels of the steps above are downloaded from the
    index a pin declares, never from a mirror of the client: the mirror is the
    output of the server, so the server downloading from it would be a chicken
    and egg problem. The machine of the server reaches the indexes itself, or
    through `Env.Proxy` when it cannot.

    Every section refuses a key it does not declare: a typo of a key is an
    error in `errors` instead of a silent fallback to the default, so a run
    refuses the file rather than generating on a value nobody wrote.
    """
    Type: ConfigTypeField = 'pack'
    Repo: RepoConfig = field(default_factory=RepoConfig)
    Lookback: LookbackConfig = field(default_factory=LookbackConfig)
    Env: EnvConfig = field(default_factory=EnvConfig)
    Wheel: WheelConfig = field(default_factory=WheelConfig)
    Publish: Annotated[Dict[str, RemoteConfig], Meta(extra={"help": [
        "Static hosts to publish this repo to, keyed by a name of your choice",
        "Each key creates one independent mirror with its own settings",
        "An empty map publishes nowhere, the run of the repo only generates packs",
        "Driver picks the fields the remote has: 'cos' or 'webdav'",
        "Credentials are read from the environment, never written here",
        "Example:",
        "  Publish:",
        "    tencent-cos:",
        "      Driver: 'cos'",
        "      Bucket: 'alasio-1250000000'",
        "      Region: 'ap-guangzhou'",
        "      Prefix: 'pack'",
        "      EnvPrefix: 'ALASIO_COS'",
        "    123pan-webdav:",
        "      Driver: 'webdav'",
        "      BaseUrl: 'https://webdav.123pan.cn/webdav'",
        "      DirectBaseUrl: 'https://vip.123pan.cn/{uid}/pack'",
        "      ReadbackConcurrency: 8",
        "      ReadbackTimeoutSeconds: 30",
        "      ReadbackMaxBytes: 1048576",
        "      EnvPrefix: 'ALASIO_123PAN_WEBDAV'",
        "      123pan credentials are read from ALASIO_123PAN_WEBDAV_USERNAME / ALASIO_123PAN_WEBDAV_PASSWORD",
    ]})] = field(default_factory=dict)

    @property
    def workspace_name(self):
        """
        Name of the workspace of this repo: {Author}_{Repo}_{Branch}

        Every step of the flow writes under ``pack/{workspace_name}``, and the
        publication mirrors that folder, so the name must be a single path
        component: a Branch like 'feature/x' would nest the folder of this repo
        inside the folder of another config, and the cleanup of the stale
        folders of that config could remove the packs of this one.

        Returns:
            str: E.g. 'LmeSzinc_AzurLaneAutoScript_master'

        Raises:
            ConfigError: If the name is not a single safe path component
        """
        name = f'{self.Repo.Author}_{self.Repo.Repo}_{self.Repo.Branch}'
        try:
            validate_filename(name)
        except ValueError as e:
            raise ConfigError(f'Invalid workspace name "{name}": {e}') from None
        return name


class PackRepoConfig(YamlConfig):
    """
    Config of a repo to pack, read from the config folder of the run directory

    The config files live in ``{run directory}/config``, the run directory is
    ``env.PROJECT_ROOT`` and must be a directory of its own, see
    :func:`alasio.deploy_dev.pack_server.gate.check_run_dir`.

    The yaml file is validated with PackRepoModel, a value that fails the
    validation falls back to its default and is collected in ``errors``. A
    file that does not exist is created from the model with the help comments,
    an invalid file is written back with them, see YamlConfig.

    config/template.yaml is the template of a config file, written on the
    start of the pack server, see write_template. It is not a config itself
    and is not run by the server. The reader reads one file: the entry of the
    run directory lists the config folder and names the file to read.

    Author, Repo, Remote and Branch must not be empty: every user of the
    config needs them, so the check lives here and the users do not check
    them again. A config with an empty one raises ConfigError, the created or
    repaired file stays on the disk for the operator to fill. The proxy of the
    Env group is checked the same way: a value the http client cannot use would
    fail every download of the run, long after the clone. The bounds of the
    numeric fields of the Publish group (a grace or a timeout below one second)
    are declared on the fields themselves, so the reader refuses such a value
    like any other value the model cannot hold, and require_valid() reports it
    to the caller that must not run on a repaired value.

    Args:
        file (str): Name of the yaml file in the config folder, e.g.
            'LmeSzinc_AzurLaneAutoScript.yaml'

    Usage:
        config = PackRepoConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
        config.data.Repo.Remote
        config.data.Lookback.MaxCommitDay
        config.data.Publish['tencent-cos']
    """

    # folder of the config files, relative to the run directory
    CONFIG_FOLDER = CONFIG_FOLDER

    # the Type the reader owns: a config file that declares the other one is
    # refused before the model reads it, see check_config_type
    TYPE = 'pack'

    # template of a config file, written on the start of the pack server
    TEMPLATE_FILE = 'template.yaml'

    def __init__(self, file):
        check_run_dir()
        folder = env.PROJECT_ROOT.joinpath(self.CONFIG_FOLDER)
        try:
            file = validate_resolve_filepath(folder, file)
        except ValueError as e:
            raise ConfigError(f'Invalid config file name: {e}') from None
        super().__init__(file, model=PackRepoModel)
        # before the first read of the data: the model would write the file
        # back with its defaults, and this file may be the config of the other
        # server, which shares Repo / Lookback / Publish with this one
        check_config_type(self.file, self.TYPE)
        self._check_repo()
        self._check_env()

    @classmethod
    def from_source(cls, source, source_name='<config>'):
        """
        Read a pack config from raw yaml bytes, without touching a local file.

        The config of the CI entry comes from a git blob, so it has no path on
        the local working tree. The model, the Type check and the required
        field checks are the same as the file reader, but the content is never
        written back and no run directory is consulted.

        Args:
            source (bytes): Raw yaml content
            source_name (str): Name of the config in messages, e.g. the path in
                the repository. Defaults to '<config>'

        Returns:
            PackRepoConfig: The reader of the config

        Raises:
            ConfigError: If the Type, Author, Repo, Remote, Branch or Env.Proxy
                is not usable
        """
        # before the first read of the data: the model would write the file
        # back with its defaults, and this content may be the config of the
        # other server, which shares Repo / Lookback / Publish with this one
        check_config_type_source(source, cls.TYPE, source_name)
        config = super().from_source(source, PackRepoModel, source_name)
        config._check_repo()
        config._check_env()
        return config

    @classmethod
    def write_template(cls):
        """
        Ensure config/template.yaml, the config of an empty repo, is up to date

        The template is built from PackRepoModel directly and written by
        YamlConfig, the file on the disk is not read: a missing or edited
        template is replaced with the generated text, an up to date one is
        left alone, see YamlConfig.write. The operator copies the template
        to a config file, e.g. LmeSzinc_AzurLaneAutoScript_master.yaml, and
        fills the values; the template itself is not a config and is not run
        by the pack server.

        Returns:
            bool: True if the file was written, False if it is up to date
        """
        file = env.PROJECT_ROOT.joinpath(cls.CONFIG_FOLDER).joinpath(cls.TEMPLATE_FILE)
        return YamlConfig(file, model=PackRepoModel).write(template=True)

    def _invalid_values(self):
        """
        The values of the file the reader refused, for the message of a check

        YamlConfig falls back to the default of a value that fails the
        validation, and a value of a struct resets the whole model: the empty
        field checks below would then report a missing Author while the real
        cause is a typo of the file. The causes are appended to that message.

        Returns:
            str: ', the file holds invalid values: ...', '' when the file has none
        """
        reasons = [str(error) for error in self.errors if not isinstance(error, FileNotFoundError)]
        if not reasons:
            return ''
        return ', the file holds invalid values: ' + '; '.join(reasons)

    def _check_repo(self):
        """
        Check the fields of the repo that every user of the config needs

        An empty one cannot be worked around: the folder of the repo cannot
        be named, the remote cannot be cloned, the branch cannot be fetched.
        The yaml file is the only source of an empty value, so the check
        lives in the reader and the users of the config do not check again.

        Raises:
            ConfigError: If Author, Repo, Remote or Branch is empty
        """
        repo = self.data.Repo
        if not repo.Author:
            raise ConfigError(
                f'Empty Author in the pack config, cannot name the folder of the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Repo:
            raise ConfigError(
                f'Empty Repo name in the pack config, cannot name the folder of the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Remote:
            raise ConfigError(
                f'Empty Remote in the pack config, cannot clone the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Branch:
            raise ConfigError(
                f'Empty Branch in the pack config, cannot know what to fetch, '
                f'file="{self.file}"{self._invalid_values()}')

    def _check_env(self):
        """
        Check the Env group: the proxy of the downloads must be usable

        The downloads are the only way the wheels reach the workspace, and the
        proxy is the only way a blocked machine reaches the indexes, so a value
        the http client cannot use fails every fetch of the run: the run is
        failed here, before the clone and the lookback, instead of failing
        every request of the first step that fetches.

        Raises:
            ConfigError: If Env.Proxy is not a proxy url the http client can use
        """
        proxy = self.data.Env.Proxy
        if not proxy:
            return
        try:
            url = httpx2.Proxy(proxy).url
        except ValueError as e:
            raise ConfigError(
                f'Invalid Env.Proxy of the pack config, expected a proxy url like '
                f'"http://127.0.0.1:7890": {e}, file="{self.file}"') from None
        if not url.host:
            raise ConfigError(
                f'Invalid Env.Proxy of the pack config, the host is empty: {proxy!r}, '
                f'file="{self.file}"')

    def _log_errors(self, errors):
        """
        Log each error or exception as a warning

        Unlike YamlConfig the file is named, so the repo with the broken
        config can be found back among the configs of the other repos.

        Args:
            errors (list[ErrorInfo | Exception]): Errors to log
        """
        for error in errors:
            logger.warning(f'Invalid pack config value: {error}, file={self.file}')
