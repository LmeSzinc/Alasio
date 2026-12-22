"""
The deploy entry of a run directory: one `config/` folder, one run, and the
server each config names in its `Type` field.

Two servers generate the deployments of a repo, and one repo is generated in one
form only:

    Type: pack      pack_server: packrepo / packdep / wheel / latest.pack
    Type: git       git_over_cdn: latest.json / manifest.json / {old}.zip

Both export `.repo`, the working tree of the latest version, a folder an
operator copies into a release: the pack server next to its `.dep` tree, the
git server from the clone it reads. Neither folder is published: a mirror skips
the private paths of the workspace, see pack_server.manifest.PRIVATE_FOLDERS.

Their configs live side by side in `config/`, the products of both live side by
side in `pack/`, and this module is the one entry that runs the whole directory:

    configs     scan the folder, read every config once, and refuse a folder
                two configs write; cached on the instance
    select      pick the configs of one call out of that list
    locked      take the lock of each channel and hand the config object to
                the run of its Type

The servers are libraries, not entries: this module is the only `main()`, and
it is the only place that lists the config folder.

A file that does not declare a Type is a pack config: the pack configs written
before the field existed must keep running. The git server is new, its configs
are new files too, so its reader requires the field.

The whole folder is read before the first config runs, so a folder two configs
claim, a config the operator has to edit, and a file that cannot be classified
are all reported before anything is written. A failure inside the run of a
config is collected and raised at the end, and the other configs still run: a
repo that does not build or a remote that cannot be reached is retried by the
next round of the scheduler.

Usage:
    python -m alasio.deploy_dev.main --root D:/AlasPack
    python -m alasio.deploy_dev.main --root D:/AlasPack --dry-run
    python -m alasio.deploy_dev.main --root D:/AlasPack --config alas_master
    python -m alasio.deploy_dev.main serve --root D:/AlasPack --port 8000

    from alasio.deploy_dev.main import DeployServer
    await DeployServer().run()

Example config files and a CI workflow are in `alasio/deploy_dev/example`:
`packconfig.yml` is a pack config with every field, `packgen.yml` is a
GitHub Actions workflow that runs `alasio.deploy_dev.main_ci`.
"""

import argparse
import functools
import os
import sys

import trio

from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE as GIT_LATEST_FILE
from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
from alasio.deploy_dev.pack_server.gate import RunDirError, check_run_dir
from alasio.deploy_dev.pack_server.model import (
    CONFIG_FOLDER, STEPS, TEMPLATE_PREFIX, ConfigError, PackRepoConfig, RunSteps, read_config_type
)
from alasio.deploy_dev.pack_server.pack_repo import repo_folder_name
from alasio.deploy_dev.pack_server.publish.lock import ChannelLock
from alasio.deploy_dev.pack_server.repo_base import PACK_FOLDER, PACKREPO_FOLDER
from alasio.deploy_dev.pack_server.repo_latest import LATEST_FILE as PACK_LATEST_FILE
from alasio.deploy_dev.pack_server.run import PackRun, config_log_name
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.logger.utils import stringify_event

# the bind defaults of the development server
SERVE_HOST = '127.0.0.1'
SERVE_PORT = 8000

# url prefix the pack folder is served under, the folder name itself
PACK_URL = f'/{PACK_FOLDER}'


# the registry of the servers, keyed by the Type field of a config: the reader
# of a config file and the run that generates and publishes it. A third server
# is one line here, one TYPE on its reader, and one run_config() on its run
# class: the readers of the other two skip its files by their Type
SERVERS = {
    PackRepoConfig.TYPE: (PackRepoConfig, PackRun),
    GitOverCdnConfig.TYPE: (GitOverCdnConfig, GitOverCdnRun),
}


