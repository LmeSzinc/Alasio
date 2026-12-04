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
    config.data.Publish['cos-main'].GraceSeconds
"""

from typing import Dict

from msgspec import Meta, Struct, field
from typing_extensions import Annotated

from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.deploy_dev.pack_server.model import ConfigError, LookbackConfig, RemoteConfig, RepoConfig
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.path.validate import validate_filename, validate_resolve_filepath
from alasio.logger import logger


class GitOverCdnModel(Struct):
    """
    Config of one repo of the git-over-cdn server.

    The fields are the ones of PackRepoModel that matter here: the repo, the
    lookback window, and the remotes. The remotes are the same RemoteConfig
    union, so Driver / Bucket / Region / Prefix / GraceSeconds / Concurrency /
    TimeoutSeconds mean what they mean on the pack server, and the credentials
    are read from the environment, never written here.

    An empty Publish map publishes nowhere: the run only generates the local
    workspace, and another machine publishes it, the same as --no-publish.
    """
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
        "    cos-main:",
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

    config/template.yaml is the template of a config file, written on the start
    of the server, see write_template. It is not a config itself and is not run.

    Author, Repo, Remote and Branch must not be empty: every user of the config
    needs them, so the check lives here and the users do not check them again.
    A config with an empty one raises ConfigError, the created or repaired file
    stays on the disk for the operator to fill. A key of an earlier version of
    the config that the model no longer declares, e.g. Output, is ignored by
    msgspec and does not make the whole file invalid.

    Usage:
        config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
        config.data.Repo.Remote
        config.data.Lookback.MaxCommitDay
        config.data.Publish['cos-main']
    """

    # folder of the config files, relative to the run directory
    CONFIG_FOLDER = 'config'

    # template of a config file, written on the start of the server
    TEMPLATE_FILE = 'template.yaml'

    def __init__(self, file):
        """
        Args:
            file (str): Name of the yaml file in the config folder, e.g.
                'LmeSzinc_AzurLaneAutoScript_master.yaml'

        Raises:
            ConfigError: If the file name is not usable, or Author, Repo,
                Remote or Branch is empty
        """
        check_run_dir()
        folder = env.PROJECT_ROOT.joinpath(self.CONFIG_FOLDER)
        try:
            file = validate_resolve_filepath(folder, file)
        except ValueError as e:
            raise ConfigError(f'Invalid config file name: {e}') from None
        super().__init__(file, model=GitOverCdnModel)
        self._check_repo()

    @classmethod
    def iter_files(cls):
        """
        Iter the config files of the run directory

        The config files are the *.yaml files of the config folder, sorted by
        name so a run follows the same order every time. The template is
        skipped, it is the file the operator copies and fills, and a file that
        is not a *.yaml file is not a config either, e.g. the tmp file of an
        interrupted write (file.yaml.xxxxxxxx.tmp). A folder that does not
        exist has no config.

        Yields:
            str: File name of a config in the config folder, e.g.
                'LmeSzinc_AzurLaneAutoScript_master.yaml'
        """
        folder = env.PROJECT_ROOT.joinpath(cls.CONFIG_FOLDER)
        for name in sorted(folder.iter_filenames(ext='.yaml')):
            if name != cls.TEMPLATE_FILE:
                yield name

    @classmethod
    def write_template(cls):
        """
        Ensure config/template.yaml, the config of an empty repo, is up to date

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
