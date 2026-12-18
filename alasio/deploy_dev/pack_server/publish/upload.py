"""
The publication of one generation of a workspace to every remote it names.

`GenerationRun` is the shared core: a workspace, the remotes of a config, and the
record of the generation that names its barrier (see repo_latest.LatestRecord).
It reads the local generation once (see local.py) and drives one `ChannelUpload`
per remote (see channel.py). A remote that fails is reported and the run
continues with the next one: an unreachable mirror must not stop the publication
to the others.

`UploadRun` is the pack server's entry to that core: a `PackRepoConfig` names the
workspace and the remotes, and the record defaults to the barrier the workspace
holds, so a config can publish what another machine generated. The git-over-cdn
server builds a `GenerationRun` with the record of its own generation, see
git_over_cdn/run.py.
"""

from alasio.deploy_dev.pack_server.model import ConfigError, require_valid
from alasio.deploy_dev.pack_server.publish.channel import STATUS_FAILED, ChannelUpload, UploadResult
from alasio.deploy_dev.pack_server.publish.common import PublishError, PublishRunError
from alasio.deploy_dev.pack_server.publish.drivers import create_store
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration
from alasio.deploy_dev.pack_server.repo_base import PACK_FOLDER, PACKREPO_FOLDER
from alasio.deploy_dev.pack_server.repo_latest import LATEST_FILE, RepoLatest
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.logger.utils import stringify_event


class GenerationRun:
    """
    One generation of one workspace, on every remote of its config.

    A remote that fails is logged and reported, and the run continues with the
    next one: an unreachable mirror must not stop the publication to the others.
    A pair that is skipped (a generation that is not complete) is not a failure.

    The run takes no lock of the channel: the entry point that runs the whole
    channel holds it, see publish/lock.py. The caller keeps it across the
    generation and this publication, which is the whole reason the lock exists;
    a caller that publishes a workspace on its own wraps this run in a
    ChannelLock itself, so the workspace is never read halfway through a
    generation.

    Usage:
        run = GenerationRun(workspace, config.data.Publish, latest)
        with ChannelLock(workspace.name).locked():
            results = await run.run(dry_run=False)
    """

    def __init__(self, workspace, remotes, latest, client=None, concurrency=None, source=''):
        """
        Args:
            workspace (str | PathStr): Folder of the channel,
                {run directory}/pack/{Author}_{Repo}_{Branch}
            remotes (Dict[str, RemoteConfig]): The remotes of the config, keyed
                by a name of the operator's choice
            latest (LatestRecord): The barrier of the generation, a RepoLatest:
                its file is the barrier key of the workspace, and its version
                and checksum are the identity the contract must carry
            client (httpx2.AsyncClient): Client the stores send their requests
                with, e.g. the in-process client of a test. Its lifetime belongs
                to the caller. Defaults to None: every store creates its own
            concurrency (int): Overrides the config value, for a test that wants
                a deterministic order. Defaults to None
            source (str): The config a message names, '' for a run built by hand.
                Defaults to ''
        """
        self.workspace = PathStr.new(workspace)
        self.remotes = remotes
        self.latest = latest
        self.client = client
        self.concurrency = concurrency
        self.source = source
        # the local generation, read once for every remote of the channel:
        # the first mirror reads it, the others find the slots already filled
        self.local = LocalGeneration(self.workspace, latest)

    async def run(self, remotes=None, dry_run=False):
        """
        Publish the generation to every selected remote.

        Args:
            remotes (Iterable[str]): Remote names to publish to, None for every
                remote of the config. Defaults to None
            dry_run (bool): Print the plan and write nothing. Defaults to False

        Returns:
            list[UploadResult]: One result per remote, in the order of the Publish map

        Raises:
            ConfigError: If a requested remote is not in the config
            PublishRunError: If at least one remote failed
        """
        selected = self._select_remotes(remotes)

        results = []
        failed = []
        logger.hr('Upload', level=1)
        for name in selected:
            remote = self.remotes[name]
            concurrency = self.concurrency or remote.Concurrency
            result = await self._one(name, remote, concurrency, dry_run)
            results.append(result)
            if result.status == STATUS_FAILED:
                failed.append((result.channel, result.remote, result.reason))
        if failed:
            raise PublishRunError(failed)
        return results

    async def _one(self, name, remote, concurrency, dry_run):
        """
        Publish the workspace to one remote, catching what it raises.

        Args:
            name (str): Name of the remote
            remote (RemoteConfig): The configured remote
            concurrency (int): Concurrent puts
            dry_run (bool): Print the plan and write nothing

        Returns:
            UploadResult: The result of the pair

        Raises:
            ConfigError: If the remote is not usable. It is not a failed pair:
                the run stops at once, because another attempt cannot fix a
                configuration
        """
        logger.hr(f'Publish {self.workspace.name} -> {name}', level=2)
        store = None
        try:
            store = create_store(
                name, remote, self.workspace.name, client=self.client,
                concurrency=concurrency)
            upload = ChannelUpload(
                self.local, store, remote_name=name, grace=remote.GraceSeconds,
                concurrency=concurrency)
            return await upload.run(dry_run=dry_run)
        except ConfigError:
            raise
        except PublishError as e:
            return self._failed(name, stringify_event(e))
        except Exception as e:  # noqa: BLE001 - one pair must not stop the run
            logger.exception(f'[{name}] {self.workspace.name}: publish failed')
            return self._failed(name, stringify_event(e))
        finally:
            if store is not None:
                await store.aclose()

    def _failed(self, name, reason):
        """
        Log a failure and build its result.

        Args:
            name (str): Name of the remote
            reason (str): Why it failed

        Returns:
            UploadResult: The failed result
        """
        logger.error(f'[{name}] {self.workspace.name}: {reason}')
        return UploadResult(
            channel=self.workspace.name, remote=name, status=STATUS_FAILED, reason=reason)

    def _select_remotes(self, remotes):
        """
        The remotes this run publishes to, in the order the config names them.

        Args:
            remotes (Iterable[str]): Remote names of the call, None for every
                remote of the config

        Returns:
            list[str]: Names of the remotes, in the order of the Publish map

        Raises:
            ConfigError: If a requested remote is not in the config
        """
        configured = self.remotes
        if not remotes:
            return list(configured)
        wanted = set(remotes)
        unknown = sorted(wanted - set(configured))
        if unknown:
            where = f' of "{self.source}"' if self.source else ''
            raise ConfigError(
                f'No remote named {", ".join(unknown)} in Publish{where}')
        return [name for name in configured if name in wanted]


