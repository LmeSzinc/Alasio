import os
import stat
from hashlib import sha1
from itertools import chain
from typing import Optional

import trio
from msgspec import Struct

from alasio.deploy.pack.decode_base import PackDecodeBase, PackDecodeError
from alasio.deploy.pack.local_index import LocalIndex
from alasio.deploy.pack.local_side import LocalSide, LocalSideRepo
from alasio.deploy.pack.pack_model import IdxInfo
from alasio.deploy.pack.tmp_manager import TmpManager
from alasio.deploy.simple_pip.cleanup_folder import CleanupFolder
from alasio.ext import env
from alasio.ext.cache import InstanceCacheOperation, cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import (
    atomic_read_bytes, atomic_read_stat, atomic_remove, atomic_replace, atomic_rmtree, file_remove, folder_rmtree_empty
)
from alasio.ext.path.makedir import BatchMakedirs
from alasio.logger import logger


class CurrentFile(Struct):
    """
    Data and st_mode of a current file, read in one file open.

    exist is False if the file does not exist, data and mode are empty
    then.
    """
    # whether the file exists
    exist: bool
    # file content, empty if the file does not exist
    data: bytes
    # st_mode of the file, 0 if the file does not exist
    mode: int


class PendingFile(Struct):
    """
    A file change to apply in replace_data().

    The tmp file is moved to the target path, deleted records
    (edit == 2) have empty tmp, their targets are removed instead.
    mode is the mode to chmod the target to after the move, None when
    the mode is already correct: a file written by python with the
    default mode 666 is accepted by a 644 record as-is, a 755 record
    sets 0o755; a file whose mode differs from the record sets the
    record mode (644 or 755).
    """
    # record of the file to apply
    info: IdxInfo
    # tmp file path in the workspace, empty for deleted markers
    tmp: str
    # mode to chmod the target to, None when the mode is already correct
    mode: Optional[int] = None


class MatchResult(Struct):
    """
    Result of a file match check.

    match is True when the file matches the record as-is. When the
    file does not match only because its EOL differs from the record,
    match_data carries the content converted to the record EOL: the
    caller writes it to a tmp file and replaces the target without a
    download. match_data is empty when the file is missing, has the
    wrong content or cannot be fixed by converting the EOL.
    mode_matched is True when the file mode matches the record, it is
    only meaningful when match is True.
    """
    # whether the file matches the record as-is
    match: bool
    # content converted to the record EOL, empty when not fixable
    match_data: bytes = b''
    # whether the file mode matches the record, only meaningful when
    # match is True
    mode_matched: bool = True

    def __bool__(self):
        """
        Returns:
            bool: The match flag, so a result can be used as the old
                boolean return of _matches()
        """
        return self.match


