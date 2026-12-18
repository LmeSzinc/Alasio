"""
The config of one repo of the git-over-cdn server.

The config reuses the shapes of the pack server that the two servers share: the
repo to clone (RepoConfig), the window of versions to generate (LookbackConfig),
and the remotes to publish to (RemoteConfig, including GraceSeconds). What is
not shared is left out on purpose:

- there is no Env group: the server downloads nothing, every byte of an
  artifact comes from the clone of the repo;
- there is no output group, and no count of the folders the disk keeps: the
  local side follows the pack server and keeps the current generation only,
  the previous generation lives on the remote for GraceSeconds.

The config file lives in ``{run directory}/config`` and is named after the repo,
e.g. ``LmeSzinc_AzurLaneAutoScript_master.yaml``. It is read with
GitOverCdnModel: a missing file is created from the model with the help
comments, an invalid value falls back to its default and is reported through
``errors``. Author, Repo, Remote and Branch must not be empty, every user of the
config needs them, so the reader refuses an empty one and the server does not
check them again.

Usage:
    from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig

    config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
    config.data.Repo.Remote
    config.data.Publish['tencent-cos'].GraceSeconds
"""

from typing import Dict

from msgspec import Meta, Struct, field
from typing_extensions import Annotated

from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.deploy_dev.pack_server.model import (
    CONFIG_FOLDER, ConfigError, ConfigTypeField, LookbackConfig, RemoteConfig, RepoConfig, check_config_type,
    check_config_type_source
)
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.path.validate import validate_filename, validate_resolve_filepath
from alasio.logger import logger