class RunError(ValueError):
    """
    Raised at the end of a run in which at least one config failed.

    A configuration error is never collected here: it stops the run at once,
    see ConfigError, because another attempt cannot fix a value the operator
    has to edit. The failures collected here are the ones a later run may
    succeed at: a repo that does not build, a remote that cannot be reached, a
    busy channel. The subclass of ValueError is the type the pack server's own
    run error had, so a caller of the old entry still catches these.

    Attributes:
        errors (list[tuple[str, str]]): (config file, reason) of every failed
            config, in the order of the run
    """

    def __init__(self, errors):
        """
        Args:
            errors (list[tuple[str, str]]): (config file, reason) of every
                failed config
        """
        self.errors = list(errors)
        count = len(self.errors)
        names = ', '.join(name for name, _ in self.errors)
        plural = 's' if count > 1 else ''
        super().__init__(f'Failed to run {count} config{plural}: {names}')


def pack_folder():
    """
    Folder of the deployments to serve: {run directory}/pack

    Returns:
        PathStr: Absolute path of the folder

    Raises:
        ValueError: If the run directory holds no pack folder
    """
    folder = env.PROJECT_ROOT.joinpath(PACK_FOLDER)
    if not folder.isdir():
        raise ValueError(
            f'No pack folder in "{env.PROJECT_ROOT}", run the configs first')
    return folder


def create_serve_app(folder):
    """
    Build the app that serves a pack folder at PACK_URL.

    The url mirrors the folder: /pack/{Author}_{Repo}_{Branch}/packrepo/...
    is {run directory}/pack/{Author}_{Repo}_{Branch}/packrepo/..., the static
    files of starlette serve the files, their ranges and their 404s.

    Args:
        folder (PathStr): Folder of the deployments of a run directory, e.g.
            {run directory}/pack, see pack_folder

    Returns:
        Starlette: App of the development server
    """
    # the imports are lazy: a run of the configs has no use for a web server,
    # and hypercorn resolves the version of the process at import
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from starlette.staticfiles import StaticFiles

    folder = PathStr.new(folder)
    routes = [Mount(PACK_URL, app=StaticFiles(directory=folder))]
    return Starlette(routes=routes)


