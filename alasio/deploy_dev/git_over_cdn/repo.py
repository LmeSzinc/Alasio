"""
Generate one generation of a repo: the update packs, the info, the manifest and
the barrier.

One run generates one workspace, the folder of the repo in the pack folder of
the run directory:

    {run directory}/pack/{Author}_{Repo}_{Branch}/

The steps are one module each, and this module is the flow itself: it runs them
in the order their results depend on each other, and it publishes the version
only when everything is on the disk.

    1. every pair of the window gets its update pack, kept when the zip on the
       disk proves itself or built by git (see repo_pack)
    2. {latest}/info.json, the audit summary of the version (see repo_latest)
    3. manifest.json, the contract of the generation, whose checksum is
       the SHA-1 of the barrier bytes (see pack_server.manifest.ManifestWriter)
    4. latest.json, the barrier a client switches version at (see repo_latest)
    5. every file of the workspace the run did not touch is removed (see
       WorkspaceCleanup of the base)

The split is not cosmetic. Steps 1 and 2 leave the previous generation serving:
latest.json still names the previous version, and a client that reads it finds
the zips it named. latest.json is the last file of the generation to land on the
disk, so a client that reads a new commit always finds the info, the manifest
and every zip it needs. A failed run therefore keeps the channel on the version
it served before, and the next run starts over: the atomic writes never leave a
truncated file at a final path.

The clone is an input of the flow: the caller clones and fetches it (PackRepo of
the pack server) and passes it in, and nothing here writes to it.

Usage:
    from alasio.deploy_dev.pack_server.pack_repo import PackRepo
    from alasio.deploy_dev.git_over_cdn.repo import Repo

    repo = PackRepo(config.data).run()
    gen = Repo(repo, config.data)
    gen.run()        # the zips, kept or built
    gen.commit()     # info, manifest, barrier and the cleanup
"""

from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.pack_git import GitPackTool
from alasio.deploy_dev.git_over_cdn.repo_latest import RepoLatest
from alasio.deploy_dev.git_over_cdn.repo_pack import RepoPack
from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.deploy_dev.pack_server.manifest import ManifestWriter
from alasio.ext.cache import cached_property
from alasio.ext.path.atomic import atomic_failure_cleanup
from alasio.logger import logger


