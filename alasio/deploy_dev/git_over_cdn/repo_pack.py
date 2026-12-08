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

import os

from alasio.deploy_dev.git_over_cdn.pack_zip import PackCheckError, PackIdxZipReader, PackIdxZipWriter
from alasio.deploy_dev.pack_server.progress import key_of, step
from alasio.git.file.exception import PackBroken
from alasio.git.file.packscan import pack_is_of_pair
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

    def kept(self, old):
        """
        Whether the zip of this pair is already on the disk, proven from itself.

        Two checks, both of the file and of the repo, never of a record of an
        earlier run: a clean CI directory behaves like a warm one and both
        answer the same.

        1. PackIdxZipReader proves the archive: the two members, their names
           and the SHA-1 chain of the pair. That is what the bytes of the zip
           can prove on their own;
        2. pack_is_of_pair proves the objects: the sha1 the idx names are
           exactly the objects the pack holds inside the range, read out of the
           pack itself.

        A zip that misses a proof is not an error: the answer is False and the
        caller builds it again, because the zip of a path is the output of this
        step and not an input of the run. That holds for a pair whose two
        members cannot be read as one object set either: PackBroken is caught
        here and answered False, never raised.

        The zip is touched only once it is proven: an artifact that is about to
        be rebuilt is not a file of the generation, and a touched file would
        survive the cleanup of the run even if the rebuild failed.

        Args:
            old (str): Old version sha1

        Returns:
            bool: True when the artifact is there and is the artifact of this
                pair, False when it has to be built
        """
        latest = self.base.latest_commit
        file = self.base.zip_file(old)
        try:
            reader = PackIdxZipReader(file, latest)
        except FileNotFoundError:
            return False
        except PackCheckError as e:
            logger.info(f'Update pack to rebuild: "{file}": {e}')
            return False
        try:
            matched = pack_is_of_pair(reader.pack_data, reader.idx_data, latest, old)
        except PackBroken as e:
            # a pair whose two members do not describe one object set is not a
            # pair: the artifact is rebuilt, the same as a mismatched one
            logger.info(f'Update pack to rebuild: "{file}": {e}')
            return False
        if not matched:
            logger.info(
                f'Update pack to rebuild: "{file}": the objects are not the range {latest} ^{old}')
            return False
        self.base.touch(file)
        return True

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
        zip, and every zip is touched, so the set of the run is exactly
        base.touched(). A pair whose zip passes kept() is not built, and both
        decisions are logged as one line each, numbered against the window: the
        progress of a run with many versions is visible while it runs.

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
        kept = 0
        built = 0
        for index, old in enumerate(lookback, start=1):
            if self.kept(old):
                self._report('SAME', old, index, total)
                kept += 1
                continue
            self._report('BUILD', old, index, total)
            self.build(old)
            built += 1
        logger.info(
            f'Update packs of "{self.base.workspace.name}" generated: '
            f'{total} versions, {kept} kept, {built} built, latest={latest}')

    def plan(self):
        """
        Report what run() would keep and build, and build nothing.

        The decision is the one of run(), made by the same check on the same
        files: a pair whose zip proves itself is reported as SAME with its size
        on the disk, a pair run() would build as BUILD with no size yet. The
        zips that are on the disk are touched, as run() touches them, so the
        cleanup of the base answers what a run would keep.

        Returns:
            tuple[list[str], list[str]]: (kept, missing) old versions of the
                window, newest first
        """
        lookback = self.base.lookback_commit
        total = len(lookback)
        logger.info(
            f'Plan of update packs for "{self.base.workspace.name}": '
            f'{total} versions, latest={self.base.latest_commit}')
        kept = []
        missing = []
        for index, old in enumerate(lookback, start=1):
            exists = self.kept(old)
            (kept if exists else missing).append(old)
            self._report('SAME' if exists else 'BUILD', old, index, total)
        logger.info(
            f'Plan of update packs for "{self.base.workspace.name}": '
            f'{len(kept)} kept, {len(missing)} to build')
        return kept, missing

    def _report(self, action, old, number, total):
        """
        Log one pair of the window as a line of the progress report.

        A zip on the disk is reported with its size, the size a client
        downloads; a zip that is about to be built has none yet, and the column
        stays empty so the keys of the report line up.

        Args:
            action (str): 'SAME' for a zip kept, 'BUILD' for one to build
            old (str): Old version sha1
            number (int): Position of the pair in the window
            total (int): Number of pairs of the window
        """
        file = self.base.zip_file(old)
        size = None
        if action == 'SAME':
            try:
                size = os.stat(file).st_size
            except OSError:
                # the zip vanished between its proof and this line: the report
                # says nothing about a size it does not have, and the cleanup
                # of the run keeps the path either way
                size = None
        step(action, key_of(self.base.workspace, file), size, number=number, total=total)