class DeployServer:
    """
    Run every config of the run directory on the server its Type names.

    Usage:
        results = await DeployServer().run()
    """

    def __init__(self, client=None):
        """
        Args:
            client (httpx2.AsyncClient): Client the publication sends its
                requests with, e.g. the in-process client of a test. Its
                lifetime belongs to the caller. Defaults to None: every store
                creates its own
        """
        self.client = client

    def iter_config(self):
        """
        Iter the config files of the run directory with the Type they declare.

        This is the only place of the package that lists the config folder: a
        run is handed one config at a time and never enumerates the folder
        itself, so what runs, and in what order, has one definition.

        The files are the *.yaml files of the config folder, sorted by name. A
        template is skipped by its prefix, and a file that is not a *.yaml file
        is not a config either, e.g. the tmp file of an interrupted write
        (file.yaml.xxxxxxxx.tmp). A folder that does not exist has no config.

        Yields:
            tuple[str, str]: (file name, 'pack' or 'git'), sorted by name; a
                file without the Type key is a pack config

        Raises:
            ConfigError: If a *.yaml file is not readable yaml or declares an
                unknown Type: a file that cannot be classified is reported,
                never skipped
        """
        folder = env.PROJECT_ROOT.joinpath(CONFIG_FOLDER)
        for name in sorted(folder.iter_filenames(ext='.yaml')):
            if name.startswith(TEMPLATE_PREFIX):
                continue
            type_value = read_config_type(folder.joinpath(name))
            yield name, type_value or PackRepoConfig.TYPE

    @cached_property
    def configs(self):
        """
        Every config of the run directory, read once and checked.

        This is the only place of the package that lists the config folder: a
        run is handed one config at a time and never enumerates the folder
        itself, so what runs, and in what order, has one definition. The list is
        cached on the instance: the scan, the read of every file and the check
        of the output folders run once per instance, and run() picks the
        configs of its call out of it.

        The readers are built here rather than in iter_config(): the Type is
        read from the raw yaml first, so the model of a run never sees the file
        of the other one. Every value is read here and lives in the returned
        objects: no step of the run opens a config file again, so the objects of
        this list are the configs of the whole run.

        Returns:
            list[tuple[str, str, PackRepoConfig | GitOverCdnConfig]]:
                (file name, 'pack' or 'git', reader instance), sorted by name

        Raises:
            ConfigError: If a file is not readable yaml, declares an unknown
                Type, is refused by its reader, has an output folder that is not
                a single path component, has a name that cannot name the folder
                of its clone, or writes the folder of another config
        """
        configs = []
        for file, kind in self.iter_config():
            reader = SERVERS[kind][0]
            try:
                config = reader(file)
            except ConfigError:
                raise
            except ValueError as e:
                # the reader raises ValueError for a file it cannot decode,
                # e.g. a value of another type
                raise ConfigError(str(e)) from None
            # the folder this config writes, validated here: a name that is not
            # a single path component fails before any config runs
            _ = config.data.workspace_name
            # the clone of the config is named after its file, and a file that
            # cannot name a folder is reported before any config runs too
            try:
                repo_folder_name(file)
            except ValueError as e:
                raise ConfigError(str(e)) from None
            configs.append((file, kind, config))
        self.check_workspace_unique(configs)
        return configs

    def select(self, files=None):
        """
        Pick the configs of one call out of the cached list.

        Args:
            files (Iterable[str]): Config files of the call, None for every
                config of the run directory. Defaults to None

        Returns:
            list[tuple[str, str, PackRepoConfig | GitOverCdnConfig]]:
                (file name, 'pack' or 'git', reader instance), the order of
                configs

        Raises:
            ConfigError: If a name is not a config of this run directory
        """
        configs = self.configs
        if not files:
            return list(configs)
        wanted = set(files)
        known = {name for name, _, _ in configs}
        unknown = sorted(wanted - known)
        if unknown:
            names = ', '.join(f'"{name}"' for name in unknown)
            folder = env.PROJECT_ROOT.joinpath(CONFIG_FOLDER)
            raise ConfigError(f'No config named {names} in "{folder}"')
        return [item for item in configs if item[0] in wanted]

    @staticmethod
    def check_workspace_unique(configs):
        """
        Refuse a list in which two configs write the same output folder.

        Both servers write ``{run directory}/pack/{Author}_{Repo}_{Branch}``, so
        two configs that name the same repo and branch claim one folder. The run
        of either one would remove the files the other one needs: the cleanup of
        a workspace removes everything its run did not touch, and the
        publication retires every key its own manifest does not name.

        None of the configs of a conflicting group is run: the run stops before
        the first write, and the previous generation of the folder keeps
        serving. Every group is reported, so one run shows all of them.

        Args:
            configs (list): (file, kind, config) of every config, see configs

        Raises:
            ConfigError: If at least one output folder is claimed by more than
                one config
        """
        groups = {}
        for file, kind, config in configs:
            workspace = config.data.workspace_name
            # a file system that ignores the case of a name writes two folders
            # into one, so the comparison follows the same rule
            groups.setdefault(os.path.normcase(workspace), []).append((file, workspace))

        conflicts = [items for items in groups.values() if len(items) > 1]
        if not conflicts:
            return
        conflicts.sort(key=lambda items: items[0][1])

        lines = []
        for items in conflicts:
            declared = sorted({workspace for _, workspace in items})
            names = ', '.join(f'"{file}"' for file, _ in items)
            line = f'output folder "{declared[0]}" is written by {names}'
            if len(declared) > 1:
                line += f' (declared as {", ".join(declared)})'
            logger.error(f'Duplicate {line}')
            lines.append(line)
        raise ConfigError(
            f'{len(conflicts)} output folder(s) are written by more than one config, '
            f'the run is stopped before anything is generated: ' + '; '.join(lines))

    def runner_class(self, kind):
        """
        The run class of one Type.

        Args:
            kind (str): 'pack' or 'git'

        Returns:
            type: PackRun | GitOverCdnRun

        Raises:
            ConfigError: If no run is registered for the Type
        """
        try:
            _reader, run_class = SERVERS[kind]
        except KeyError:
            raise ConfigError(f'Unknown config Type "{kind}"') from None
        return run_class

    async def run_config(self, file, kind, config, steps=None):
        """
        Run one config on the run of its Type, under the lock of its channel.

        The lock is taken once, here: the steps inside it take none of their
        own, see publish/lock.py.

        A run instance is built for this config and dropped with it: the class
        holds only the client of the caller, nothing the configs of one run share,
        so an instance per config keeps no state between them.

        Args:
            file (str): Name of the config file
            kind (str): 'pack' or 'git', the Type the file declares
            config (PackRepoConfig | GitOverCdnConfig): The reader of the file,
                already read by configs
            steps (RunSteps): Which steps run, which only plan. Defaults to
                None, every step runs

        Returns:
            LatestInfo | list[UploadResult] | None: What the run returns: the
                barrier of a git config, the publication results of a pack
                config, None when the steps of the call returned nothing

        Raises:
            ChannelBusy: If another run holds the lock of the channel
            ConfigError: If the run refuses a value the reader did not check
            RunDirError: If the run directory is not usable
        """
        runner = self.runner_class(kind)(config, client=self.client)
        workspace = config.data.workspace_name
        async with ChannelLock(workspace).alocked():
            return await runner.run_config(steps=steps)

    @staticmethod
    def write_template():
        """
        Write the template of each server, so the operator has a file to copy.

        Both templates are written on every run: a missing or edited one is
        replaced with the text of its model, an up to date one is left alone,
        see YamlConfig.write. The two files have a name of their own, so neither
        server overwrites the template of the other one.
        """
        PackRepoConfig.write_template()
        GitOverCdnConfig.write_template()

    async def run(self, files=None, steps=None):
        """
        Run every config of the run directory, on the run of its Type.

        The configs are run one by one, in the order of their file names. A
        config that fails is logged with its traceback and does not stop the
        other ones; the errors are collected and raised at the end. A config
        error stops the run at once: another attempt cannot fix a value the
        operator has to edit.

        The configs come from the cached `configs` list: the scan, the read of
        every file and the check of the output folders already ran when the
        first config was picked, so nothing is re-read here.

        Args:
            files (Iterable[str]): Config files of the call, None for every
                config of the run directory. Defaults to None
            steps (RunSteps): Which steps run, which only plan. Defaults to
                None, every step runs

        Returns:
            list: What each config returned, in the order of the run

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            ConfigError: If the configs are not runnable, see configs, or a
                name of files is not a config of this run directory
            RunError: If at least one config failed
        """
        check_run_dir()
        # the templates come first, so the operator has a file to copy even on
        # a run directory that has no config yet
        self.write_template()
        configs = self.select(files)
        if not configs:
            folder = env.PROJECT_ROOT.joinpath(CONFIG_FOLDER)
            logger.warning(
                f'No config file in "{folder}", copy '
                f'"{PackRepoConfig.TEMPLATE_FILE}" or "{GitOverCdnConfig.TEMPLATE_FILE}" '
                f'to a config file and fill it')
            return []

        # a valid config written by an older model is rewritten to the format
        # of the current model before it runs, so the fields and help comments
        # the model added reach the file without an edit by hand
        for _file, _kind, config in configs:
            if config.errors:
                continue
            config.write()

        count = len(configs)
        plural = 's' if count > 1 else ''
        logger.info(f'Running {count} config{plural} of "{env.PROJECT_ROOT}"')
        results = []
        errors = []
        for file, kind, config in configs:
            # one log file per config: a failure of this config is read without
            # the thousands of lines of the others, and every run of the same
            # config writes a file of its own
            with logger.log_file(config_log_name(file)):
                logger.hr(f'Running {kind} config "{file}"', level=0)
                try:
                    results.append(await self.run_config(file, kind, config, steps=steps))
                except ConfigError:
                    # a value the operator has to edit: the other configs are not
                    # run, a retry would fail on the same line
                    raise
                except Exception as e:  # noqa: BLE001 - one config must not stop the others
                    logger.exception(f'Config "{file}" failed')
                    errors.append((file, stringify_event(e)))
                else:
                    logger.info(f'Config "{file}" done')

        failed = len(errors)
        logger.info(f'Ran {count} config{plural}: {count - failed} done, {failed} failed')
        if errors:
            raise RunError(errors)
        return results

    async def serve(self, host=SERVE_HOST, port=SERVE_PORT):
        """
        Serve {run directory}/pack until the process is stopped.

        The development server of the deployments: it serves the whole pack
        folder with the names and the layout the files have on the disk, so a
        pack, a zip or a barrier can be fetched with curl or opened in a browser
        without a deployment. It only reads the folder.

        Args:
            host (str): Bind host. Defaults to SERVE_HOST
            port (int): Bind port. Defaults to SERVE_PORT

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            ValueError: If the run directory holds no pack folder
        """
        # the imports are lazy: a run of the configs has no use for a web
        # server, and hypercorn resolves the version of the process at import
        from hypercorn.config import Config
        from hypercorn.trio import serve as hypercorn_serve

        folder = pack_folder()
        config = Config()
        config.bind = [f'{host}:{port}']
        # the requests of a development server are its log
        config.accesslog = '-'
        address = config.bind[0]
        logger.info(f'Serving "{folder}" at http://{address}{PACK_URL}/')
        for name in sorted(folder.iter_foldernames()):
            log_barrier(folder.joinpath(name), name, address, PACK_URL)
        await hypercorn_serve(create_serve_app(folder), config)


