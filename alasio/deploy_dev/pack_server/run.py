"""
One config of the pack server: generate its workspace, then publish it.

This module knows nothing about the config folder: the entry of the run
directory lists it, reads each file into a `PackRepoConfig` and hands one config
object at a time to `PackRun`. A server that enumerated the folder itself would
be a second place that decides what runs, and a second place that has to agree
on the Type filter.

The two halves are independent steps: the generation writes the workspace and
`UploadRun` mirrors it, and running them apart is how a generation ends up on
the disk but not on the mirror, or how an operator publishes a workspace a
generator is still writing. `RunSteps` says which of them this call does:

    config    ->  PackRepoConfig              # read by the caller
    clone     ->  PackRepo
    generate  ->  Repo.run() + Repo.commit()   # writes latest.pack last
    publish   ->  UploadRun.run()              # mirrors the workspace

Both halves hold the exclusive lock of the channel for the whole of them: a
second run of the same channel is refused (ChannelBusy) instead of reading a
workspace halfway through its replacement, see publish/lock.py. The lock is
taken by the caller, around `run_config()`.

The publish half never runs on a workspace whose generation failed: a half
written workspace would be refused by the guard of the uploader anyway, but not
asking is cheaper and the log says why.

Usage:
    from alasio.deploy_dev.pack_server.model import PackRepoConfig
    from alasio.deploy_dev.pack_server.run import PackRun

    config = PackRepoConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
    await PackRun(config).run_config()

The command line is the one of the run directory, `python -m alasio.deploy_dev.main`:
it lists the config folder, dispatches by Type, and calls `run_config()` with
the config it already read.
"""

from datetime import datetime

import trio

from alasio.deploy_dev.pack_server.model import STEP_GENERATE, STEP_UPLOAD, RunSteps, require_valid
from alasio.deploy_dev.pack_server.pack_repo import PackRepo
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.pack_server.repo import Repo
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.logger import logger


def config_log_name(file):
    """
    Name of the log file of one config: the time it started, then its name.

    The entry of a run directory runs the configs of the folder in one process,
    and the log of a run is dominated by the lines of the biggest config: every
    config writes a file of its own instead, so a failure of one is read without
    the thousands of lines of the others. The start time gives the file of every
    run of the same config a name of its own as well.

    Args:
        file (str): Name of the config file, e.g. 'alas-alas2026.yaml'

    Returns:
        str: E.g. '20261111002401_alas-alas2026', the name the log writer
            prefixes with the date, see LogWriter.file
    """
    stamp = datetime.now().strftime('%Y%m%d%H%M%S')
    return f'{stamp}_{PathStr.new(file).rootstem}'


class PackRun:
    """
    Generate and publish one config.

    The entry of the run directory picks and reads the config, takes the lock of
    its channel and calls `run_config()`: a run does not list the config folder,
    see the module docstring.

    Usage:
        results = await PackRun(config).run_config()
    """

    def __init__(self, config, client=None):
        """
        Args:
            config (PackRepoConfig): The config of the repo, already read
            client (httpx2.AsyncClient): Client the publication sends its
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

    async def run_config(self, remotes=None, steps=None):
        """
        Do the steps of one config that this call asks for.

        The config is read by the caller and handed to the constructor: the
        entry of the run directory lists the config folder, reads each file
        once and builds one run per config. The lock of the channel is held
        by the caller too, around this call: the publication reads the tree the
        generation just wrote, and a second run of the same channel must
        neither generate it halfway through the upload nor upload it halfway
        through the generation, see publish/lock.py.

        Each step runs in a worker thread: it is a long chain of git,
        subprocess and file IO, and the event loop of the publication has
        nothing to do while it runs.

        Args:
            remotes (Iterable[str]): Remote names of the call, None for every
                remote of the config. Defaults to None
            steps (RunSteps): Which steps run, which only plan. Defaults to
                None, every step runs

        Returns:
            list[UploadResult] | None: The publication result of every remote,
                None when the upload step was not run or the workspace holds
                no barrier

        Raises:
            ConfigError: If the config or a remote is not usable
            PublishRunError: If at least one remote failed
            ValueError: If the config cannot be packed
        """
        steps = steps or RunSteps()
        # the run must not publish the defaults a typo fell back to
        require_valid(self.config)
        latest = await self._step_generate(steps)
        return await self._step_upload(remotes, steps, latest)

    async def _step_generate(self, steps):
        """
        Do the generate step of one config, or its plan.

        Args:
            steps (RunSteps): Which steps run, which only plan

        Returns:
            RepoLatest | None: The record of the generation this call made, None
                when the step did not run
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
        return gen.latest

    def _generate(self):
        """
        Generate the workspace of one config, the flow of PackRepoModel.

        Returns:
            Repo: The generation, its latest is the record of the barrier

        Raises:
            ValueError: If the repo of the config cannot be packed
        """
        gen = Repo(self.repo, self.config.data)
        gen.run()
        # latest.pack is the publication barrier: the uploader only mirrors a
        # generation whose barrier is written, and the leftover files of the
        # previous version stay on the disk until it is
        gen.commit()
        return gen

    def _plan(self):
        """
        Report what the generation of one config would do, and write nothing.

        Returns:
            dict: What Repo.plan() reports

        Raises:
            ValueError: If the repo of the config cannot be read
        """
        return Repo(self.repo, self.config.data).plan()

    async def _step_upload(self, remotes, steps, latest):
        """
        Do the upload step of one config, or its plan.

        Args:
            remotes (Iterable[str]): Remote names of the call
            steps (RunSteps): Which steps run, which only plan
            latest (RepoLatest | None): The record of the generation of this
                call, None when the step did not run: the upload then reads the
                barrier the workspace holds

        Returns:
            list[UploadResult] | None: The result of every remote, None when the
                step was not asked for or the workspace holds no barrier
        """
        config = self.config
        if steps.skips(STEP_UPLOAD):
            logger.info(f'Config "{config.file}": the upload is skipped')
            return None
        plan = steps.plans(STEP_UPLOAD)
        if plan:
            logger.info(f'Config "{config.file}": the upload is planned, nothing is written')
        upload = UploadRun(config, latest=latest, client=self.client)
        try:
            _ = upload.latest.info
        except FileNotFoundError:
            # a plan of an upload of a generation that does not exist is not a
            # failure: there is nothing to publish until a run generates it
            logger.warning(
                f'Config "{config.file}": the workspace holds no barrier, '
                f'the upload is skipped')
            return None
        return await upload.run(remotes=remotes, dry_run=plan)
