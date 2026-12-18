"""
One config of the git-over-cdn server: generate its generation, from the clone
to the barrier a client switches version at, then publish it.

One config generates one workspace, the folder of the repo in the pack folder of
the run directory:

    {run directory}/pack/{Author}_{Repo}_{Branch}/

The steps are the ones of the modules below:

1. `GitOverCdnConfig` reads the config, created from the model when it does not
   exist; a file that declares the other Type is refused before the model reads
   it. The entry of the run directory reads it, this module never touches the
   config folder.
2. `PackRepo` clones or fetches the git repo of the config into
   repo/{config file name}
3. `Repo` builds every zip of the window, exports the working tree of the
   version to `.repo` (the folder a release is copied from), then writes
   info.json, the manifest, and latest.json, the publication barrier, and
   removes the files the window no longer serves (see repo.py)
4. `GenerationRun` mirrors the generation to every remote of the config (see
   pack_server.publish.upload): content, then the barrier, then the contract,
   and the generation the mirror no longer serves is retired after its grace

Which of the two steps a call does is `RunSteps`: the entry passes it from
`--action` and `--dry-run`. The upload step reads the record of the generation
this call made; when the generation was skipped (a generation made by an earlier
run, a machine that only publishes) it reads the barrier the workspace holds
(`RepoLatest`), so the step needs neither the clone nor the generator.

The lock of the channel is held by the caller, around `run_config()`: a
publication of the same workspace must never read it halfway through a run, see
pack_server.publish.lock.

An empty Publish map publishes nowhere: the run only generates the local
workspace, and another machine publishes it.

Usage:
    from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
    from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun

    config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
    await GitOverCdnRun(config).run_config()

The command line is the one of the run directory, `python -m alasio.deploy_dev.main`:
it lists the config folder, dispatches by Type, and calls `run_config()` with
the config it already read.
"""

import trio

from alasio.deploy_dev.git_over_cdn.repo import Repo
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE, RepoLatest
from alasio.deploy_dev.pack_server.model import STEP_GENERATE, STEP_UPLOAD, RunSteps, require_valid
from alasio.deploy_dev.pack_server.pack_repo import PackRepo
from alasio.deploy_dev.pack_server.publish.upload import GenerationRun
from alasio.deploy_dev.pack_server.repo_base import PACK_FOLDER
from alasio.deploy_dev.pack_server.repo_latest import READ_ERRORS
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.logger import logger


