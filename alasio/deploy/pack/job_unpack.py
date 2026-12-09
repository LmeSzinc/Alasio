import trio

from alasio.deploy.pack.decode_base import PackDecodeBase
from alasio.deploy.pack.job_base import JobBase, PendingFile
from alasio.deploy.pack.pack_model import IdxInfo
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.ext.path.atomic import atomic_write, file_write
from alasio.logger import logger


class UnpackJob(JobBase):
    """
    A full pack unpack task.

    Unpacking is a local rebuild: the working tree is rebuilt from the
    full pack data passed in __init__, the leftover files of the old
    version (recorded in the old local index pack and in the job file of
    a previous run, see residue_fileinfo(), not in this pack) are
    removed, the new index pack (index.pack in the ledger folder of the
    target) is replaced last. No server is involved. The pack data is
    passed in __init__; the caller stores it to the job file
    ({ledger}/workspace/job.pack) with write() before unpacking, so the
    flow leaves a record of what it applies. A run never works from an
    old job file: it re-derives every file and cleans the workspace up
    when it fully succeeded (the tmp files of a failed run are reused by
    content, see TmpManager).

    All files unpack into the root of the target; the pack area paths
    of the pack (.pack/**) resolve inside the ledger folder of the
    target, see JobBase.localize(). The unpack flow follows the draft
    in PackEncodeBase:

    1. unpack() reads the old local index pack, writes the index
       section to {ledger}/workspace/new_index.tmp and decompresses
       all files to {ledger}/workspace/{size}_{sha1}_{rank}.tmp,
       real files are untouched. The records are checked in parallel by
       the thread pool (see JobBase.VALIDATE_BATCH), the results are
       collected in record order. The tmp files are named by the tmp
       manager of the workspace (the rank is the occurrence index of
       the content among the records that need a tmp file, see
       TmpManager), so a leftover
       tmp file of an interrupted run is found again and reused. The
       leftover files of the old version, recorded in the old index but
       not in this pack, are appended as deleted markers, and the new
       index pack is committed last by replace_index() when every data
       file landed: an interruption during replace() leaves the old
       index pack in place, so a resumed run still computes the
       leftover deletion list from it. Files that exist and pass the
       size + sha1 check are skipped, leftover tmp files that pass the
       check are reused.
    2. replace() moves every tmp file to the target path atomically,
       removes the deleted markers and commits the new index pack last,
       see JobBase.replace(). Real file operations only start
       after every tmp file is ready, so an interruption never leaves a
       half-mixed set of old and new files.
    3. cleanup() cleans {ledger}/workspace atomically: the folder is
       renamed first, then removed slowly, so an interrupted cleanup
       never leaves a workspace that looks unfinished.

    On failure the workspace is kept for the next run to resume from
    (the job file and the tmp files written so far): errors during
    write() and unpack() are safe, no real file was written, errors
    during replace() leave partially replaced files that the resumed
    run repairs. The workspace is cleaned up only when every file
    landed and the new index pack was committed, see run().

    Note: the exclusive lock of the target ledger (the lock file, see
    DeployJob.locked()) is held by DeployJob around the whole update
    flow (full pack, update pack and file check); a direct user of
    this job must take it itself.
    """

    def __init__(self, data, root=None, name=''):
        """
        Args:
            data (bytes | PackDecodeBase): Full pack data: the validated
                decoder of ServerFile.get_full_pack() (reused as it is, the
                pack is not decoded a second time), raw bytes, which
                unpack() decodes and validates, or an object of the same
                shape over a pack already in memory (see
                alasio.deploy_dev.pack_server.repo_export.PackFullView)
            root (str, optional): Folder to update. Defaults to None,
                env.PROJECT_ROOT
            name (str, optional): Ledger key of the target. Defaults to
                '', the project tree target
        """
        if isinstance(data, (bytes, bytearray, memoryview)):
            self._decoder = None
        else:
            # a decoder: the validated pack of a download, or a view over the
            # encoder of a pack this run wrote. Its data is the serialized
            # pack, empty when the pack is not assembled in the memory (the
            # job file is the caller's to skip then)
            self._decoder = data
            data = data.data
        super().__init__(data, root=root, name=name)

    async def run(self):
        """
        Execute the full unpack flow.

        Writes the job file first, then unpacks and replaces all files. The job is async like
        every job (see JobBase.run()): its local phases run in a
        worker thread phase by phase, so the event loop stays
        responsive. On failure the workspace is kept so the next run
        resumes the job: errors during write() and unpack() are safe
        because no real file was written and are logged as warning,
        errors during replace() leave partially replaced files and are
        logged as error. The workspace is cleaned up only when every
        file landed and the new index pack was committed.

        Returns:
            bool: True if every file is unpacked, False otherwise
        """
        try:
            # the records of the job file of a previous run join the
            # deletion base: read them before write() replaces it
            await trio.to_thread.run_sync(self._warm_residue)
            await self.tmp_manager_init()
            await trio.to_thread.run_sync(self.write)
            logger.info(f'Unpacking data to {self.described_target}')
            await trio.to_thread.run_sync(self.unpack)
        except Exception as e:
            # no real file was written: the workspace (the job file
            # and the tmp files written so far) is kept as the resume
            # base of the next run
            logger.warning(f'Failed to unpack: {e}, keeping the workspace for the next run')
            return False
        try:
            logger.info(f'Replacing files to {self.described_target}')
            await trio.to_thread.run_sync(self.replace)
        except Exception as e:
            # real files may be partially replaced, the workspace is
            # kept for the next run to resume and repair the targets
            logger.error(f'Failed to replace file: {e}, keeping the workspace for the next run')
            return False
        # every file landed and the new index pack is committed: the
        # workspace is done, clean it up atomically
        await trio.to_thread.run_sync(self.cleanup)
        logger.info(f'Unpack done')
        return True

    def write(self):
        """
        Write the data to the job file, so that the flow leaves a record
        of what it applies: the next run takes the records of a failed
        flow as an extra deletion base (see residue_fileinfo()) and may
        reuse the data instead of computing or downloading it again.

        The job file lives in the workspace, it is written atomically: a
        killed process leaves the previous content (or none) instead of a
        truncated file, and the leftovers of the interrupted write are
        removed by the tmp manager of the next run (TmpManager).
        """
        atomic_write(self.job_file, self._data)

    def unpack(self):
        """
        Prepare all files in the workspace, real files are untouched.

        Writes the index section to {ledger}/workspace/new_index.tmp and
        decompresses every file to
        {ledger}/workspace/{size}_{sha1}_{rank}.tmp, filling self.pending
        with the changes to apply in replace_data(). The old local index
        pack is read first: files recorded in it but not in this pack
        are the leftover files of the old version, removed by
        replace_data() like the deleted markers; the records of the job
        file of a previous run are taken as a second base (see
        residue_fileinfo()), so a file that only an intermediate version
        has - it is in neither the index nor this pack - is removed too.
        A target file whose
        content matches the record only after converting its EOL is
        written to the tmp file with the converted content, no
        decompression is needed. The new index pack is committed last
        by replace_index() when every data file landed: an
        interruption during replace() leaves the old index pack in
        place, so a resumed run still computes the leftover deletion
        list from it.

        The records are checked in parallel: every record is one job of
        the thread pool, queued in pack order and weighed by batch_size()
        (see VALIDATE_BATCH), so the queued records are sent to the pool
        every round of the pack. The tasks share the tmp manager of the
        run, which is thread safe (see TmpManager), and change no state of
        the job: each task returns the change its record needs and the
        results are collected here in submission order, so self.pending
        keeps the order of the pack whatever worker finished first.
        """
        decoder = self._decoder
        if decoder is None:
            decoder = PackDecodeBase(self._data)
            decoder.validate()
        # rewrite the pack area paths of the pack into the ledger
        # folder of the target before any comparison
        self.localize(decoder)
        # the full pack records every file of the new version, the
        # emptiness base of replace_data()
        self.new_fileinfo = decoder.fileinfo
        # the old index is read before the new index pack replaces it,
        # and it joins the records of the job file of a previous run
        # (read before this run replaced it): a file that only an
        # intermediate version has is in neither base alone
        old_fileinfo = {**self.old_fileinfo, **self.residue_fileinfo}

        # unpack index
        index_tmp = self.workspace.joinpath(self.NEW_INDEX)
        index_pack = decoder.extract_index_pack()
        current = self._read_current(index_tmp)
        if not current.exist or current.data != index_pack:
            file_write(index_tmp, index_pack)

        # unpack files, every record is one job of the thread pool
        batch = THREAD_POOL.batch_jobs(self.VALIDATE_BATCH)
        for path, info in decoder.fileinfo.items():
            batch.submit(self._unpack_file, path, info, decoder, size=self.batch_size(info))
        pending = self._wait_jobs(batch)

        # the leftover files of the old version, recorded in the old
        # index but not in this pack
        pending += self._leftover_deletions(old_fileinfo, decoder.fileinfo)
        self.pending = pending
        # the new index pack is the commit record of the flow, not a
        # data file of pending: replace_index() commits it after every
        # data file, see the docstring
        self.pending_index = PendingFile(info=IdxInfo(path=self.index_rel), tmp=index_tmp)

    def _unpack_file(self, path, info, decoder):
        """
        Prepare one record of unpack() in the thread pool.

        The task reads the target of its own record and writes the tmp file
        of its own record only: the tmp file names come from the thread safe
        tmp manager of the run (see TmpManager), so the workers of a batch
        never write the same file, and the decoder is read only (see
        catfile()). No state of the job is touched: the change the record
        needs is returned and collected by the caller in record order.

        Args:
            path (str): Path of the record, local namespace of the target
            info (IdxInfo): Record to unpack
            decoder (PackDecodeBase): Decoder of the pack, the content of
                the records

        Returns:
            PendingFile: The change the record needs, None when its target
                already matches the record
        """
        if info.edit == 2:
            # deleted marker, its target is removed in replace()
            return PendingFile(info=info, tmp='')
        target = self.root.joinpath(path)
        current = self._read_current(target)
        result = self._matches(info, current)
        if result.match and result.mode_matched:
            # the target file exists and passes the size + sha1 check
            # with the record mode: the record needs no tmp file and
            # applies for no tmp name
            return None
        # the record needs a tmp file, it applies for its name now
        tmp = self.tmp_file(path, info)
        if result.match:
            # only the mode differs, the content is verified:
            # write the current content to the tmp file, replace()
            # chmod-ed the target to the record mode
            if not self._matches(info, self._read_current(tmp)).match:
                file_write(tmp, current.data)
            return PendingFile(info=info, tmp=tmp, mode=info.mode_decoded)
        if result.match_data:
            # only the EOL differs, write the converted content
            # to the tmp file without decompressing
            file_write(tmp, result.match_data)
        elif not self._matches(info, self._read_current(tmp)).match:
            # decompress and write to the tmp file
            file_write(tmp, decoder.catfile(info))
        # the file is written by python with the default mode 666,
        # a 755 record is chmod-ed in replace()
        return PendingFile(
            info=info, tmp=tmp, mode=info.mode_decoded if info.mode == 1 else None)