class GitOverCdnModel(Struct, forbid_unknown_fields=True):
    """
    Config of one repo of the git-over-cdn server.

    The fields are the ones of PackRepoModel that matter here: the repo, the
    lookback window, and the remotes. The remotes are the same RemoteConfig
    union, so Driver / Bucket / Region / Prefix / GraceSeconds / Concurrency /
    TimeoutSeconds / ReadbackConcurrency / ReadbackTimeoutSeconds mean what they mean
    on the pack server, and the credentials are read from the environment,
    never written here.

    An empty Publish map publishes nowhere: the run only generates the local
    workspace, and another machine publishes it, the same as --no-publish.

    Every section refuses a key it does not declare: a typo of a key is an
    error in `errors` instead of a silent fallback to the default, so a run
    refuses the file rather than generating on a value nobody wrote.
    """
    Type: ConfigTypeField = 'git'
    Repo: RepoConfig = field(default_factory=RepoConfig)
    Lookback: LookbackConfig = field(default_factory=LookbackConfig)
    Publish: Annotated[Dict[str, RemoteConfig], Meta(extra={"help": [
        "Static hosts to publish this repo to, keyed by a name of your choice",
        "Each key creates one independent mirror with its own settings",
        "An empty map publishes nowhere, the run of the repo only generates the workspace",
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
    ]})] = field(default_factory=dict)

    @property
    def workspace_name(self):
        """
        Name of the workspace of this repo: {Author}_{Repo}_{Branch}

        Every step writes under ``pack/{workspace_name}``, and the publication
        mirrors that folder, so the name must be a single path component: a
        Branch like 'feature/x' would nest the folder of this repo inside the
        folder of another config, and the cleanup of that config could remove
        the artifacts of this one.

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


class GitOverCdnConfig(YamlConfig):
    """
    Config of a repo to publish, read from the config folder of the run directory

    The config files live in ``{run directory}/config``, the run directory is
    ``env.PROJECT_ROOT`` and must be a directory of its own, see
    :func:`alasio.deploy_dev.pack_server.gate.check_run_dir`.

    The yaml file is validated with GitOverCdnModel, a value that fails the
    validation falls back to its default and is collected in ``errors``. A file
    that does not exist is created from the model with the help comments, an
    invalid file is written back with them, see YamlConfig.

    config/template_git.yaml is the template of a config file, written on the
    start of the server, see write_template. It is not a config itself and is
    not run, and the pack server writes template.yaml next to it without either
    one overwriting the other. A config file declares ``Type: git``: the file
    that does not is a pack config, and the pack server reads it, see
    check_config_type.

    The reader reads one file: the entry of the run directory lists the config
    folder, reads the Type of each file, and names the ones this reader gets.

    Author, Repo, Remote and Branch must not be empty: every user of the config
    needs them, so the check lives here and the users do not check them again.
    A config with an empty one raises ConfigError, the created or repaired file
    stays on the disk for the operator to fill. A key the model does not
    declare, e.g. a typo or a group of an earlier version like Output, is
    recorded in ``errors`` like any other value the model refuses, and
    require_valid() refuses the file.

    Usage:
        config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
        config.data.Repo.Remote
        config.data.Lookback.MaxCommitDay
        config.data.Publish['tencent-cos']
    """

    # folder of the config files, relative to the run directory
    CONFIG_FOLDER = CONFIG_FOLDER

    # the Type the reader owns: a config file that does not declare it is
    # refused before the model reads it, see check_config_type
    TYPE = 'git'

    # template of a config file, written on the start of the server. The pack
    # server writes template.yaml, the two never overwrite each other
    TEMPLATE_FILE = 'template_git.yaml'

    def __init__(self, file):
        """
        Args:
            file (str): Name of the yaml file in the config folder, e.g.
                'LmeSzinc_AzurLaneAutoScript_master.yaml'

        Raises:
            ConfigError: If the file name is not usable, the file declares
                another Type, or Author, Repo, Remote or Branch is empty
        """
        check_run_dir()
        folder = env.PROJECT_ROOT.joinpath(self.CONFIG_FOLDER)
        try:
            file = validate_resolve_filepath(folder, file)
        except ValueError as e:
            raise ConfigError(f'Invalid config file name: {e}') from None
        super().__init__(file, model=GitOverCdnModel)
        # before the first read of the data: the model would write the file
        # back with its defaults, and a pack config read here would lose Env
        # and the values the two models do not share
        check_config_type(self.file, self.TYPE)
        self._check_repo()

    @classmethod
    def from_source(cls, source, source_name='<config>'):
        """
        Read a git-over-cdn config from raw yaml bytes, without touching a file.

        Args:
            source (bytes): Raw yaml content
            source_name (str): Name of the config in messages, e.g. the path in
                the repository. Defaults to '<config>'

        Returns:
            GitOverCdnConfig: The reader of the config

        Raises:
            ConfigError: If the Type, Author, Repo, Remote or Branch is not usable
        """
        check_config_type_source(source, cls.TYPE, source_name)
        config = super().from_source(source, GitOverCdnModel, source_name)
        config._check_repo()
        return config

    @classmethod
    def write_template(cls):
        """
        Ensure config/template_git.yaml, the config of an empty repo, is up to date

        The template is built from GitOverCdnModel directly and written by
        YamlConfig, the file on the disk is not read: a missing or edited
        template is replaced with the generated text, an up to date one is
        left alone, see YamlConfig.write. The operator copies the template to
        a config file, e.g. LmeSzinc_AzurLaneAutoScript_master.yaml, and fills
        the values; the template itself is not a config and is not run.

        Returns:
            bool: True if the file was written, False if it is up to date
        """
        file = env.PROJECT_ROOT.joinpath(cls.CONFIG_FOLDER).joinpath(cls.TEMPLATE_FILE)
        return YamlConfig(file, model=GitOverCdnModel).write(template=True)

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

        An empty one cannot be worked around: the folder of the repo cannot be
        named, the remote cannot be cloned, the branch cannot be fetched. The
        yaml file is the only source of an empty value, so the check lives in
        the reader and the users of the config do not check again.

        Raises:
            ConfigError: If Author, Repo, Remote or Branch is empty
        """
        repo = self.data.Repo
        if not repo.Author:
            raise ConfigError(
                f'Empty Author in the git-over-cdn config, cannot name the folder of the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Repo:
            raise ConfigError(
                f'Empty Repo name in the git-over-cdn config, cannot name the folder of the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Remote:
            raise ConfigError(
                f'Empty Remote in the git-over-cdn config, cannot clone the repo, '
                f'file="{self.file}"{self._invalid_values()}')
        if not repo.Branch:
            raise ConfigError(
                f'Empty Branch in the git-over-cdn config, cannot know what to fetch, '
                f'file="{self.file}"{self._invalid_values()}')

    def _log_errors(self, errors):
        """
        Log each error or exception as a warning

        Unlike YamlConfig the file is named, so the repo with the broken config
        can be found back among the configs of the other repos.

        Args:
            errors (list[ErrorInfo | Exception]): Errors to log
        """
        for error in errors:
            logger.warning(f'Invalid git-over-cdn config value: {error}, file={self.file}')