class GitOverCdnRun:
    """
    Generate and publish the workspace of one git config.

    The entry of the run directory picks and reads the config, takes the lock of
    its channel and calls `run_config()`: a run does not list the config folder,
    so a config of the other Type never reaches this reader and what runs has
    one definition.

    Usage:
        await GitOverCdnRun(config).run_config()
    """

    def __init__(self, config, client=None):
        """
        Args:
            config (GitOverCdnConfig): The config of the repo, already read
            client (httpx2.AsyncClient): Client the publication will send its
                requests with, e.g. the in-process client of a test. Its
                lifetime belongs to the caller. Defaults to None: every store
                creates its own
        """
        self.config = config
        self.client = client

    @cached_property
    def repo(self):
        """
        The repository of the config, cloned once and cached on the run.

        The CI entry sets this cached property to its read-only checkout before
        calling run_config, so the generation uses the checkout and skips the
        clone.

        Returns:
            GitRepo: The repo of the config, ready to be packed
        """
        return PackRepo(self.config).run()

    async def run_config(self, steps=None):
        """
        Do the steps of one config that this call asks for.

        The config is read by the caller and handed to the constructor. The
        lock of the channel is held by the caller too, around this call.

        Args:
            steps (RunSteps): Which steps run, which only plan. Defaults to
                None, every step runs

        Returns:
            LatestInfo | None: The version the barrier names, None when the
                generation step did not run and the workspace holds no barrier

        Raises:
            ConfigError: If a value of the file fell back to its default
            GitPackError: If git fails on a pair of the window
            PackNotSelfContained: If git answers a thin pack
            PackBroken: If the pack bytes are not a readable pack
            PublishRunError: If at least one remote failed
        """
        steps = steps or RunSteps()
        # the run must not publish the defaults a typo fell back to
        require_valid(self.config)
        gen = await self._step_generate(steps)
        return await self._step_upload(steps, gen)

    async def _step_generate(self, steps):
        """
        Do the generate step of one config, or its plan.

        Args:
            steps (RunSteps): Which steps run, which only plan

        Returns:
            Repo | None: The generation this call made, None when the step did
                not run
        """
        config = self.config
        if steps.plans(STEP_GENERATE):
            logger.hr('Generate', level=1)
            logger.info(f'Config "{config.file}": the generation is planned, nothing is written')
            await trio.to_thread.run_sync(self._plan)
            return None
        if steps.skips(STEP_GENERATE):
            logger.info(f'Config "{config.file}": the generation is skipped')
            return None
        logger.hr('Generate', level=1)
        gen = await trio.to_thread.run_sync(self._generate)
        # the one line the run adds about the step itself: the flow of the
        # generation logs its own sections (see repo), and a run that ends here
        # still says which version it published
        logger.info(f'Config "{config.file}": the generation is done, version={gen.latest.version}')
        return gen

    def _generate(self):
        """
        Generate one generation of the repo: the zips, the release tree, the info,
        the manifest and the barrier.

        Returns:
            Repo: The generation, its latest is the record of the barrier

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            GitPackError: If git fails on a pair
            PackBroken: If the pack bytes are not a readable pack
            KeyError: If an object of the version is not in the clone
            OSError: If a file cannot be written
        """
        gen = Repo(self.repo, self.config.data)
        gen.run()
        gen.commit()
        return gen

    def _plan(self):
        """
        Report what the generation of one config would keep and build, and write
        nothing.

        Returns:
            tuple[list[str], list[str]]: (kept, missing) old versions of the window

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            GitPackError: If git fails on a pair
            KeyError: If an object of the version is not in the clone, see repo
        """
        return Repo(self.repo, self.config.data).plan()

    async def _step_upload(self, steps, gen):
        """
        Do the upload step of one config, or its plan.

        Args:
            steps (RunSteps): Which steps run, which only plan
            gen (Repo | None): The generation this call made, None when the
                step did not run: the upload then reads the barrier the
                workspace holds

        Returns:
            LatestInfo | None: The version the barrier names, None when the
                generation did not run and the workspace holds no barrier

        Raises:
            ValueError: If the workspace holds a barrier that cannot be decoded
        """
        config = self.config
        if steps.skips(STEP_UPLOAD):
            logger.info(f'Config "{config.file}": the upload is skipped')
            record = _record_of(gen, config)
            try:
                return record.info
            except FileNotFoundError:
                return None
            except READ_ERRORS as e:
                raise ValueError(
                    f'Config "{config.file}": the workspace barrier "{record.file}" '
                    f'is corrupt: {e}') from e
        plan = steps.plans(STEP_UPLOAD)
        if plan:
            logger.info(f'Config "{config.file}": the upload is planned, nothing is written')
        # the record of the generation this call made, or the one the workspace
        # holds: publishing a generation needs neither the clone nor its
        # generator
        record = _record_of(gen, config)
        try:
            info = record.info
        except FileNotFoundError:
            # a plan of an upload of a generation that does not exist is not a
            # failure: there is nothing to publish until a run generates it
            logger.warning(
                f'Config "{config.file}": the workspace holds no barrier, '
                f'the upload is skipped')
            return None
        except READ_ERRORS as e:
            raise ValueError(
                f'Config "{config.file}": the workspace barrier "{record.file}" '
                f'is corrupt: {e}') from e
        workspace = gen.base.workspace if gen is not None else _workspace_of(config)
        await GenerationRun(
            workspace, config.data.Publish, record,
            client=self.client, source=config.file,
        ).run(dry_run=plan)
        return info


def _record_of(gen, config):
    """
    The record of the generation one call publishes.

    Args:
        gen (Repo | None): The generation this call made, None when the generate
            step did not run
        config (GitOverCdnConfig): The config of the repo

    Returns:
        RepoLatest: The record this call made, or the barrier the workspace
            holds
    """
    if gen is not None:
        return gen.latest
    return RepoLatest(_workspace_of(config).joinpath(LATEST_FILE))


def _workspace_of(config):
    """
    The workspace of one config: {root}/pack/{Author}_{Repo}_{Branch}

    Args:
        config (GitOverCdnConfig): The config of the repo

    Returns:
        PathStr: Absolute path of the folder
    """
    return env.PROJECT_ROOT.joinpath(PACK_FOLDER).joinpath(config.data.workspace_name)