def log_barrier(folder, name, address, url):
    """
    Log the url of the barrier of one workspace, by the barrier it holds.

    A workspace of the pack server is switched at packrepo/latest.pack, one of
    the git-over-cdn server at latest.json. A folder that holds neither has not
    been published yet, and is reported as such rather than skipped silently.

    Args:
        folder (PathStr): Folder of the workspace
        name (str): Name of the workspace, the last part of the url
        address (str): Host and port the server is bound to
        url (str): Url prefix the pack folder is served under
    """
    base = f'http://{address}{url}/{name}'
    pack_barrier = folder.joinpath(PACKREPO_FOLDER).joinpath(PACK_LATEST_FILE)
    git_barrier = folder.joinpath(GIT_LATEST_FILE)
    found = False
    if pack_barrier.isfile():
        logger.info(f'{base}/{PACKREPO_FOLDER}/{PACK_LATEST_FILE}')
        found = True
    if git_barrier.isfile():
        logger.info(f'{base}/{GIT_LATEST_FILE}')
        found = True
    if not found:
        logger.warning(f'No barrier in "{folder}" yet, the workspace is served as it is')


def config_filename(name):
    """
    Resolve the file name of a config from the value of --config.

    A config is a *.yaml file of the config folder, and the operator names it
    the way the folder shows it, e.g. 'alas_master.yaml', or leaves the suffix
    out, e.g. 'alas_master'. A name that carries another suffix is kept as it
    is: the folder then reports it as written, rather than the entry completing
    it into a file that does exist.

    Args:
        name (str): Name of the config, with or without the suffix of a config
            file

    Returns:
        str: File name of the config in the config folder, e.g.
            'alas_master.yaml'
    """
    _, sep, ext = name.rpartition('.')
    if sep and ext.lower() in ('yaml', 'yml'):
        return name
    return f'{name}.yaml'