class UploadRun(GenerationRun):
    """
    The workspace of one pack server config, on every remote it names.

    The run reads the config and hands its workspace and remotes to
    GenerationRun. The record is the barrier the workspace holds unless the
    caller passes the record of the generation that just ran: publishing a
    workspace does not need its generator, and a generation does not need to be
    read back from the disk it just wrote.

    Usage:
        config = PackRepoConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
        with ChannelLock(config.data.workspace_name).locked():
            results = await UploadRun(config).run(dry_run=False)
    """

    def __init__(self, config, latest=None, client=None, concurrency=None):
        """
        Args:
            config (PackRepoConfig): The config of the repo to publish
            latest (LatestRecord, optional): The record of the generation that
                just ran. None to read the barrier the workspace holds, see
                RepoLatest. Defaults to None
            client (httpx2.AsyncClient): Client the stores send their requests
                with. Defaults to None: every store creates its own
            concurrency (int): Overrides the config value. Defaults to None
        """
        # the run must not publish the defaults a typo fell back to
        require_valid(config)
        self.config = config
        workspace = PathStr.new(env.PROJECT_ROOT).joinpath(PACK_FOLDER).joinpath(
            config.data.workspace_name)
        if latest is None:
            # publishing a workspace does not need its generator: the barrier
            # the workspace holds is the record of its generation, and the only
            # default a record of this server ever has
            latest = RepoLatest(
                workspace.joinpath(PACKREPO_FOLDER).joinpath(LATEST_FILE))
        super().__init__(
            workspace, config.data.Publish, latest,
            client=client, concurrency=concurrency, source=config.file)

    async def run(self, remotes=None, dry_run=False):
        """
        Publish the workspace to every selected remote.

        Args:
            remotes (Iterable[str]): Remote names to publish to, None for every
                remote of the config. Defaults to None
            dry_run (bool): Print the plan and write nothing. Defaults to False

        Returns:
            list[UploadResult]: One result per remote, in the order of the Publish map

        Raises:
            ConfigError: If a remote of the config is not usable, or a
                requested remote is not in the config
            PublishRunError: If at least one remote failed
        """
        # the config is read by the caller, and a file edited after that read is
        # not one this run may publish with
        require_valid(self.config)
        return await super().run(remotes=remotes, dry_run=dry_run)
