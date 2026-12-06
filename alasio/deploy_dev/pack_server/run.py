"""
One config of the pack server: generate its packs, then publish them.

This module knows nothing about the config folder: the entry of the run
directory lists it, reads each file into a `PackRepoConfig` and hands one config
object at a time to `PackRun`. A server that enumerated the folder itself would
be a second place that decides what runs, and a second place that has to agree
on the Type filter.

The two halves are independent steps: the generation writes the workspace and
`UploadRun` mirrors it, and running them apart is how a generation ends up on
the disk but not on the mirror, or how an operator publishes a workspace a
generator is still writing. `PackRun` chains them, for one config:

    config    ->  PackRepoConfig              # read by the caller
    clone     ->  PackRepo
    generate  ->  Repo.run() + Repo.commit()   # writes latest.pack last
    publish   ->  UploadRun.run()              # mirrors the workspace

The two halves hold the exclusive lock of the channel for the whole of them: a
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
    await PackRun().run_config(config)

The command line is the one of the run directory, `python -m alasio.deploy_dev.main`:
it lists the config folder, dispatches by Type, and calls `run_config()` with
the config it already read.
"""

from datetime import datetime

import trio

from alasio.deploy_dev.pack_server.model import require_valid
from alasio.deploy_dev.pack_server.pack_repo import PackRepo
from alasio.deploy_dev.pack_server.publish.upload import UploadRun
from alasio.deploy_dev.pack_server.repo import Repo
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
        results = await PackRun().run_config(config)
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

    async def run_config(self, config, remotes=None, dry_run=False):
        """
        Generate the workspace of one config, then publish it.

        The config is read by the caller: the entry of the run directory lists
        the config folder, reads each file once and hands the object over. The
        lock of the channel is held by the caller too, around this call: the
        publication reads the tree the generation just wrote, and a second run
        of the same channel must neither generate it halfway through the upload
        nor upload it halfway through the generation, see publish/lock.py.

        The generation runs in a worker thread: it is a long chain of git,
        subprocess and file IO, and the event loop of the publication has
        nothing to do while it runs.

        Args:
            config (PackRepoConfig): The config of the repo, already read
            remotes (Iterable[str]): Remote names of the call, None for every
                remote of the config. Defaults to None
            dry_run (bool): Generate nothing, print the publication plan.
                Defaults to False

        Returns:
            list[UploadResult]: The publication result of every remote

        Raises:
            ConfigError: If the config or a remote is not usable
            PublishRunError: If at least one remote failed
            ValueError: If the config cannot be packed
        """
        # the run must not publish the defaults a typo fell back to
        require_valid(config)
        logger.hr('Generate', level=1)
        if dry_run:
            logger.info(f'Config "{config.file}": dry run, the generation is skipped')
        else:
            await trio.to_thread.run_sync(_generate, config)
        return await UploadRun(config, client=self.client).run(
            remotes=remotes, dry_run=dry_run)


def _generate(config):
    """
    Generate the workspace of one config, the flow of PackRepoModel.

    Args:
        config (PackRepoConfig): The config of the repo

    Raises:
        ValueError: If the repo of the config cannot be packed
    """
    repo = PackRepo(config.data).run()
    gen = Repo(repo, config.data)
    gen.run()
    # latest.pack is the publication barrier: the uploader only mirrors a
    # generation whose barrier is written, and the leftover files of the
    # previous version stay on the disk until it is
    gen.commit()