def build_parser():
    """
    Build the argument parser of the entry.

    Returns:
        argparse.ArgumentParser: Parser of the command line
    """
    parser = argparse.ArgumentParser(
        prog='python -m alasio.deploy_dev.main',
        description='Run every config of a run directory on the server its Type names, '
                    'or serve the deployments of the run directory for local testing',
    )
    parser.add_argument(
        'command', nargs='?', default='run', choices=('run', 'serve'),
        help="'run' to generate and publish the configs, 'serve' to serve {root}/pack")
    parser.add_argument(
        '-r', '--root', default='',
        help='run directory, default to env.PROJECT_ROOT',
    )
    parser.add_argument(
        '--config', default='',
        help="run one config file of the run directory only, named with or without "
             "its '.yaml' suffix, e.g. 'alas_master' or 'alas_master.yaml'",
    )
    parser.add_argument(
        '--action', choices=STEPS, default='',
        help="run one step alone: 'generate' writes the workspace, 'upload' publishes "
             'the generation the workspace holds. Without it both steps run',
    )
    parser.add_argument(
        '--dry-run', default='', choices=STEPS,
        help="plan one step instead of running it, and write nothing: 'generate' reports "
             "what the workspace would become, 'upload' what the mirror would receive from "
             'the workspace on the disk',
    )
    parser.add_argument(
        '--host', default=None,
        help=f'bind host of serve, default to {SERVE_HOST}',
    )
    parser.add_argument(
        '--port', type=int, default=None,
        help=f'bind port of serve, default to {SERVE_PORT}',
    )
    return parser


