"""
Generate the packs of the repo tree (step 2).

The repo tree is the mod a client runs: its packs are the files of the version,
encoded by the pack encoder of the library (see alasio.deploy_dev.pack). Every
version of the window gets a folder of its own:

    {workspace}/packrepo/{commit}/full.pack
    {workspace}/packrepo/{commit}/update_{old}.pack

Only the latest commit has a full pack, the rule the git flow keeps for the
latest comment: a client downloads the full pack of the version it updates to
once and updates with update packs afterwards, so an old version only needs an
update path to the latest one.

The full pack of the version carries the generated files of the tree: the
history of the version, and the dependency snapshot of repo_dep encoded as
.pack/packdep.pack. The snapshot is an input of the version besides the commit:
a pack of an earlier run that was built from another snapshot carries other
bytes, and is written again, see pack_check.write_pack.

Every pack is encoded and compared with the file on the disk, see
pack_check.write_pack: a file that already holds the bytes of the pack is left
as it is, every other file is written again. The bytes are the whole identity
of a pack: a file of another format, of another version pair, of another
snapshot, or one that cannot be read as a pack all differ in their bytes.

The version is not published here: repo_latest writes packrepo/latest.pack
after every pack of the version is on the disk, it is the barrier a client
sees the version switch at. An error of a pack build is raised to the caller:
the previous latest.pack keeps serving the clients and the next run starts
over, the atomic writes never leave a truncated pack at its final path.

Usage:
    from alasio.deploy_dev.pack_server.repo_base import RepoBase
    from alasio.deploy_dev.pack_server.repo_dep import RepoDep
    from alasio.deploy_dev.pack_server.repo_pack import RepoPack

    base = RepoBase(repo, config.data)
    pack = RepoPack(base, dep)
    pack.run()
"""

from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.deploy_dev.pack.pack_update import PackUpdate
from alasio.deploy_dev.pack_server.pack_check import pack_changed, write_pack
from alasio.ext.cache import cached_property
from alasio.logger import logger


