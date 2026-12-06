"""
One config of the git-over-cdn server: generate its generation, from the clone
to the barrier a client switches version at.

One config generates one workspace, the folder of the repo in the pack folder of
the run directory:

    {run directory}/pack/{Author}_{Repo}_{Branch}/

The steps are the ones of the modules below:

1. `GitOverCdnConfig` reads the config, created from the model when it does not
   exist; a file that declares the other Type is refused before the model reads
   it. The entry of the run directory reads it, this module never touches the
   config folder.
2. `PackRepo` clones or fetches the git repo of the config into
   repo/{Author}_{Repo}
3. `Repo` builds every zip of the window, then writes info.json, the manifest,
   and latest.json, the publication barrier, and removes the files the window
   no longer serves (see repo.py)

The lock of the channel is held by the caller, around `run_config()`: a
publication of the same workspace must never read it halfway through a run, see
pack_server.publish.lock.

The publication of a git generation is not implemented yet. A config with an
empty Publish map publishes nowhere, and its run is the generation alone, which
is the documented behavior of the field; a config that declares a remote is
refused with a message that says so, instead of reporting a success the server
did not achieve.

Usage:
    from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
    from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun

    config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
    await GitOverCdnRun().run_config(config)

The command line is the one of the run directory, `python -m alasio.deploy_dev.main`:
it lists the config folder, dispatches by Type, and calls `run_config()` with
the config it already read.
"""

import trio

from alasio.deploy_dev.git_over_cdn.repo import Repo
from alasio.deploy_dev.pack_server.model import ConfigError
from alasio.deploy_dev.pack_server.pack_repo import PackRepo
from alasio.logger import logger


class GitOverCdnRun:
    """
    Generate the workspace of one git config.

    The entry of the run directory picks and reads the config, takes the lock of
    its channel and calls `run_config()`: a run does not list the config folder,
    so a config of the other Type never reaches this reader and what runs has
    one definition.

    Usage:
        await GitOverCdnRun().run_config(config)
    """

    def __init__(self, client=None):
        """
        Args:
            client (httpx2.AsyncClient): Client the publication will send its
                requests with, e.g. the in-process client of a test. Its
                lifetime belongs to the caller. Defaults to None: every store
                creates its own
        """
        # kept for the publication step, which is not implemented yet
        self.client = client

    async def run_config(self, config, dry_run=False):
        """
        Generate the workspace of one config whose channel lock is held.

        The config is read by the caller. The lock of the channel is held by
        the caller too, around this call.

        Args:
            config (GitOverCdnConfig): The config of the repo, already read
            dry_run (bool): Generate nothing, print the plan. Defaults to False

        Returns:
            LatestInfo | None: The version the barrier now names, None on a dry
                run

        Raises:
            ConfigError: If the config declares a remote: the publication of a
                git generation is not implemented yet
            GitPackError: If git fails on a pair of the window
            PackNotSelfContained: If git answers a thin pack
            PackBroken: If the pack bytes are not a readable pack
        """
        if config.data.Publish:
            # generating a workspace that cannot reach its mirror and reporting
            # success would hide the gap: the config is refused instead
            remotes = ', '.join(sorted(config.data.Publish))
            raise ConfigError(
                f'The publication of a git-over-cdn config is not implemented yet, '
                f'the run can only generate the workspace: remove Publish to run it, '
                f'remotes="{remotes}", file="{config.file}"')
        logger.hr('Generate', level=1)
        if dry_run:
            logger.info(f'Config "{config.file}": dry run, the generation is skipped')
            return None
        return await trio.to_thread.run_sync(_generate, config)


def _generate(config):
    """
    Generate one generation of the repo: the zips, the info, the manifest and
    the barrier.

    Args:
        config (GitOverCdnConfig): The config of the repo

    Returns:
        LatestInfo: The version the barrier now names

    Raises:
        RunDirError: If env.PROJECT_ROOT is not a run directory
        GitPackError: If git fails on a pair
        PackBroken: If the pack bytes are not a readable pack
        OSError: If a file cannot be written
    """
    repo = PackRepo(config.data).run()
    gen = Repo(repo, config.data)
    gen.run()
    return gen.commit()