class DeployTarget:
    """
    The paths of one deploy target.

    A target is a folder being updated and a ledger key (name):

        {root}/.pack              name='', the project tree target
        {root}/.pack/{name}       a named target, e.g. a python dist
                                  sharing site-packages with others

    The ledger folder holds the index pack (index.pack), the workspace
    of the jobs (workspace/, job.pack inside) and the lock file of the
    target (lock), taken by DeployJob for a whole update flow, see
    DeployJob.locked(). index_rel is the ledger path relative to the
    root: it is the local form of the canonical .pack/index.pack path
    of the packs, see JobBase.local_path().
    """

    # The pack area of the pack format, relative to the target root. The
    # constant keeps the trailing separator so local_path() maps the area
    # with a plain startswith(), without building a prefix on every path;
    # PACK_AREA_DIR is the folder itself (the ledger folder when name is
    # empty), it must be a folder, never a file of a pack.
    PACK_AREA = '.pack/'
    PACK_AREA_DIR = PACK_AREA[:-1]

    def __init__(self, root=None, name=''):
        """
        Args:
            root (str, optional): Folder to update. Defaults to None,
                env.PROJECT_ROOT
            name (str, optional): Ledger key of the target. Defaults to
                '', the ledger folder is {root}/.pack itself
        """
        self.root = env.PROJECT_ROOT if root is None else PathStr.new(root)
        self.name = name or ''
        self.ledger_rel = self.PACK_AREA_DIR if not self.name else f'{self.PACK_AREA}{self.name}'
        self.ledger = self.root.joinpath(self.ledger_rel)
        # path of the index pack relative to the root: the local form
        # of the canonical .pack/index.pack path of the packs
        self.index_rel = f'{self.ledger_rel}/index.pack'
        self.index_file = self.ledger.joinpath('index.pack')
        self.workspace = self.ledger.joinpath('workspace')
        self.job_file = self.workspace.joinpath('job.pack')
        # lock file of the target ledger: a file of its own, never the
        # index pack (every update replaces the index pack atomically,
        # a lock on it would not survive the flow), see
        # DeployJob.locked()
        self.lock_file = self.ledger.joinpath('lock')
        # the files of the target that are not the working tree file of the
        # same path, by the scene of the caller (see DeployJob): an empty
        # side for a repository target, the files of a python distribution
        # for one a mod took over from pip. The jobs ask it for every fact
        # they would otherwise read from the disk, so nothing of this layer
        # knows what a RECORD or a wheel is
        self.local_side: LocalSide = LocalSideRepo()

    @cached_property
    def local_index(self):
        """
        The local index pack of the target, the record of its own files.

        Read on first use, or seeded by the caller that already read it
        (DeployJob.update() reads it once and hands the same object to the
        job of the flow).

        Returns:
            LocalIndex: The index pack, or the reason the target has none
        """
        return LocalIndex.read(self)

    def local_path(self, path):
        """
        Map a path of the pack format to the local path of the target.

        The canonical pack area .pack/... of the packs is mapped into
        the ledger folder of the target: .pack/index.pack becomes
        .pack/{name}/index.pack, .pack/history.pack becomes
        .pack/{name}/history.pack, and so on. Every other path is
        returned unchanged. The mapping is the identity when name is
        empty: the ledger folder is .pack itself then.

        The pack area folder itself is never a file of a pack, the pack
        builder rejects it (it must be a folder): a path equal to it is
        rejected here too, instead of being mapped to the ledger folder.

        Args:
            path (str): Path of the pack format, relative to the root

        Returns:
            str: Local path of the target

        Raises:
            ValueError: If the path is the pack area folder itself
        """
        if path == self.PACK_AREA_DIR:
            raise ValueError(
                f'Pack path is the pack area itself, it must be a folder: {path!r}'
            )
        if not self.name or not path.startswith(self.PACK_AREA):
            return path
        # replace the pack area prefix with the ledger folder
        return self.ledger_rel + path[len(self.PACK_AREA_DIR):]

    def localize(self, decoder):
        """
        Rewrite the pack area paths of a decoded pack to the local
        namespace of the target, see local_path().

        The rewrite covers the three views of the decoder: idx_info
        (the record list, rewritten in place), fileinfo and refinfo
        (cached dicts of the same records, keyed by the path at build
        time and rebuilt here so the keys follow the rewritten paths).
        It must run right after decoding and before any comparison or
        file operation: the paths of the pack (e.g. the index pack
        record .pack/index.pack) and the local paths of the target
        must never be mixed. Nothing to do when name is empty, the
        mapping is the identity then.

        It is not idempotent: a second pass turns .pack/{name}/x into
        .pack/{name}/{name}/x. Every decode of a pack is rewritten once,
        by the owner of the decoder, before any other reader sees it (the
        jobs localize the pack they decode, the ledger side localizes the
        index pack it reads, see alasio.deploy.pack.source).

        The bytes of the index pack itself always stay canonical (it
        is written to the ledger folder from the pack bytes): the
        rewrite only affects the decoded views, so every reader of the
        ledger gets the same canonical records and localizes them the
        same way.

        Args:
            decoder (PackDecodeBase): Decoder of the pack to rewrite

        Returns:
            PackDecodeBase: The decoder, for call chaining
        """
        if not self.name:
            return decoder
        for info in decoder.idx_info:
            info.path = self.local_path(info.path)
            if info.source_path:
                info.source_path = self.local_path(info.source_path)
        # fileinfo / refinfo share the records with idx_info: rebuild
        # the cached dicts so their keys follow the rewritten paths.
        # The access builds the cache first when it was not built yet,
        # then the set() replaces it with the re-keyed dict.
        InstanceCacheOperation.set(decoder, 'refinfo', {
            info.path: info for info in decoder.refinfo.values()
        })
        InstanceCacheOperation.set(decoder, 'fileinfo', {
            info.path: info for info in decoder.fileinfo.values()
        })
        return decoder

    @cached_property
    def described_target(self):
        """
        The target as the log messages of the jobs show it: the quoted
        root, with the ledger key appended when the target is named.

            "E:/ProgramData/Pycharm/Alasio"
            "E:/ProgramData/Pycharm/Alasio", name="httpx"

        Returns:
            str: The target text
        """
        if self.name:
            return f'"{self.root}", name="{self.name}"'
        return f'"{self.root}"'