class Repo:
    """
    The flow of one config: window -> update packs -> info -> manifest -> barrier.

    The instance is one run: it caches the window, the clock and the tool of it,
    so build a new instance for every run, the next run must see the new commits
    of the repo.

    Usage:
        gen = Repo(repo, config.data)
        gen.run()
        gen.commit()
    """

    def __init__(self, repo, config, tool=None):
        """
        Args:
            repo (GitRepo): Clone of the repo, read lazily by this module; it is
                an input of the flow, the caller cloned and fetched it
            config (GitOverCdnModel): Config of the repo
            tool (GitPackTool, optional): Runner of the git commands, e.g. one
                with a shorter timeout in a test. Defaults to None, one built
                from the clone of the base
        """
        self.repo = repo
        self.config = config
        self.tool = tool
        # the barrier of the generation, built here like every other step of
        # the flow: nothing of it is read until a step asks, and the record a
        # publication of this run hands to the upload is this object
        self.latest = RepoLatest(self.base)
        # whether run() completed, the precondition of commit(): a failed run
        # must not publish a version whose artifacts are incomplete
        self._generated = False

    @cached_property
    def base(self):
        """
        The workspace, the window and the touch record of the run.

        Returns:
            GitOverCdnBase: Base of the config, built once for the run

        Raises:
            ConfigError: If the workspace name is not a single safe path component
        """
        return GitOverCdnBase(self.repo, self.config)

    def _pack_tool(self):
        """
        The tool the build of this run uses.

        Returns:
            GitPackTool: The injected one, or one that runs git in the clone
        """
        if self.tool is not None:
            return self.tool
        return GitPackTool(self.base.repo.path)

    def run(self):
        """
        Build every artifact of the window.

        A pair whose zip proves itself is kept (see RepoPack.kept), so a run that
        changes nothing builds no pack: every existing zip is read once and
        proven from its own bytes, and no git command runs. Every pair of the
        window is touched, kept or built, and that declaration is what the
        cleanup of the commit keeps.

        The tmp files of an interrupted run are removed first, so a failed run
        does not leave them to the next generation. The manifest and the barrier
        are NOT written here: a failed run must keep serving the previous
        version.

        The artifacts are left on the disk, not on the instance: the touch
        record of the base is the list of them, and commit() reads it from
        there, the shape every step of the pack server has.

        Returns:
            None

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            GitPackError: If git fails on a pair
            PackNotSelfContained: If git answers a thin pack
            PackBroken: If the pack bytes are not a readable pack
        """
        self._generated = False
        check_run_dir()
        # the tmp files of an interrupted run are ours to clean up, the real
        # files of the previous run keep serving the clients
        atomic_failure_cleanup(self.base.workspace, recursive=True)
        RepoPack(self.base, self._pack_tool()).run()
        self._generated = True

    def plan(self):
        """
        Report what run() would keep and build, and write nothing.

        The clone is an input, so this reads it (the caller cloned it) and the
        answer is exact for the packs of the version pairs: kept() is the same
        check run() makes, on the same zip, so the two cannot disagree. Nothing
        under the workspace is written and no git command builds a pack.

        Returns:
            tuple[list[str], list[str]]: (kept, missing) old versions of the
                window, newest first

        Raises:
            RunDirError: If env.PROJECT_ROOT is not a run directory
            GitPackError: If git fails on a pair
        """
        check_run_dir()
        base = self.base
        latest = base.latest_commit
        lookback = base.lookback_commit
        pack = RepoPack(base, self._pack_tool())
        logger.info(
            f'Plan of update packs for "{base.workspace.name}": '
            f'{len(lookback)} versions, latest={latest}')
        kept = []
        missing = []
        for index, old in enumerate(lookback, start=1):
            exists = pack.kept(old)
            (kept if exists else missing).append(old)
            logger.info(
                f'[{index}/{len(lookback)}] '
                f'{"Kept" if exists else "Build"}: {old}')
        logger.info(
            f'Plan of update packs for "{base.workspace.name}": '
            f'{len(kept)} kept, {len(missing)} to build')
        return kept, missing

    def commit(self):
        """
        Write the info, the manifest and the barrier, then clean by touch.

        Order: {latest}/info.json -> manifest.json -> latest.json ->
        base.cleanup.run(). The manifest's checksum is the SHA-1 of the barrier
        bytes, so the manifest goes first; the barrier is the last file of the
        generation, so a client that reads a new commit finds the info, the
        manifest and every zip it names.

        base.cleanup.run() removes everything the run did not touch: the folder
        of the previous version, a zip that left the window, a tmp file of an
        interrupted write. It runs last and only on a successful commit, so the
        previous generation keeps serving a run that fails.

        Returns:
            LatestInfo: The version the barrier now names

        Raises:
            RuntimeError: If run() was not called
            OSError: If a file cannot be written, or a zip of the window is not
                on the disk
        """
        if not self._generated:
            raise RuntimeError('Repo.run() must be called before Repo.commit()')
        base = self.base
        latest = self.latest
        logger.hr('Version info', level=2)
        latest.write_info()
        # the contract of the generation, before the barrier it names: the
        # checksum is taken from the barrier bytes the next step writes, so the
        # manifest may attest a file that is not on the disk yet
        logger.hr('Manifest', level=2)
        ManifestWriter(
            base,
            latest=latest,
        ).run()
        logger.hr('Latest info', level=2)
        latest.run()
        logger.hr('Stale files', level=2)
        base.cleanup.run()
        self._generated = False
        logger.info(f'Repo "{base.workspace.name}" committed')
        return latest.info