def parse_args(argv=None):
    """
    Parse the command line, and refuse the arguments of the other command.

    Args:
        argv (list[str]): Arguments of the call, sys.argv[1:] by default

    Returns:
        argparse.Namespace: command, root, config, steps, host and port

    Raises:
        SystemExit: If the arguments are invalid
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == 'run':
        if args.host is not None or args.port is not None:
            parser.error('--host and --port are the arguments of serve')
        if args.action and args.dry_run:
            parser.error(
                f'--action {args.action} runs a step and --dry-run {args.dry_run} plans '
                f'one: one run does one of the two')
        args.host = SERVE_HOST
        args.port = SERVE_PORT
        args.steps = RunSteps(action=args.action, dry_run=args.dry_run)
        # the entry names one config of the folder, the run takes file names
        args.config = config_filename(args.config) if args.config else ''
    else:
        if args.dry_run:
            parser.error('--dry-run is the argument of run')
        if args.action:
            parser.error('--action is the argument of run')
        if args.config:
            parser.error('--config is the argument of run')
        args.host = SERVE_HOST if args.host is None else args.host
        args.port = SERVE_PORT if args.port is None else args.port
    return args


def main(argv=None):
    """
    Command line entry: run or serve the run directory.

    The run generatorizes, publishes and retires every config of the run
    directory, one channel after another, or the one config --config names;
    serve serves the whole pack folder.

    Args:
        argv (list[str]): Arguments of the call, sys.argv[1:] by default

    Raises:
        SystemExit: 0 when every config succeeded, 1 when at least one failed at
            something a later run may succeed at, 2 when the arguments, the run
            directory or the configuration of a config are not usable
    """
    args = parse_args(argv)
    # deploy logs may be published: traceback locals may hold credentials read
    # from the environment (COS secret key, 123pan password), so leave them out
    # for the whole run. Game scripts keep the default locals for debugging.
    logger.mute_traceback_locals()
    if args.root:
        env.set_project_root(args.root)
    # the check runs before the first log line: opening the log file creates
    # {root}/log, so a mistyped root would exist by the time the check ran and
    # read as a run directory that has no config yet
    try:
        check_run_dir()
    except RunDirError as e:
        # the log of the process would live under the root that was refused
        print(f'error: {e}', file=sys.stderr)
        raise SystemExit(2) from None
    # the project root must be set before the first log: the log file of the
    # process is decided by the first write, see LogWriter.file
    logger.hr('Start', level=0)
    server = DeployServer()
    if args.command == 'serve':
        try:
            trio.run(functools.partial(server.serve, host=args.host, port=args.port))
        except ValueError as e:
            logger.error(stringify_event(e))
            raise SystemExit(2) from None
        return
    try:
        trio.run(functools.partial(
            server.run, files=[args.config] if args.config else None, steps=args.steps))
    except ConfigError as e:
        # a value the operator has to edit: no retry can fix it
        logger.error(stringify_event(e))
        raise SystemExit(2) from None
    except RunDirError as e:
        logger.error(stringify_event(e))
        raise SystemExit(2) from None
    except RunError as e:
        logger.error(stringify_event(e))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