class JobBase(DeployTarget):
    """
    Base class of deploy jobs.

    The pack data is passed in __init__, the target (root, name, see
    DeployTarget) is passed together: root defaults to
    env.PROJECT_ROOT and name to '', the project tree target. The
    workspace is the folder where the job stores its temporary files,
    inside the ledger folder of the target.

    The pack format speaks the canonical pack area namespace .pack/**:
    local_path() maps such a path into the ledger folder of the target
    and localize() rewrites a decoded pack once, right after decoding,
    so every later comparison and file operation of the job works on
    the local paths of the target.

    _read_current() and _matches() are shared by every job that
    compares working tree files against the records of a pack,
    _wait_jobs() by every job that checks its records in parallel,
    replace() / replace_data() / replace_index() and
    cleanup_empty_folders() by every job that applies the changes to
    the real files.

    The tmp files of the run are named by the tmp manager of the
    workspace, see TmpManager and tmp_file().
    """

    # fixed name of the new index pack in the workspace: the index
    # pack is always prepared to this file, replace_index() commits
    # it to the local index pack as the last change of the flow
    NEW_INDEX = 'new_index.tmp'

    # Bytes of the records queued before the next batch of a record loop
    # is sent to the thread pool, see batch_jobs(). Reading and hashing a
    # file is cpu and io bound, so the records of a pack are spread over the
    # workers of the pool; the batch keeps the dispatch over the many small
    # records of a pack to about one round per 1MB of them. Every record
    # loop of every job weighs its records by batch_size(), so the jobs
    # share one rule of what a round of the pool costs.
    VALIDATE_BATCH = 1024 * 1024

    # The least a record adds to the size of its batch: a record costs the
    # open, the read and the hash of a file whatever the length of it, so a
    # tree of tiny files queues 4KB worth of records per record at least
    # instead of the whole tree at once.
    RECORD_MIN_SIZE = 4 * 1024

    # the tmp file names of the job workspace, see TmpManager: created and
    # scanned by tmp_manager_init() (the scan reads the workspace, it runs
    # in a worker thread), None until then. A job whose phases use tmp files
    # needs the init awaited before them, see tmp_file() and register_tmp()
    tmp_manager: "Optional[TmpManager]" = None

    def __init__(self, data, root=None, name=''):
        """
        Args:
            data (bytes): Pack data
            root (str, optional): Folder to update. Defaults to None,
                env.PROJECT_ROOT
            name (str, optional): Ledger key of the target. Defaults to
                '', the project tree target
        """
        super().__init__(root=root, name=name)
        self._data = data
        self.pending: "list[PendingFile]" = []
        # whether replace_data() changed real files (writes, deletions or
        # mode changes; a committed index alone does not count): the
        # startup round restarts the backend only then, see
        # DeployJob.changed
        self.changed = False
        # the new index pack of the flow, the commit record of the
        # local version: the jobs prepare it here, it is not a data
        # file of pending. replace_index() commits it after every data
        # file of replace_data() landed, so a flow that did not fully
        # succeed keeps the old index pack and the next check still
        # sees the update as available. None when the flow has no
        # index pack change to commit
        self.pending_index: "Optional[PendingFile]" = None
        # {path: IdxInfo} of the files the new version records, the
        # emptiness base of cleanup_empty_folders(). Every job sets it
        # to its best knowledge (UnpackJob: the full pack, UpdateJob:
        # the update pack upgraded to the new index, ResetJob /
        # RebuildJob: the new index), {} when unknown: a folder of no
        # record is only removed when os.rmdir() confirms it is empty,
        # so an unknown record set never removes a folder that is not
        # empty
        self.new_fileinfo: "dict[str, IdxInfo]" = {}

    async def tmp_manager_init(self):
        """
        Create the tmp manager of the job workspace and scan it (the
        leftovers of an interrupted run are read here).

        run() awaits this before the local phases: building the manager is
        a plain object construction, the scan is the only io step and runs
        in a worker thread, it never blocks the event loop. Idempotent, a
        manager already created is returned as-is (a nested job of the same
        run shares the manager of its caller, see
        UpdateJob._validate_remaining).

        Returns:
            TmpManager: The tmp manager of this job workspace
        """
        manager = self.tmp_manager
        if manager is None:
            manager = self.tmp_manager = TmpManager(self.workspace)
            await trio.to_thread.run_sync(manager.scan)
        return manager

    def tmp_file(self, path, info):
        """
        The tmp file of a record, applied for when the caller needs it.

        The name comes from TmpManager.get() and every call hands out a
        new one: the caller applies for the tmp file it is about to use
        (the unpack writes it, download() writes the content of a failed
        record there) and keeps the returned path in the record it is
        preparing (the tmp of a pending change). A reader that picked a
        tmp file itself (the source lookup of a copied record) claims it
        through TmpManager.claim() and uses the path it read instead of
        calling here. A record that needs no tmp file (its target already
        matches the record) is never applied for and consumes no name, so
        the names of a run are the tmp files it writes, see TmpManager.
        The deleted markers (edit == 2) are applied by removal and get an
        empty tmp path; the index pack record of an update pack is always
        prepared to the fixed new_index.tmp and applies for no name
        either.

        Args:
            path (str): Path of the record
            info (IdxInfo): Record of the file

        Returns:
            str: Path of the tmp file, empty for a deleted marker

        Raises:
            RuntimeError: If tmp_manager_init() was not awaited
        """
        if info.edit == 2:
            return ''
        if path == self.index_rel:
            # the index pack record of an update pack: the new index is
            # always prepared to the fixed new_index.tmp, so it can be
            # found without tracking a tmp name
            return self.workspace.joinpath(self.NEW_INDEX)
        manager = self.tmp_manager
        if manager is None:
            raise RuntimeError('The tmp manager of the job was not created: '
                               'tmp_manager_init() was not awaited')
        return manager.get(info.size, info.sha1)

    def register_tmp(self, path, info, tmp):
        """
        Register a tmp file the record prepared, see TmpManager.register().

        The caller registers every tmp file it prepared for a record of
        the pack (written by the unpack or by download(), or a leftover
        that passed the check): the source lookup of a copied record
        finds the content this way instead of walking the records of the
        run. The virtual tmp files of a job are skipped: a deleted marker
        has none, and the index pack record of an update pack is prepared
        to the fixed new_index.tmp, which holds no content of a record of
        the pack.

        Args:
            path (str): Path of the record
            info (IdxInfo): Record the tmp file was prepared for
            tmp (str): Path of the tmp file

        Raises:
            RuntimeError: If tmp_manager_init() was not awaited
        """
        if info.edit == 2 or path == self.index_rel:
            return
        manager = self.tmp_manager
        if manager is None:
            raise RuntimeError('The tmp manager of the job was not created: '
                               'tmp_manager_init() was not awaited')
        manager.register(info.size, info.sha1, tmp)

    async def run(self):
        """
        Execute the job, each subclass implements its own run().

        Raises:
            NotImplementedError: Subclasses must implement run()
        """
        raise NotImplementedError

    def replace(self, commit=True):
        """
        Apply the pending changes to the real files: the data files
        first, the new index pack last.

        The index pack is the commit record of the local version, the
        version DeployJob.check() reads: a committed index on a
        partially updated tree would tell the caller the update
        succeeded when it did not. It is therefore committed only
        after every data file landed and only when commit is True, so
        every failure path (an exception during replace_data(),
        records left in error) keeps the old index pack in place. The
        two steps are separate methods (replace_data() /
        replace_index()) for the jobs that need to interleave their
        own changes, a caller must never commit the index first.

        Args:
            commit (bool): True to commit the new index pack after the
                data files. False replaces the data files only and
                keeps the local index pack untouched (the flow did not
                fully succeed). Defaults to True
        """
        self.replace_data()
        if commit:
            self.replace_index()

    def replace_data(self):
        """
        Apply the pending data files to the real files: the writes
        first, the deletions after every write.

        Every tmp file is moved to the target path atomically and the
        deleted markers are removed. The sources of the R / RM records in the
        batch are removed with them, after every write: they are the files the
        writes move, so they are deleted only when their target was really
        written (a record left in error is not in the batch). A deleted path
        that is a folder by now (the new version replaced the file with a
        folder of the same name) is kept when the new version records a file
        inside it, and removed with its content otherwise, see
        _remove_deleted(). The two groups of paths are disjoint (a deletion
        removes a file the new version does not have, a write targets a file it
        has), so applying every write before every deletion is safe, whatever
        the order of the pending list is: an interruption leaves the old files
        in place instead of half-deleted. The target is chmod-ed when
        pending.mode is set, the mode decision is made by the job that
        prepared the pending list. The folders left empty by the
        deletions are removed, see cleanup_empty_folders(). The
        workspace is kept, the caller (run()) cleans it up after all
        changes are applied. The index pack is not a data file, see
        pending_index and replace_index().
        """
        applies = [pending for pending in self.pending if pending.info.edit != 2]
        deletes = [pending for pending in self.pending if pending.info.edit == 2]
        # The source of an R / RM record is a file of the old version the write
        # moves: it is deleted after its target is written, whatever prepared
        # the record (the unpack of the pack, or the download of a record whose
        # source was unusable). Deriving it here from the writes keeps the two
        # in one place: a record that stayed in error is not in applies, so its
        # source is never deleted, and no caller has to remember the rule.
        moved = [
            PendingFile(info=IdxInfo(path=pending.info.source_path, edit=2), tmp='')
            for pending in applies
            if pending.info.edit == 3 and pending.info.source_path
        ]

        # create the parent folders of all targets in one batch
        BatchMakedirs(
            self.root.joinpath(pending.info.path)
            for pending in applies
        ).run()

        for pending in applies:
            target = self.root.joinpath(pending.info.path)
            atomic_replace(pending.tmp, target)
            self.changed = True
            if pending.mode is not None:
                os.chmod(target, pending.mode)

        # the folders the new version occupies, built in one pass over each
        # source: a deleted path is answered by a lookup instead of a scan of
        # every record. new_fileinfo is the record set of the version (a record
        # whose target already matches is not written, so it is not in
        # applies), the applies of the run cover the jobs whose record set is
        # the update pack only
        occupied = self.occupied_folders(chain(
            (path for path, info in self.new_fileinfo.items() if info.edit != 2),
            (pending.info.path for pending in applies),
        ))
        for pending in deletes + moved:
            # deleted marker, the file should not exist
            self.changed |= self._remove_deleted(pending.info.path, occupied)

        self.cleanup_empty_folders()

    @staticmethod
    def occupied_folders(paths):
        """
        The folders the files of a version occupy.

        A pack records files only: a folder is the prefix of the paths below
        it. The prefixes come from BatchMakedirs.parent_folders_of(), the rule
        the parent folders of the writes are read with: the set can never
        disagree with the folders that were created, and a folder is answered
        by a lookup instead of a scan of every record.

        Args:
            paths (Iterable[str]): Paths of the files, '/'-separated and
                relative to the root of the target

        Returns:
            set[str]: Every folder that holds a file, relative to the root of
                the target, the root itself excluded
        """
        return set(BatchMakedirs.parent_folders_of(paths))

    def _remove_deleted(self, path, occupied):
        """
        Apply one deleted marker to the working tree.

        The path of a deleted record is a file of the old version, and the new
        version does not have it. The path is treated as the file it was
        (unlink, no lookup of its kind first: one file operation in the common
        case), and only a failure that does not name the kind of the path opens
        the question of what is at the path now.

        The path may be a folder, because the new version replaced the file
        with a folder of the same name (e.g. "pkg/mod.py" became
        "pkg/mod/__init__.py"): the writes of replace_data() run before the
        deletions and BatchMakedirs removes a file in the way of a folder,
        so the folder exists when this record is applied. A folder is never
        unlinked as a file (an error on every platform, an 8 attempt retry on
        Windows), it is decided by its role in the new version:

        - the ledger folder of the target, and a folder that holds it, is
          never removed: the index pack and the workspace of the job are
          there, whatever the record says;
        - a folder that holds a file of the new version is kept: it is the
          folder the new version wants, and the deletion of the record is
          already satisfied (no file of the old version is left at the path);
        - every other folder is a leftover of an interrupted run, or something
          the user placed on the path a file of the old version had: the path
          must not exist any more, so the folder goes with its content.

        A path that is a file the file system refuses to remove (a file held
        open by another process on Windows) keeps the retrying removal of
        atomic_remove(): the failure is not about the kind of the path.

        Args:
            path (str): Path of the deleted record, relative to the root of
                the target
            occupied (set[str]): Folders the writes of this run occupy, see
                occupied_folders(): a folder in the set is a folder of the new
                version, a folder outside of it is a leftover

        Returns:
            bool: True when a file or a folder was removed

        Raises:
            OSError: If a file of the path cannot be removed
        """
        ledger = self.ledger_rel
        # the empty path is the root of the target, the prefix of every ledger
        prefix = f'{path}/' if path else ''
        if path == ledger or ledger.startswith(prefix):
            logger.warning(
                f'Skipped the deletion of "{path}": the ledger folder of the target is inside it')
            return False
        target = self.root.joinpath(path)
        try:
            return file_remove(target)
        except NotADirectoryError:
            # a parent of the path is a file, there is no entry to remove (a
            # job that does not create the parent folders is a caller of its
            # own)
            return False
        except IsADirectoryError:
            # POSIX names the kind in the failure itself: the path is a folder,
            # no lookup needed
            pass
        except PermissionError:
            # Windows refuses the unlink of a folder with the same error as a
            # file held open by another process: the kind of the path is what
            # tells the two apart
            try:
                st = os.lstat(target)
            except (FileNotFoundError, NotADirectoryError):
                # the entry vanished under the removal
                return False
            if not stat.S_ISDIR(st.st_mode):
                # a file after all: the removal has to retry on the lock of
                # the file, and it raises when it gives up
                return atomic_remove(target)
        if path in occupied:
            logger.info(f'Skipped the deletion of "{path}": the new version has a folder there')
            return False
        logger.info(f'Removing the folder of a deleted path: "{target}"')
        return atomic_rmtree(target)

    def replace_index(self):
        """
        Commit the new index pack of the flow, the last change applied.

        The new index pack prepared to pending_index (new_index.tmp in
        the workspace, see NEW_INDEX) is moved to the local index pack
        (index.pack in the ledger folder of the target). A missing
        pending_index is a no-op: the flow has no index pack change to
        commit, e.g. the local index is already the latest one.
        """
        pending = self.pending_index
        if pending is None:
            return
        target = self.root.joinpath(pending.info.path)
        # the ledger folder of the target holds the workspace of the
        # job, it exists by now; the batch keeps the replace below
        # working when it does not (a target updated without a
        # workspace, e.g. a direct job call)
        BatchMakedirs([target]).run()
        atomic_replace(pending.tmp, target)
        if pending.mode is not None:
            os.chmod(target, pending.mode)
        self.pending_index = None

    def cleanup_empty_folders(self):
        """
        Remove the folders left empty by the deleted files.

        The deletion candidates are the parent folders of the deletions
        (the deleted markers, the renamed sources and the leftover files
        of the old version, all edit == 2 in pending) and the parent
        folders a removal leaves empty, see CleanupFolder. A candidate
        is removed only when the new version records no file at or below
        it (self.new_fileinfo, the deleted markers are not files) and
        os.rmdir() confirms the folder is empty: a folder that still
        holds a file the update does not manage, e.g. a file the user
        placed by hand, fails the removal and is kept. The index pack
        keeps its folder alive, and the root of the target is never
        removed.
        """
        cleaner = CleanupFolder()
        cleaner.register_deleted({
            pending.info.path
            for pending in self.pending
            if pending.info.edit == 2
        })
        # the files of the new version occupy their folder, e.g.
        # "a/b/c.py" occupies "a/b" and "a". The deleted markers are
        # skipped: they describe files that should not exist
        cleaner.register_file({
            path
            for path, info in self.new_fileinfo.items()
            if info.edit != 2
        })
        # the index pack is never deleted: its folder (the ledger
        # folder) is kept even when every other record of the folder
        # is gone
        cleaner.register_file(self.index_rel)
        for folder in cleaner.get_cleanup_folders():
            # os.rmdir() only removes an empty folder: a folder that
            # still holds a file of no record is kept
            folder_rmtree_empty(self.root.joinpath(folder))

    def cleanup(self):
        """
        Clean the workspace folder atomically.

        The folder is renamed to a tmp name first (atomic), then removed
        slowly, so an interrupted cleanup never leaves a workspace that
        looks unfinished.
        """
        atomic_rmtree(self.workspace)

    @cached_property
    def old_fileinfo(self):
        """
        The records of the old version, the deletion base of the flow.

        The records of the local index pack when the target has one, the
        extra records of the local side otherwise (a python distribution the
        caller declared), {} when neither. It sits next to residue_fileinfo()
        and is merged with it the same way, both being the records the flow
        must read before the run replaces what they describe.

        Reading it is blocking IO when the target has no ledger (the first
        access of the local side), so it is warmed in a worker thread before
        the flow uses it, see _warm_old_fileinfo() and _warm_residue(). The
        members that already run in a worker thread use it directly, see
        UnpackJob.unpack().

        Returns:
            dict[str, IdxInfo]: Records keyed by the path relative to the
                root of the target
        """
        index = self.local_index
        if index.exists:
            return index.fileinfo()
        side = self.local_side
        if side.fileinfo:
            logger.info(
                f'Using the local files of the target as the old version: '
                f'{self.described_target}, {side.version or "no version"}')
            return side.fileinfo
        # nothing names the files of the target: the flow runs without a
        # deletion base, and this is the only report of why
        logger.warning(f'Failed to read the old index pack: {index.reason}')
        return {}

    def _warm_old_fileinfo(self):
        """
        Read the old fileinfo in the worker thread that calls this.

        The property opens the records of the target on its first access,
        which is blocking IO for a target whose files come from a local side:
        the flows hand this method to trio.to_thread.run_sync instead of
        touching the attribute on the event loop thread, the same way
        _warm_residue() warms the records of a previous run.

        Returns:
            dict[str, IdxInfo]: Records of the old version, see old_fileinfo
        """
        return self.old_fileinfo

    def _local_side_data(self, path):
        """
        The content of a file of the target that is not the working tree file
        of the same path.

        Only the files a local side supplies answer: a repository target
        supplies none, so the working tree is its old side.

        Args:
            path (str): Path relative to the root, in the local namespace of
                the target

        Returns:
            bytes | None: Content to use as the old file, None to read the
                working tree
        """
        return self.local_side.filedata.get(path)

    @staticmethod
    def _leftover_deletions(old_fileinfo, new_fileinfo):
        """
        The leftover files of the old version: recorded in the old
        index but not in the new one, removed by replace_data().

        Args:
            old_fileinfo (dict[str, IdxInfo]): Fileinfo of the old
                index pack, deleted markers excluded
            new_fileinfo (dict[str, IdxInfo]): Fileinfo of the new
                index pack, all records

        Returns:
            list[PendingFile]: Deleted markers (edit == 2) of the
                leftover paths, removed by replace_data()
        """
        return [
            PendingFile(info=IdxInfo(path=path, edit=2), tmp='')
            for path in old_fileinfo
            if path not in new_fileinfo
        ]

    @cached_property
    def residue_fileinfo(self):
        """
        The records of the job file a previous run left in the workspace.

        A run that does not commit its flow keeps the workspace, the
        job file included (see the jobs' run()): when it is a pack (the
        full or update pack of the interrupted flow), its records
        describe a version the working tree may hold files of - a flow
        that failed half way leaves the files it already applied, and
        the local index is not committed then. The leftover cleanup
        takes them as an extra deletion base besides the local index
        (see _leftover_deletions()): a file that only an intermediate
        version has is in no index and in no pack of the two versions a
        later flow compares, so the local index alone cannot describe
        it. The file must be read before this job's write() replaces
        it: run() calls _warm_residue() first.

        The ResetJob / RebuildJob markers are not packs, and a missing
        or undecodable file is ignored: no residue, no extra deletion.
        The index pack record of the residue is dropped too: the local
        index is never written by a flow's data pass (the new index is
        prepared to new_index.tmp and committed by replace_index()),
        so it is not a path the residue may have left in the tree.

        Returns:
            dict[str, IdxInfo]: Fileinfo of the job file in the local
                namespace of the target, deleted markers (edit == 2) and
                the index pack record excluded, {} when there is none
        """
        try:
            data = atomic_read_bytes(self.job_file)
        except FileNotFoundError:
            return {}
        try:
            decoder = PackDecodeBase(data)
            decoder.validate_index()
        except PackDecodeError:
            return {}
        self.localize(decoder)
        return {
            path: info for path, info in decoder.fileinfo.items()
            if info.edit != 2 and path != self.index_rel
        }

    def _warm_residue(self):
        """
        Read the residue records before the job file is replaced.

        run() calls this before write(): the records of a previous run
        in the job file only exist until then, see residue_fileinfo().
        """
        return self.residue_fileinfo

    @classmethod
    def batch_size(cls, info):
        """
        The size a record adds to the batch of a record loop.

        A record costs the open, the read and the hash of its file whatever
        the length of it, so every record is counted as at least
        RECORD_MIN_SIZE bytes and a batch of tiny files holds a bounded
        number of records (VALIDATE_BATCH / RECORD_MIN_SIZE) instead of
        every record of the pack. A record whose content is larger than that
        is counted by its size: the batch then holds as many records as the
        bytes a pool round reads.

        Args:
            info (IdxInfo): Record to weigh

        Returns:
            int: Size of the record in the batch, see batch_jobs()
        """
        if info.size < cls.RECORD_MIN_SIZE:
            return cls.RECORD_MIN_SIZE
        return info.size

    @staticmethod
    def _wait_jobs(batch):
        """
        Wait for the jobs of a batch and collect their results.

        The results are read in the order the jobs were submitted, which is
        the order of the records of the pack, so the caller keeps the record
        order whatever worker finished first. Every job is waited for, even
        after one of them failed: no worker may still be writing a tmp file
        when the caller gets the error.

        Args:
            batch (BatchJobsWrapper): Batch of jobs submitted by a record
                loop

        Returns:
            list: The not-None results of the jobs, in submission order

        Raises:
            BaseException: The error of the first failed job, raised after
                every job of the batch finished
        """
        batch.flush()
        results = []
        error = None
        for job in batch.jobs:
            try:
                result = job.get()
            except BaseException as e:
                if error is None:
                    error = e
                continue
            if result is not None:
                results.append(result)
        if error is not None:
            raise error
        return results

    @staticmethod
    def _read_current(file):
        """
        Read a current file in the project, data and mode in one open.

        A path that holds no file answers as missing instead of raising: the
        zip of a path below a file (ENOTDIR), or a path the new version turned
        from a folder into a file (EISDIR). Both are handled by the write that
        follows: the parent folders are created, and an entry in the way is
        removed.

        Args:
            file (str): File path to read

        Returns:
            CurrentFile: Data and st_mode of the file, exist is False
                if the file does not exist
        """
        try:
            data, mode = atomic_read_stat(file)
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            # no file of its own at the path: it is missing, a parent of it is
            # a file, or the path is a folder the new version replaced
            return CurrentFile(exist=False, data=b'', mode=0)
        return CurrentFile(exist=True, data=data, mode=mode)

    def _read_matched(self, file, info):
        """
        Read a file and check it against a record.

        Args:
            file (str): File to read
            info (IdxInfo): Record to check against

        Returns:
            bytes: Content of the file in the record eol (match_data of
                the check when the content matches after converting the
                eol), None when the file does not match the record
        """
        current = self._read_current(file)
        result = self._matches(info, current)
        if not result.match and not result.match_data:
            return None
        return result.match_data if result.match_data else current.data

    @staticmethod
    def _matches(info, current):
        """
        Check if a current file matches a record: exists, same size,
        same sha1.

        The record size and sha1 are of the LF blob, text is compared
        in the LF form like unpack: eol=1 (CRLF) and eol=0 (LF)
        normalize the working tree CRLF to LF before hashing, eol=2
        (binary) is compared as-is. The EOL of the working tree file
        must match the record: eol=1 expects CRLF, eol=0 expects LF.
        The content is compared with the EOL assumed correct first,
        the EOL conversion is only attempted when the size or sha1
        fails. When the EOL differs but the LF content matches the
        record, the content is converted to the record EOL and
        returned in match_data: the caller writes it to a tmp file
        and replaces the target without a download. Mixed line
        endings count as an EOL mismatch and are fixed the same way,
        a lone CR that cannot be converted cleanly is not fixable.
        Records with empty sha1 (empty files) match on size only.

        Args:
            info (IdxInfo): Record to check against
            current (CurrentFile): Current file read from the path

        Returns:
            MatchResult: match=True when the file exists and matches
                the record as-is; match=False with non-empty
                match_data when the content matches only after
                converting the EOL to the record EOL
        """
        if not current.exist:
            return MatchResult(match=False)
        data = current.data
        if info.eol == 1:
            # the record expects CRLF, the record size and sha1 are of
            # the LF blob: normalize the working tree CRLF to LF first
            blob = data.replace(b'\r\n', b'\n')
            if len(blob) != info.size:
                return MatchResult(match=False)
            if info.sha1 and sha1(blob).digest() != info.sha1:
                return MatchResult(match=False)
            # the content is the record blob, only the EOL decides:
            # every \n of a clean CRLF file is part of a \r\n, and the
            # normalization removed exactly one byte per \r\n
            if data.count(b'\n') == len(data) - len(blob):
                # clean CRLF (or empty), the file matches as-is
                return MatchResult(match=True, mode_matched=JobBase._mode_matches(info, current))
            # the file is LF or mixed, convert the LF blob to CRLF
            return MatchResult(match=False, match_data=blob.replace(b'\n', b'\r\n'))
        if info.eol == 0:
            # the record expects LF, compare the file as-is first:
            # a CRLF file is longer than the LF blob and falls through
            if len(data) == info.size and (
                    not info.sha1 or sha1(data).digest() == info.sha1):
                return MatchResult(match=True, mode_matched=JobBase._mode_matches(info, current))
            if b'\r' not in data:
                # no CR, the content itself differs from the record
                return MatchResult(match=False)
            # the file has CR: the EOL differs, try converting CRLF to LF
            converted = data.replace(b'\r\n', b'\n')
            if b'\r' in converted:
                # a lone CR, the EOL cannot be converted cleanly
                return MatchResult(match=False)
            if len(converted) != info.size:
                return MatchResult(match=False)
            if info.sha1 and sha1(converted).digest() != info.sha1:
                return MatchResult(match=False)
            return MatchResult(match=False, match_data=converted)
        # binary (eol == 2), compared as-is
        if len(data) != info.size:
            return MatchResult(match=False)
        if info.sha1 and sha1(data).digest() != info.sha1:
            return MatchResult(match=False)
        return MatchResult(match=True, mode_matched=JobBase._mode_matches(info, current))

    @staticmethod
    def _mode_matches(info, current):
        """
        Check if the file mode of a current file matches a record.

        A 644 record (mode == 0) accepts any current mode without
        execute bits, e.g. 666/646/664, a 755 record (mode == 1)
        accepts any with execute bits, e.g. 777/757/775. Any other
        mode is a mismatch. On Windows the mode always matches:
        executability is determined by the file extension, the exec
        bits cannot be set.

        Args:
            info (IdxInfo): Record to check against
            current (CurrentFile): Current file read from the path

        Returns:
            bool: True if the file mode matches the record
        """
        if not env.POSIX:
            # Windows cannot set the exec bits, the mode always matches
            return True
        current_exec = current.mode & 0o111
        if info.mode == 1:
            return current_exec == 0o111
        return current_exec == 0