class RepoPack:
    """
    Generate the packs of the repo tree, see the module docstring.

    Usage:
        pack = RepoPack(base, dep)
        pack.run()
        pack.pack      # the encoder, the input of repo_latest
    """

    def __init__(self, base, dep):
        """
        Args:
            base (RepoBase): Workspace and declarations of the repo
            dep (RepoDep): The dependency packs of the run after its run(), the
                published snapshots are encoded into packdep by PackFull when
                the version extras are built
        """
        self.base = base
        self.dep = dep
        # the pack of the last run(), the input of repo_latest: latest.pack is
        # written only from a completed run. The run encodes the full pack of
        # the version, so kept_checksum stays None and latest.pack takes the
        # checksum the encoder cached, see PackEncodeBase.latest_pack
        self.pack = None
        self.kept_checksum = None
        # whether run() completed, the precondition of commit()

    @cached_property
    def version_folder(self):
        """
        Folder of the packs of the latest version: {packrepo}/{commit}

        Returns:
            PathStr: Absolute path of the folder
        """
        return self.base.packrepo_folder.joinpath(self.base.latest_commit)

    @cached_property
    def full_pack_file(self):
        """
        File of the full pack of the latest version: {version folder}/full.pack

        Returns:
            PathStr: Absolute path of the file
        """
        return self.version_folder.joinpath('full.pack')

    def run(self):
        """
        Generate the packs of the latest version.

        Writes the full pack of the latest commit and an update pack from every
        lookback commit to it. Every pack is encoded and compared with its file,
        see pack_check.write_pack: the packs whose bytes the disk already holds
        are left as they are, the others, including the packs of a changed (or
        removed) dependency snapshot, are written again.

        latest.pack is not written here: repo_latest writes it after every pack
        of the version is on the disk, and uses it as the publication barrier
        of the version.

        Raises:
            ValueError: If the repo has no branch to pack, or a pack fails to
                build
        """
        self.pack = None
        self.kept_checksum = None
        latest = self.base.latest_commit
        # the lookback commits are computed before the packs are built: it
        # also reads the repo index the pack encoder looks the objects up in,
        # see PackRepoLookback
        lookback = self.base.lookback_commit
        logger.info(
            f'Generating packs of "{self.base.workspace.name}": '
            f'{len(lookback) + 1} versions, latest={latest}'
        )

        # the pack of the latest version is shared by every update pack, its
        # index pack and its encodings are cached on it, see PackUpdate
        pack = PackFull(self.base.repo, latest, dep_gen=self.dep)

        # 1. the full pack of the latest commit, the only full pack
        kept_checksum = self._write_full_pack(pack)
        # 2. an update pack from every lookback commit to the latest one
        self._write_update_packs(pack)
        # the inputs of repo_latest: latest.pack is written only after both
        # steps above completed
        self.pack = pack
        self.kept_checksum = kept_checksum
        logger.info(f'Packs of "{self.base.workspace.name}" generated, latest={latest}')

    def plan(self, published=None, pending=()):
        """
        Report every pack of the version, and write nothing.

        The decision is the one run() makes, on the same files and with the same
        check: a pack is encoded and compared with its file (see
        pack_check.pack_changed), nothing of the encoding is written. A pack of
        another version, of another format, of another snapshot or a file that
        holds no pack is therefore reported as written, not as kept.

        The snapshot of the dependencies is an input of the version besides the
        commit: when a channel of the run has no target full pack, the run
        builds it, and the record of the version is only known then. Every pack
        of the version is reported as written in that case, and the note says
        which channels are pending (see repo_dep.RepoDep.plan).

        Args:
            published (dict[str, tuple[str, str]]): The snapshot of the
                channels whose target full pack is on the disk, the answer of
                RepoDep.plan(). Defaults to None, no channel
            pending (Iterable[str]): Names of the channels whose target full
                pack would be written, the answer of RepoDep.plan(). Defaults
                to (), every channel is on the disk

        Returns:
            tuple[list[str], list[str]]: (kept, missing) '/'-separated paths of
                the files that are on the disk and of the files a run would
                write, relative to the workspace
        """
        self.pack = None
        self.kept_checksum = None
        latest = self.base.latest_commit
        lookback = self.base.lookback_commit
        total = len(lookback)
        logger.info(
            f'Plan of the packs of "{self.base.workspace.name}": '
            f'{total + 1} versions, latest={latest}')

        # the pack of the latest version is the input of every kept check, the
        # same way run() builds it once and shares it
        self.dep.published = {} if published is None else published
        pack = PackFull(self.base.repo, latest, dep_gen=self.dep)
        pending = list(pending)
        unknown = bool(pending)
        if unknown:
            # a run writes the snapshot from the packs it builds, so every pack
            # of the version that carries it is written again
            logger.info(
                f'The dependency snapshot is not final, the channels '
                f'{", ".join(pending)} have no target full pack on the disk: '
                f'every pack of the version is planned as written')

        kept = []
        missing = []
        written = 0
        file = self.full_pack_file
        if unknown or pack_changed(file, pack):
            logger.info(f'Would write full pack: "{file}"')
            missing.append(str(file))
            written += 1
        else:
            logger.info(f'Full pack exists, skipped: "{file}"')
            kept.append(str(file))

        for index, old in enumerate(lookback, start=1):
            file = self.version_folder.joinpath(f'update_{old}.pack')
            if not unknown and not pack_changed(
                    file, PackUpdate(pack, old, old_dep=self.dep.published_of(old))):
                logger.info(f'[{index}/{total}] Update pack exists, skipped: "{file}"')
                kept.append(str(file))
                continue
            logger.info(f'[{index}/{total}] Would pack update pack from {old}')
            logger.info(
                f'Would write update pack: {old} -> {pack.current_version}, "{file}"')
            missing.append(str(file))
            written += 1

        logger.info(
            f'Plan of the packs of "{self.base.workspace.name}": '
            f'{len(kept)} kept, {written} to write')
        return kept, missing

    def _write_full_pack(self, pack):
        """
        Write the full pack of the latest version to the version folder.

        The pack is encoded and compared with its file, see
        pack_check.write_pack: a file of an earlier run that already holds the
        bytes of the pack is left as it is, every other file is written again.

        Args:
            pack (PackFull): Pack of the latest version

        Returns:
            bytes | None: None, latest.pack takes the index pack checksum the
                encoder cached while it emitted the index section, see
                PackEncodeBase.latest_pack
        """
        file = self.full_pack_file
        self.base.touch(file)
        if write_pack(file, pack):
            logger.info(f'Writing full pack: "{file}"')
        else:
            logger.info(f'Full pack exists, skipped: "{file}"')
        return None

    def _write_update_packs(self, pack):
        """
        Write the update pack of every lookback commit to the version folder.

        An update pack is encoded and compared with its file like the full
        pack, see pack_check.write_pack. Every update pack is logged with its
        position in the lookback window, so the overall progress of a run with
        many lookback commits is visible.

        Args:
            pack (PackFull): Pack of the latest version, shared by every update
                pack
        """
        commit_list = self.base.lookback_commit
        total = len(commit_list)
        for index, old in enumerate(commit_list, start=1):
            file = self.version_folder.joinpath(f'update_{old}.pack')
            self.base.touch(file)
            update = PackUpdate(pack, old, old_dep=self.dep.published_of(old))
            if not write_pack(file, update):
                logger.info(f'[{index}/{total}] Update pack exists, skipped: "{file}"')
                continue
            logger.info(f'[{index}/{total}] Packing update pack from {old}')
            logger.info(f'Writing update pack: {old} -> {pack.current_version}, "{file}"')
