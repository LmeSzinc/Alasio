"""
The update pack of one version pair, built from the memory to the disk once.

An update pack is the zip a client downloads to move from one commit to the
latest one. It holds two members, the pack of the range `latest ^ old` and its
idx, which is exactly what `git fetch` would send and exactly what a client
unpacks into `.git/objects/pack/`.

The build runs in memory: `GitPackTool.pack()` collects `pack-objects
--stdout`, `GitPackTool.idx()` derives the index from those bytes, and the zip
is the only file the step writes. Nothing is staged on the disk, so a failed
build leaves no half artifact behind, and the atomic write leaves at most a
tmp file of the interrupted write, which the cleanup of the run removes.

A written zip is not read back. The pack comes from git for this very pair, so
an artifact this run built is correct by construction; reading a zip is the
judgement of a file already on the disk (PackIdxZipReader), made where a run
decides to keep one, and the proof that the writer produces a readable archive
belongs to the tests.

The zip is deterministic: both members carry the commit time of the latest
version and a fixed metadata, never the clock of the machine that runs the
build. The pack bytes themselves are not stable between two builds (git
searches deltas on several threads), so the identity of an artifact is the pair
of commits and the zip on the disk, never the bytes of a pack.

Usage:
    from alasio.deploy_dev.git_over_cdn.pack_git import GitPackTool
    from alasio.deploy_dev.git_over_cdn.repo_pack import RepoPack

    tool = GitPackTool(base.repo.path)
    RepoPack(base, tool).run()
"""

from alasio.deploy_dev.git_over_cdn.pack_zip import PackIdxZipWriter
from alasio.logger import logger


class RepoPack:
    """
    Build the artifact of one version pair: pack -> idx -> zip.

    The pack and the idx are bytes in memory; only the zip is written, and it
    is written atomically. The published folder holds zips only: the pack and
    the idx live inside the zip, so a client downloads exactly two files' worth
    of bytes in one request.

    The step keeps no result: the zip on the disk is the artifact, and the
    touch record of the base is the list of them. Every zip this step handles
    is touched, so the cleanup of the base keeps it.
    """

    def __init__(self, base, tool):
        """
        Args:
            base (GitOverCdnBase): Workspace, window and the touch record
            tool (GitPackTool): Runner of pack-objects and the idx builder
        """
        self.base = base
        self.tool = tool

    def build(self, old):
        """
        Build the artifact of one pair, in memory up to the zip.

        Order: pack(want=latest, have=old) -> bytes, idx(pack) -> bytes, then
        one ZIP_STORED archive of the two members (pack-{latest}.pack and
        pack-{latest}.idx) written to base.zip_file(old) with
        PackIdxZipWriter, which replaces the target atomically. The pack is
        validated by idx() before anything is written, so a thin or broken pack
        never reaches the disk.

        The zip is touched only after it is written: the touch record declares
        the files of the generation, and a file that never reached the disk is
        not one of them. A build that fails at any step therefore leaves the
        zip untracked, and the cleanup of the base removes the tmp file of the
        interrupted write.

        Args:
            old (str): Old version sha1, the side a client updates from

        Returns:
            None

        Raises:
            GitPackError: If git fails
            PackNotSelfContained: If git answers a thin pack
            PackBroken: If the pack bytes are not a readable pack
            OSError: If the zip cannot be written or replaced
        """
        latest = self.base.latest_commit
        file = self.base.zip_file(old)
        pack = self.tool.pack(want=latest, have=old)
        idx = self.tool.idx(pack)
        logger.info(f'Writing update pack: {old} -> {latest}, "{file}"')
        PackIdxZipWriter(file, latest, self.base.zip_time).write(pack, idx)
        self.base.touch(file)

    def run(self):
        """
        Build the artifact of every old version of the window.

        The window comes from base.lookback_commit; every old version gets its
        zip, and every built zip is touched, so the set of the run is exactly
        base.touched(). Built zips are logged with their position in the
        window, so the progress of a run with many versions is visible.

        Returns:
            None

        Raises:
            GitPackError: If git fails on a pair
            PackNotSelfContained: If git answers a thin pack
            PackBroken: If the pack bytes are not a readable pack
        """
        latest = self.base.latest_commit
        lookback = self.base.lookback_commit
        total = len(lookback)
        logger.info(
            f'Generating update packs of "{self.base.workspace.name}": '
            f'{total} versions, latest={latest}')
        for index, old in enumerate(lookback, start=1):
            logger.info(f'[{index}/{total}] Packing update pack from {old}')
            self.build(old)
        logger.info(
            f'Update packs of "{self.base.workspace.name}" generated: '
            f'{total} versions, latest={latest}')
