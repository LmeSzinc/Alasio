"""
Tests for UpdateJob: update pack unpack, interruptible and resumable,
with source repair from the server like ResetJob.

The update pack is built with PackUpdate from the shared
FULL_SCENARIO_OLD / FULL_SCENARIO_NEW of conftest (the same versions
as TestRepoDiffFullScenario on the diff side), the old pack is
unpacked into the fake filesystem with UnpackJob, then the update is
applied with UpdateJob and the result is compared to the new version
(round-trip). The server is an in-memory MockServerFile serving the
old and new packs.

The packs are module level singletons, built before the fake
filesystem is active: MockGitRepo reads the real .gitattributes file,
which the fake filesystem does not provide. Tests performing requests
are async (pytest-trio); the server stubs they monkeypatch are async
functions too (the client awaits them).
"""
import os

import httpx2
import msgspec
import pytest
import trio

from alasio.deploy.pack import job_update
from alasio.deploy.pack.decode_base import PackDecodeBase, PackDecodeError
from alasio.deploy.pack.job_rebuild import RebuildJob
from alasio.deploy.pack.job_reset import ResetJob
from alasio.deploy.pack.job_unpack import UnpackJob
from alasio.deploy.pack.job_update import UpdateJob, UpdateRecordError
from alasio.deploy.pack.pack_model import IdxInfo, RefInfo
from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.deploy_dev.pack.pack_update import PackUpdate
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import FULL_SCENARIO_NEW, FULL_SCENARIO_OLD, MockServerFile, make_repo

# ════════════════════════════════════════════════════════════════════════════
#  shared versions
# ════════════════════════════════════════════════════════════════════════════

# The shared full upgrade scenario of conftest, covering every record
# type of the update pack: M (patch / plain / eol-only / mode-only),
# A, C (from an unchanged old file, from an earlier new file, cross
# eol / mode, copy chains), D, R, RM, empty files, binary files and
# CRLF content changes.
OLD = FULL_SCENARIO_OLD
NEW = FULL_SCENARIO_NEW

# ════════════════════════════════════════════════════════════════════════════
#  helpers
# ════════════════════════════════════════════════════════════════════════════


def make_pack(files, commit='c1'):
    """
    Build a full pack of a version.

    Args:
        files (dict[str, bytes | tuple[bytes, int]]): {path: content}
            or {path: (content, mode)}
        commit (str): Version of the pack. Defaults to 'c1'.

    Returns:
        bytes: Full pack data
    """
    repo = MockGitRepo()
    for path, value in files.items():
        if isinstance(value, tuple):
            content, mode = value
        else:
            content, mode = value, 644
        repo.register_file(commit, path, content, mode=mode)
    repo.register_commit(commit, author_name='Author', message='')
    return b''.join(PackFull(repo, commit=commit).iter_pack_data())


def unpack_tree(decoder):
    """
    Extract the working tree of a full pack as {path: content}.

    Args:
        decoder (PackDecodeBase): Decoder of the full pack

    Returns:
        dict[str, bytes]: Working tree content
    """
    return {
        path: bytes(decoder.catfile(info))
        for path, info in decoder.fileinfo.items()
        if info.edit != 2 and not path.startswith('.pack/')
    }


def read_tree():
    """
    Read the working tree of the app folder as {path: content}.

    Returns:
        dict[str, bytes]: Working tree content
    """
    tree = {}
    for root, dirs, files in os.walk(env.PROJECT_ROOT):
        # the pack structure and the logger files are not part of the
        # working tree
        dirs[:] = [dir for dir in dirs if dir not in ('.pack', 'log')]
        for name in files:
            path = os.path.join(root, name)
            key = os.path.relpath(path, env.PROJECT_ROOT).replace(os.sep, '/')
            if key.startswith(('.pack/', 'log/')):
                continue
            tree[key] = file_read_bytes(path)
    return tree


def bad_content(return_value=b'bad data'):
    """
    An async stand-in of the client download methods that fails.

    The content the server would serve is decoded and validated, so the failure
    is the very one the client produces for it (the client validates what it
    serves, see ServerFile) and the job keeps the record in error as before.
    """
    async def _bad(*args, **kwargs):
        decoder = PackDecodeBase(return_value)
        decoder.validate_index()
        raise PackDecodeError(f'Failed to decode the pack: {bytes(return_value)[:8]!r}')
    return _bad


# ════════════════════════════════════════════════════════════════════════════
#  module level singletons, built before the fake filesystem is active
# ════════════════════════════════════════════════════════════════════════════

# a repo with both versions of the scenario: the update pack is generated from
# the repo, the new version is a PackFull, the old version is its commit and the
# version its published pack records
SCENARIO_REPO = make_repo({'old': OLD, 'new': NEW})
OLD_PACK = b''.join(PackFull(SCENARIO_REPO, commit='old').iter_pack_data())
NEW_PACK = b''.join(PackFull(SCENARIO_REPO, commit='new').iter_pack_data())
OLD_DECODER = PackDecodeBase(OLD_PACK)
NEW_DECODER = PackDecodeBase(NEW_PACK)
UPDATE = b''.join(PackUpdate(
    PackFull(SCENARIO_REPO, commit='new'), 'old').iter_pack_data())
# the update pack records both versions: the new one as the current
# version and the old one as the old version, which is what tells an
# update pack from a full pack
UPDATE_DECODER = PackDecodeBase(UPDATE)
# a self-consistent update pack of the right version pair but another new
# index: its old tree is the scenario one, so its index record applies to the
# local old index
WRONG_INDEX_NEW = dict(NEW)
WRONG_INDEX_NEW['other.txt'] = b'other\n'
WRONG_INDEX_REPO = make_repo({'old': OLD, 'new': WRONG_INDEX_NEW})
WRONG_INDEX_UPDATE = b''.join(PackUpdate(
    PackFull(WRONG_INDEX_REPO, commit='new'), 'old').iter_pack_data())
WRONG_INDEX_CHECKSUM = PackDecodeBase(
    b''.join(PackFull(WRONG_INDEX_REPO, commit='new').iter_pack_data())).index_checksum
SERVER = MockServerFile()
SERVER.register_version('old', OLD_PACK, bytes(OLD_DECODER.extract_index_pack()))
SERVER.register_version('new', NEW_PACK, bytes(NEW_DECODER.extract_index_pack()))
OLD_TREE = unpack_tree(OLD_DECODER)
NEW_TREE = unpack_tree(NEW_DECODER)

# an update without any source-dependent record, so a missing or
# corrupt local index does not fail the records
_simple_repo = make_repo({
    'old': {'keep.txt': b'keep\n'},
    'new': {'keep.txt': b'keep\n', 'add.txt': b'hello\n'},
})
_simple_old_pack = b''.join(PackFull(_simple_repo, commit='old').iter_pack_data())
_simple_new_pack = b''.join(PackFull(_simple_repo, commit='new').iter_pack_data())
SIMPLE_UPDATE = b''.join(PackUpdate(
    PackFull(_simple_repo, commit='new'), 'old').iter_pack_data())
SIMPLE_SERVER = MockServerFile()
SIMPLE_SERVER.register_version(
    'old', _simple_old_pack, bytes(PackDecodeBase(_simple_old_pack).extract_index_pack()))
SIMPLE_SERVER.register_version(
    'new', _simple_new_pack, bytes(PackDecodeBase(_simple_new_pack).extract_index_pack()))
SIMPLE_NEW_INDEX = bytes(PackDecodeBase(_simple_new_pack).extract_index_pack())

# a valid index pack of another version: self-consistent, but its
# size + sha1 fails the refinfo check of the update pack
OTHER_INDEX = bytes(
    PackDecodeBase(make_pack({'x.txt': b'x'}, commit='other')).extract_index_pack())

# an update that deletes the last files of pkg/ and of the a/b/c/ chain,
# keep/keep.txt is unchanged and keeps its folder
FOLDER_REPO = make_repo({
    'old': {
        'app.py': b'y\n',
        'pkg/__init__.py': b'',
        'pkg/tool.py': b'x\n',
        'a/b/c/tool.py': b'x\n',
        'keep/keep.txt': b'keep\n',
        'keep/gone.txt': b'gone\n',
    },
    'new': {
        'app.py': b'y\n',
        'keep/keep.txt': b'keep\n',
    },
})
FOLDER_OLD_PACK = b''.join(PackFull(FOLDER_REPO, commit='old').iter_pack_data())
FOLDER_NEW_PACK = b''.join(PackFull(FOLDER_REPO, commit='new').iter_pack_data())
FOLDER_UPDATE = b''.join(PackUpdate(
    PackFull(FOLDER_REPO, commit='new'), 'old').iter_pack_data())
FOLDER_SERVER = MockServerFile()
FOLDER_SERVER.register_version(
    'old', FOLDER_OLD_PACK, bytes(PackDecodeBase(FOLDER_OLD_PACK).extract_index_pack()))
FOLDER_SERVER.register_version(
    'new', FOLDER_NEW_PACK, bytes(PackDecodeBase(FOLDER_NEW_PACK).extract_index_pack()))
# the working tree of the new version, the pack structure excluded
FOLDER_NEW_TREE = {'app.py': b'y\n', 'keep/keep.txt': b'keep\n'}

# a copy chain with an unchanged source: a.txt is the same in both
# versions, b.txt / c.txt / d.txt are new files duplicating it, the
# encoder links them as a copy chain a.txt -> b.txt -> c.txt -> d.txt
CHAIN_REPO = make_repo({
    'old': {'a.txt': b'chained\n'},
    'new': {
        'a.txt': b'chained\n',
        'b.txt': b'chained\n',
        'c.txt': b'chained\n',
        'd.txt': b'chained\n',
    },
})
CHAIN_OLD_PACK = b''.join(PackFull(CHAIN_REPO, commit='old').iter_pack_data())
CHAIN_NEW_PACK = b''.join(PackFull(CHAIN_REPO, commit='new').iter_pack_data())
CHAIN_UPDATE = b''.join(PackUpdate(
    PackFull(CHAIN_REPO, commit='new'), 'old').iter_pack_data())
CHAIN_DECODER = PackDecodeBase(CHAIN_UPDATE)
CHAIN_SERVER = MockServerFile()
CHAIN_SERVER.register_version(
    'old', CHAIN_OLD_PACK, bytes(PackDecodeBase(CHAIN_OLD_PACK).extract_index_pack()))
CHAIN_SERVER.register_version(
    'new', CHAIN_NEW_PACK, bytes(PackDecodeBase(CHAIN_NEW_PACK).extract_index_pack()))
# the working tree of the new version, the pack structure excluded
CHAIN_NEW_TREE = {
    'a.txt': b'chained\n', 'b.txt': b'chained\n',
    'c.txt': b'chained\n', 'd.txt': b'chained\n',
}

# a rename with copies on both ends: a.txt is renamed + modified to b.txt;
# c.txt (modified) takes the old a.txt content, d.txt (added) takes the new
# b.txt content. The files are large enough for the rename detection, a
# tiny file scores below the similarity bar (zstd frame overhead)
_rename_copy_base = b''.join(b'line %d\n' % i for i in range(100))
_rename_copy_changed = _rename_copy_base.replace(b'line 99\n', b'line 99 changed\n')
RENAME_COPY_REPO = make_repo({
    'old': {
        'a.txt': _rename_copy_base,
        'c.txt': b'unrelated old content\n',
    },
    'new': {
        'b.txt': _rename_copy_changed,
        'c.txt': _rename_copy_base,
        'd.txt': _rename_copy_changed,
    },
})
RENAME_COPY_OLD_PACK = b''.join(PackFull(RENAME_COPY_REPO, commit='old').iter_pack_data())
RENAME_COPY_NEW_PACK = b''.join(PackFull(RENAME_COPY_REPO, commit='new').iter_pack_data())
RENAME_COPY_UPDATE = b''.join(PackUpdate(
    PackFull(RENAME_COPY_REPO, commit='new'), 'old').iter_pack_data())
RENAME_COPY_DECODER = PackDecodeBase(RENAME_COPY_UPDATE)
RENAME_COPY_SERVER = MockServerFile()
RENAME_COPY_SERVER.register_version(
    'old', RENAME_COPY_OLD_PACK,
    bytes(PackDecodeBase(RENAME_COPY_OLD_PACK).extract_index_pack()))
RENAME_COPY_SERVER.register_version(
    'new', RENAME_COPY_NEW_PACK,
    bytes(PackDecodeBase(RENAME_COPY_NEW_PACK).extract_index_pack()))
# the working tree of the new version, the pack structure excluded
RENAME_COPY_NEW_TREE = {
    'b.txt': _rename_copy_changed,
    'c.txt': _rename_copy_base,
    'd.txt': _rename_copy_changed,
}


async def run_update(update=UPDATE, server=SERVER, tree=NEW_TREE):
    """
    Apply the update and assert the tree equals the new version.

    Args:
        update (bytes): Update pack data
        server (ServerFile): Server of the update
        tree (dict[str, bytes]): Expected working tree

    Returns:
        UpdateJob: The finished job
    """
    job = UpdateJob(update, server=server)
    assert await run_update_job(job)
    assert job.error == []
    assert read_tree() == tree
    assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')
    return job


async def run_update_job(job):
    """
    Run an update job and assert the complete log of the run.

    Args:
        job (UpdateJob): Job to run

    Returns:
        bool: Result of run()
    """
    with logger.mock_capture_writer() as capture:
        result = await job.run()
    assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Update done
"""
    return result


async def setup_app(pack=OLD_PACK):
    """
    Unpack a full pack into the app folder, like the client that has
    been running that version.

    Args:
        pack (bytes): Full pack of the version
    """
    with logger.mock_capture_writer() as capture:
        await UnpackJob(pack).run()
    assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""


# ════════════════════════════════════════════════════════════════════════════
#  version part
# ════════════════════════════════════════════════════════════════════════════


class TestUpdatePackVersions:
    """The version part of the update pack records both versions."""

    def test_update_pack_has_both_versions(self):
        """An update pack carries the new version and the old version,
        the non-empty old version is what tells it from a full pack."""
        assert UPDATE_DECODER.current_version == 'new'
        assert UPDATE_DECODER.old_version == 'old'

    def test_full_pack_has_current_version_only(self):
        """A full pack carries the current version, its old version is
        empty."""
        assert OLD_DECODER.current_version == 'old'
        assert OLD_DECODER.old_version == ''


# ════════════════════════════════════════════════════════════════════════════
#  job file
# ════════════════════════════════════════════════════════════════════════════


class TestJobFile:
    """write()."""

    def test_write_creates_job_file(self, app_folder):
        """write() stores the data to the job file for crash recovery."""
        UpdateJob(UPDATE).write()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == UPDATE


# ════════════════════════════════════════════════════════════════════════════
#  unpack phase
# ════════════════════════════════════════════════════════════════════════════


class TestUnpack:
    """unpack() phase: write tmp files, real files untouched."""

    @pytest.mark.trio
    async def test_unpack_writes_tmp_only(self, app_folder):
        """unpack() writes tmp files, real files stay untouched."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        # real files are not applied yet, the index is written by
        # replace() like any other file
        assert read_tree() == OLD_TREE
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == \
            bytes(OLD_DECODER.extract_index_pack())
        # the workspace has the job file and the tmp files
        assert os.listdir(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_unpack_does_not_write_job_file(self, app_folder):
        """unpack() does not write the job file, the caller does."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.unpack()
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace/job.pack')

    @pytest.mark.trio
    async def test_index_pack_prepared(self, app_folder):
        """unpack() decompresses the index record to a tmp file."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        # the index record is always written to the fixed new_index.pack
        # in the workspace, it must be the new index pack
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{UpdateJob.NEW_INDEX}'
        data = file_read_bytes(tmp)
        assert data == bytes(NEW_DECODER.extract_index_pack())
        # the tmp file is a valid index pack of the new version
        index_decoder = PackDecodeBase(data)
        index_decoder.validate_index()
        assert index_decoder.current_version == 'new'
        assert index_decoder.old_version == ''

    @pytest.mark.trio
    async def test_index_pack_written_after_run(self, app_folder):
        """After run() the local index pack is the new index pack."""
        await setup_app()
        await run_update()
        data = file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack')
        assert data == bytes(NEW_DECODER.extract_index_pack())
        # it must be a valid index pack of the new version
        decoder = PackDecodeBase(data)
        decoder.validate_index()
        assert decoder.current_version == 'new'

    @pytest.mark.trio
    async def test_pending_records(self, app_folder):
        """unpack() fills self.pending with the data records and
        pending_index with the index record."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        assert job.error == []
        pending = {item.info.path: item for item in job.pending}
        assert all(isinstance(item.info, IdxInfo) for item in job.pending)
        # deleted marker record, its target is removed in replace()
        deleted = pending['backend/legacy.py']
        assert deleted.info.edit == 2
        assert deleted.tmp == ''
        # the R / RM source files are moved: their deletion is derived by
        # replace_data() from the writes of the batch, so it is applied after
        # every write without a pending entry of its own
        assert 'scripts/run.sh' not in pending
        assert 'scripts/old_tool.py' not in pending
        # the index pack is the commit record, not a pending data file:
        # it is prepared to pending_index, replace_index() commits it
        assert '.pack/index.pack' not in pending
        index_pack = job.pending_index
        assert index_pack is not None
        assert index_pack.info.path == '.pack/index.pack'
        assert index_pack.info.edit == 1
        assert index_pack.tmp
        assert os.path.exists(index_pack.tmp)
        # a normal record carries the file info and the tmp file,
        # backend/a1.py is a 644 record, python writes 666 which is
        # accepted as-is, no mode change is scheduled
        added = pending['backend/a1.py']
        assert added.info.edit == 0
        assert added.tmp
        assert added.mode is None
        assert os.path.exists(added.tmp)


# ════════════════════════════════════════════════════════════════════════════
#  round-trip
# ════════════════════════════════════════════════════════════════════════════


class TestUpdateRoundtrip:
    """The update applies to the old working tree and produces the new one."""

    @pytest.mark.trio
    async def test_full_scenario(self, app_folder):
        """A realistic upgrade covering every record type at once."""
        await setup_app()
        await run_update()
        # the update pack covers every record type
        decoder = PackDecodeBase(UPDATE)
        edits = {info.edit for info in decoder.fileinfo.values()}
        assert edits == {0, 1, 2, 3}
        fileinfo = decoder.fileinfo
        # M with a zstd patch from the old file
        assert fileinfo['backend/main.py'].algo == 2
        assert fileinfo['backend/main.py'].source_lookback > 0
        # R (pure rename) and RM (renamed + modified)
        assert fileinfo['scripts/runner.sh'].edit == 3
        assert fileinfo['scripts/runner.sh'].data_size == 0
        assert fileinfo['scripts/new_tool.py'].edit == 3
        assert fileinfo['scripts/new_tool.py'].source_path == 'scripts/old_tool.py'
        # C records: from an unchanged old file (cross eol), and a copy chain
        assert fileinfo['docs/readme_copy.txt'].source_path == 'docs/readme.md'
        assert fileinfo['docs/readme_copy2.txt'].source_path == 'docs/readme_copy.txt'
        # the index pack is updated like a normal file, the old index
        # is recorded in the refinfo
        assert fileinfo['.pack/index.pack'].edit == 1
        assert fileinfo['.pack/index.pack'].source_path == '.pack/index.pack'
        assert '.pack/index.pack' in decoder.refinfo

    def test_pure_rename_sha1_restored(self, app_folder):
        """The pack stores no sha1 for a data-less record and an R record
        has no data: the decoder restores the sha1 from the source record,
        so the record is checked by content (its size alone would accept
        any file of that size, e.g. a leftover tmp file of another pack)."""
        decoder = PackDecodeBase(UPDATE)
        info = decoder.fileinfo['scripts/runner.sh']
        assert info.edit == 3
        assert info.data_size == 0
        assert info.sha1
        assert info.sha1 == decoder.refinfo['scripts/run.sh'].sha1

    @pytest.mark.trio
    async def test_rename_target_wrong_same_size_content(self, app_folder):
        """An R record is verified by content: a file of the same size at
        its target is rewritten, not accepted as already updated."""
        await setup_app()
        target = env.PROJECT_ROOT / 'scripts/runner.sh'
        wrong = b'#!/bin/sh\nset -e\necho "xyz"\n'
        assert len(wrong) == len(NEW['scripts/runner.sh'])
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(wrong)
        await run_update()
        assert file_read_bytes(target) == NEW['scripts/runner.sh']

    @pytest.mark.trio
    async def test_roundtrip_twice_is_idempotent(self, app_folder):
        """Running into a folder with valid files succeeds and skips."""
        await setup_app()
        await run_update()
        await run_update()

    @pytest.mark.trio
    async def test_unpack_replace_without_run(self, app_folder):
        """unpack() then replace() applies the changes, the caller runs."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        job.replace()
        assert read_tree() == NEW_TREE
        # the workspace is kept, run() cleans it up
        assert os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_skip_existing_valid_file(self, app_folder):
        """A valid new-version file is kept as-is."""
        await setup_app()
        notes = env.PROJECT_ROOT / 'docs/notes.txt'
        with open(notes, 'wb') as f:
            f.write(b'updated note\r\n')
        added = env.PROJECT_ROOT / 'backend/a1.py'
        with open(added, 'wb') as f:
            f.write(NEW['backend/a1.py'])
        await run_update()
        assert file_read_bytes(notes) == b'updated note\r\n'
        assert file_read_bytes(added) == NEW['backend/a1.py']

    @pytest.mark.trio
    async def test_empty_file(self, app_folder):
        """An empty added file is created as an empty file."""
        await setup_app()
        await run_update()
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/empty.txt') == b''

    @pytest.mark.trio
    async def test_deleted_marker_removes_file(self, app_folder):
        """D (deleted) marker files must not exist after replace()."""
        await setup_app()
        await run_update()
        assert not os.path.exists(env.PROJECT_ROOT / 'backend/legacy.py')

    @pytest.mark.trio
    async def test_renamed_source_removed(self, app_folder):
        """R / RM records move the source file, it must not exist."""
        await setup_app()
        await run_update()
        assert not os.path.exists(env.PROJECT_ROOT / 'scripts/run.sh')
        assert not os.path.exists(env.PROJECT_ROOT / 'scripts/old_tool.py')

    @pytest.mark.trio
    async def test_rename_source_removed_after_target(self, app_folder, monkeypatch):
        """The target of a rename is written before its source is
        removed: an interruption between the two keeps both files and
        the next run converges."""
        await setup_app()
        import alasio.deploy.pack.job_base as job_base
        original_file_remove = job_base.file_remove
        original_remove = job_base.atomic_remove

        def _fail(path):
            if str(path).replace('\\', '/').endswith('scripts/run.sh'):
                raise PermissionError('interrupted')
            return original_file_remove(path)

        def _fail_retry(path):
            # the retrying removal of a file the file system refuses: the
            # injected failure is not about the kind of the path, it must not
            # wait for the retries
            if str(path).replace('\\', '/').endswith('scripts/run.sh'):
                raise PermissionError('interrupted')
            return original_remove(path)
        monkeypatch.setattr(job_base, 'file_remove', _fail)
        monkeypatch.setattr(job_base, 'atomic_remove', _fail_retry)
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
ERROR | Failed to replace file: interrupted, keeping the workspace for the next run
"""
        # the target was written first, the source is still in place:
        # the renamed file is never missing on both paths
        assert file_read_bytes(env.PROJECT_ROOT / 'scripts/runner.sh') == NEW['scripts/runner.sh']
        assert file_read_bytes(env.PROJECT_ROOT / 'scripts/run.sh') == OLD['scripts/run.sh']
        # the next run removes the leftover source and converges
        monkeypatch.setattr(job_base, 'file_remove', original_file_remove)
        monkeypatch.setattr(job_base, 'atomic_remove', original_remove)
        assert await run_update_job(UpdateJob(UPDATE, server=SERVER))
        assert not os.path.exists(env.PROJECT_ROOT / 'scripts/run.sh')
        assert read_tree() == NEW_TREE

    @pytest.mark.trio
    async def test_writes_applied_before_deletions(self, app_folder, monkeypatch):
        """replace_data() applies every write before the first deletion,
        whatever the order of the pending list is: only the index commit
        closes the flow after them."""
        await setup_app()
        import alasio.deploy.pack.job_base as job_base
        original_replace = job_base.atomic_replace
        original_remove = job_base.file_remove
        calls = []

        def _replace(tmp, target):
            calls.append(('replace', str(target).replace('\\', '/')))
            return original_replace(tmp, target)

        def _remove(target):
            calls.append(('remove', str(target).replace('\\', '/')))
            return original_remove(target)
        monkeypatch.setattr(job_base, 'atomic_replace', _replace)
        # the optimistic unlink is the deletion of the common case: the
        # ordering of the two groups is what this test is about
        monkeypatch.setattr(job_base, 'file_remove', _remove)
        assert await run_update_job(UpdateJob(UPDATE, server=SERVER))
        kinds = [kind for kind, target in calls]
        first_remove = kinds.index('remove')
        # every data write lands before the first deletion
        assert kinds[:first_remove] == ['replace'] * first_remove
        # after the deletions the only write is the index commit
        assert all(
            target.endswith('index.pack')
            for kind, target in calls[first_remove:] if kind == 'replace'
        )
        assert calls[-1][0] == 'replace'
        assert calls[-1][1].endswith('index.pack')
        assert read_tree() == NEW_TREE

    @pytest.mark.trio
    async def test_mode_change_applied(self, app_folder):
        """A mode change (755 -> 644) is applied to a file whose
        content is unchanged, without rewriting the content."""
        # tools/tool.sh is 755 in the old version, 644 in the new one
        await setup_app()
        target = env.PROJECT_ROOT / 'tools/tool.sh'
        assert os.stat(target).st_mode & 0o111
        await run_update()
        assert not os.stat(target).st_mode & 0o111
        assert file_read_bytes(target) == NEW['tools/tool.sh'][0]


class TestCopiedSource:
    """The source lookup of a copied record."""

    @pytest.mark.trio
    async def test_read_from_registered_tmp(self, app_folder):
        """The tmp files this run wrote are registered per content: a
        copied record reads the content from the tmp file of the earlier
        record instead of walking the records or the working tree, so the
        whole copy chain (a1 -> a2 -> a3, App -> App2, readme_copy ->
        readme_copy2) resolves locally."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        assert job.error == []
        assert not os.path.exists(env.PROJECT_ROOT / 'backend/a2.py')
        # the copy writes its own tmp file: the tmp file it read is the one
        # of the earlier record and stays that record's own file, it is
        # moved to the target of that record by replace_data()
        pending = {item.info.path: item.tmp for item in job.pending}
        assert pending['backend/a1.py'] != pending['backend/a2.py']
        assert pending['backend/a2.py'] != pending['backend/a3.py']
        job.replace()
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/a1.py') == NEW['backend/a1.py']
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/a2.py') == NEW['backend/a2.py']
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/a3.py') == NEW['backend/a3.py']

    @pytest.mark.trio
    async def test_read_leftover_is_claimed_as_its_tmp(self, app_folder, monkeypatch):
        """A copied record that reads its source from a leftover claims
        the very file as its own tmp file: the file it read is the file
        it writes, there is no second name and no second file."""
        await setup_app()
        # the source record of the second copy cannot be computed (its own
        # source, the unchanged readme.md, is gone); the workspace holds a
        # stale leftover of the content and a valid one
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        decoder = PackDecodeBase(UPDATE)
        info = decoder.fileinfo['docs/readme_copy2.txt']
        stale = env.PROJECT_ROOT / f'.pack/workspace/{info.size}_{info.sha1.hex()}_0.tmp'
        os.makedirs(stale.uppath(), exist_ok=True)
        with open(stale, 'wb') as f:
            f.write(b'stale contents')
        leftover = env.PROJECT_ROOT / f'.pack/workspace/{info.size}_{info.sha1.hex()}_1.tmp'
        with open(leftover, 'wb') as f:
            f.write(b'# Website\r\n')
        import alasio.deploy.pack.job_update as module
        writes = []
        original = module.file_write

        def _counting(file, data):
            writes.append(file)
            return original(file, data)
        monkeypatch.setattr(module, 'file_write', _counting)
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        # the copied record read the valid leftover and claimed it: the tmp
        # file of the record is the file it read (not the stale leftover of
        # the lower rank, which the plain sequence would hand out), and the
        # file it read is not written again
        pending = {item.info.path: item for item in job.pending}
        assert pending['docs/readme_copy2.txt'].tmp == leftover
        assert leftover not in writes
        assert file_read_bytes(leftover) == b'# Website\r\n'


# an eol-only rename: the .gitattributes flips the txt rule and a.txt moves
# to b.txt with the same content, the encoder writes a pure R record (no data)
EOL_RENAME_REPO = make_repo({
    'old': {'.gitattributes': b'*.txt text eol=lf\n', 'a.txt': b'chained\n'},
    'new': {'.gitattributes': b'*.txt text eol=crlf\n', 'b.txt': b'chained\n'},
})
EOL_RENAME_OLD_PACK = b''.join(PackFull(EOL_RENAME_REPO, commit='old').iter_pack_data())
EOL_RENAME_NEW_PACK = b''.join(PackFull(EOL_RENAME_REPO, commit='new').iter_pack_data())
EOL_RENAME_UPDATE = b''.join(PackUpdate(
    PackFull(EOL_RENAME_REPO, commit='new'), 'old').iter_pack_data())
EOL_RENAME_DECODER = PackDecodeBase(EOL_RENAME_UPDATE)
EOL_RENAME_SERVER = MockServerFile()
EOL_RENAME_SERVER.register_version(
    'old', EOL_RENAME_OLD_PACK, bytes(PackDecodeBase(EOL_RENAME_OLD_PACK).extract_index_pack()))
EOL_RENAME_SERVER.register_version(
    'new', EOL_RENAME_NEW_PACK, bytes(PackDecodeBase(EOL_RENAME_NEW_PACK).extract_index_pack()))
# the working tree of the new version, the pack structure excluded
EOL_RENAME_NEW_TREE = {
    '.gitattributes': b'*.txt text eol=crlf\n',
    'b.txt': b'chained\r\n',
}


class TestEolRename:
    """A rename that only changes the eol of the file."""

    @pytest.mark.trio
    async def test_eol_only_rename(self, app_folder):
        """The record is a pure R (no data) and the client applies the eol
        of the record to the source blob: the moved file is CRLF."""
        info = EOL_RENAME_DECODER.fileinfo['b.txt']
        assert info.edit == 3
        assert info.data_size == 0
        assert info.eol == 1
        await setup_app(EOL_RENAME_OLD_PACK)
        job = UpdateJob(EOL_RENAME_UPDATE, server=EOL_RENAME_SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert read_tree() == EOL_RENAME_NEW_TREE


# ════════════════════════════════════════════════════════════════════════════
#  index pack update
# ════════════════════════════════════════════════════════════════════════════


class TestCopyChain:
    """Copied references: a source may be an earlier new record, the
    chain a.txt -> b.txt -> c.txt -> d.txt is decoded in record order."""

    @pytest.mark.trio
    async def test_chain_encoded_and_decoded(self, app_folder):
        """Every new file references the previous record, the decoder
        resolves the chain in record order."""
        await setup_app(CHAIN_OLD_PACK)
        # the encoder links b -> a, c -> b, d -> c
        fileinfo = CHAIN_DECODER.fileinfo
        assert fileinfo['b.txt'].source_path == 'a.txt'
        assert fileinfo['c.txt'].source_path == 'b.txt'
        assert fileinfo['d.txt'].source_path == 'c.txt'
        # the decoder reads the source from the tmp file of the earlier
        # record, the whole chain lands
        await run_update(CHAIN_UPDATE, server=CHAIN_SERVER, tree=CHAIN_NEW_TREE)

    @pytest.mark.trio
    async def test_chain_with_matched_source(self, app_folder, monkeypatch):
        """A source record that needs no write leaves no tmp file behind:
        the copies read the source content from the working tree instead,
        no download happens."""
        await setup_app(CHAIN_OLD_PACK)
        # the local b.txt already is the new content: the b.txt record
        # is skipped and writes no tmp file
        with open(env.PROJECT_ROOT / 'b.txt', 'wb') as f:
            f.write(b'chained\n')

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected, the content is local')
        monkeypatch.setattr(CHAIN_SERVER, 'get_file_data', _fail)
        job = UpdateJob(CHAIN_UPDATE, server=CHAIN_SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        # the copies of b.txt find no tmp file and read the working tree
        assert job.error == []
        job.replace()
        assert read_tree() == CHAIN_NEW_TREE


class TestRenameCopySource:
    """The rename source and the rename target serve as copy sources:
    the encoder links c.txt to a.txt and d.txt to b.txt."""

    @pytest.mark.trio
    async def test_copy_from_rename_source(self, app_folder, monkeypatch):
        """c.txt copies the old a.txt (the rename source), d.txt copies
        the new b.txt (the rename target), both resolve on the client."""
        await setup_app(RENAME_COPY_OLD_PACK)
        # the encoder: a.txt -> b.txt is a rename, c.txt copies the old
        # a.txt content, d.txt copies the rename target b.txt
        fileinfo = RENAME_COPY_DECODER.fileinfo
        assert fileinfo['b.txt'].edit == 3
        assert fileinfo['b.txt'].source_path == 'a.txt'
        assert fileinfo['c.txt'].edit == 0
        assert fileinfo['c.txt'].source_path == 'a.txt'
        assert fileinfo['d.txt'].edit == 0
        assert fileinfo['d.txt'].source_path == 'b.txt'
        # the old a.txt is a ref record (c.txt reads it from the working
        # tree), the rename target is not (read from its tmp file)
        assert 'a.txt' in RENAME_COPY_DECODER.refinfo
        assert 'b.txt' not in RENAME_COPY_DECODER.refinfo

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected, the content is local')
        monkeypatch.setattr(RENAME_COPY_SERVER, 'get_file_data', _fail)
        job = UpdateJob(RENAME_COPY_UPDATE, server=RENAME_COPY_SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        assert job.error == []
        job.replace()
        assert read_tree() == RENAME_COPY_NEW_TREE

    @pytest.mark.trio
    async def test_copy_from_matched_rename_target(self, app_folder, monkeypatch):
        """The rename target already matches locally (no tmp file): the
        copy of it reads the working tree instead, no download happens."""
        await setup_app(RENAME_COPY_OLD_PACK)
        # the local b.txt already is the new content: the b.txt record
        # is skipped and writes no tmp file
        with open(env.PROJECT_ROOT / 'b.txt', 'wb') as f:
            f.write(_rename_copy_changed)

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected, the content is local')
        monkeypatch.setattr(RENAME_COPY_SERVER, 'get_file_data', _fail)
        job = UpdateJob(RENAME_COPY_UPDATE, server=RENAME_COPY_SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        assert job.error == []
        job.replace()
        assert read_tree() == RENAME_COPY_NEW_TREE


class TestIndexUpdate:
    """The index pack is updated like a normal file of the update,
    the local index is verified against the refinfo."""

    @pytest.mark.trio
    async def test_missing_index_downloaded(self, app_folder):
        """A missing local index pack is downloaded from the server."""
        await setup_app(_simple_old_pack)
        os.remove(env.PROJECT_ROOT / '.pack/index.pack')
        job = UpdateJob(SIMPLE_UPDATE, server=SIMPLE_SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == SIMPLE_NEW_INDEX
        assert read_tree() == {'keep.txt': b'keep\n', 'add.txt': b'hello\n'}

    @pytest.mark.trio
    async def test_corrupt_index_downloaded(self, app_folder):
        """A corrupt local index pack is downloaded from the server."""
        await setup_app(_simple_old_pack)
        bad = bytearray(file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack'))
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        job = UpdateJob(SIMPLE_UPDATE, server=SIMPLE_SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == SIMPLE_NEW_INDEX
        assert read_tree() == {'keep.txt': b'keep\n', 'add.txt': b'hello\n'}

    @pytest.mark.trio
    async def test_foreign_index_downloaded(self, app_folder):
        """A self-consistent but wrong local index is downloaded: it
        fails the refinfo size + sha1 check of the update pack."""
        await setup_app(_simple_old_pack)
        # the local index is a valid index pack of another version,
        # its own checksum passes but the refinfo check does not
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(OTHER_INDEX)
        job = UpdateJob(SIMPLE_UPDATE, server=SIMPLE_SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == SIMPLE_NEW_INDEX
        assert read_tree() == {'keep.txt': b'keep\n', 'add.txt': b'hello\n'}

    @pytest.mark.trio
    async def test_corrupt_index_still_updates(self, app_folder):
        """A corrupt local index does not stop the update, the index
        is downloaded again."""
        await setup_app()
        bad = bytearray(file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack'))
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == \
            bytes(NEW_DECODER.extract_index_pack())
        assert read_tree() == NEW_TREE

    @pytest.mark.trio
    async def test_missing_index_no_server(self, app_folder):
        """A missing index pack and no server leaves the record in
        error."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / '.pack/index.pack')
        job = UpdateJob(UPDATE)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download the content of 1 files: no server provided
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['.pack/index.pack']
        # the flow did not succeed: the workspace is kept as the resume
        # base of the next run
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == UPDATE


# ════════════════════════════════════════════════════════════════════════════
#  index checksum
# ════════════════════════════════════════════════════════════════════════════


async def prepare_record_check():
    """
    A job whose update records are prepared and whose trusted index is ready.

    Returns:
        UpdateJob: The job, its update pack decoded in unpack()
    """
    await setup_app()
    job = UpdateJob(UPDATE, server=SERVER)
    await job.tmp_manager_init()
    job.write()
    await trio.to_thread.run_sync(job.unpack)
    await job.download()
    job.index_checksum = NEW_DECODER.index_checksum
    return job


class TestUpdateRecords:
    """The update pack records cross-checked against the trusted index."""

    @pytest.mark.trio
    async def test_a_valid_pack_matches(self, app_folder):
        """The pack generated from the same old and new versions passes."""
        job = await prepare_record_check()
        assert await job._validate_update_records()

    @pytest.mark.trio
    async def test_a_wrong_file_record_is_refused(self, app_folder):
        """A new-side record that differs from the trusted index is refused."""
        job = await prepare_record_check()
        path = next(
            path for path, info in job._decoder.fileinfo.items()
            if path != job.index_rel and info.edit != 2)
        info = job._decoder.fileinfo[path]
        job._decoder.fileinfo[path] = msgspec.structs.replace(info, size=info.size + 1)
        with pytest.raises(UpdateRecordError, match='does not match the trusted index'):
            await job._validate_update_records()

    @pytest.mark.trio
    async def test_a_deletion_outside_the_old_index_is_refused(self, app_folder):
        """A deletion of a file neither the old index nor a previous run owns
        is refused: an update pack may never delete a user file."""
        job = await prepare_record_check()
        job._decoder.fileinfo['user.txt'] = IdxInfo(path='user.txt', edit=2)
        with pytest.raises(UpdateRecordError, match='not a file of the old index'):
            await job._validate_update_records()

    @pytest.mark.trio
    async def test_a_deletion_of_a_trusted_file_is_refused(self, app_folder):
        """A deletion record for a path the trusted index keeps is refused."""
        job = await prepare_record_check()
        path = next(path for path in NEW_DECODER.fileinfo if path != job.index_rel)
        job._decoder.fileinfo[path] = IdxInfo(path=path, edit=2)
        with pytest.raises(UpdateRecordError, match='trusted index keeps'):
            await job._validate_update_records()

    @pytest.mark.trio
    async def test_a_wrong_refinfo_is_refused(self, app_folder):
        """The old side of the update must describe the local old index."""
        job = await prepare_record_check()
        job._decoder.refinfo['user.txt'] = RefInfo(
            path='user.txt', size=1, sha1=b'\x01' * 20)
        with pytest.raises(UpdateRecordError, match='does not match the old index'):
            await job._validate_update_records()

    @pytest.mark.trio
    async def test_a_wrong_record_fails_before_replace(self, app_folder):
        """A record mismatch fails the run, keeps the old tree and discards
        the workspace of the bad pack."""

        class WrongRecordJob(UpdateJob):
            """An update whose new-side record is altered after unpacking."""

            def unpack(self):
                super().unpack()
                path = next(
                    path for path, info in self._decoder.fileinfo.items()
                    if path != self.index_rel and info.edit != 2)
                info = self._decoder.fileinfo[path]
                self._decoder.fileinfo[path] = msgspec.structs.replace(
                    info, size=info.size + 1)

        await setup_app()
        job = WrongRecordJob(
            UPDATE, server=SERVER,
            expected_old_version='old', expected_new_version='new')
        job.index_checksum = NEW_DECODER.index_checksum
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.fd.any_contains('does not match the trusted index')
        assert capture.fd.any_contains('discarding the workspace')
        assert read_tree() == OLD_TREE
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_a_dropped_deletion_is_added_from_the_old_index(self, app_folder):
        """A pack that forgets a deletion cannot leave an old file behind:
        _validate_remaining() adds the old index path the trusted index lost."""

        class DroppedDeletionJob(UpdateJob):
            """An update whose deletion record is removed after unpacking."""

            def unpack(self):
                super().unpack()
                path = next(
                    path for path, info in self._decoder.fileinfo.items()
                    if info.edit == 2 and path != self.index_rel)
                self._dropped = path
                del self._decoder.fileinfo[path]
                self.pending = [
                    pending for pending in self.pending
                    if not (pending.info.edit == 2 and pending.info.path == path)
                ]

        await setup_app()
        job = DroppedDeletionJob(
            UPDATE, server=SERVER,
            expected_old_version='old', expected_new_version='new')
        job.index_checksum = NEW_DECODER.index_checksum
        assert await run_update_job(job)
        assert job._dropped in OLD_TREE
        assert job._dropped not in NEW_TREE
        assert job._dropped not in read_tree()
        assert read_tree() == NEW_TREE


class TestIndexChecksum:
    """The index pack prepared by the update is bound to the trusted one."""

    @pytest.mark.trio
    async def test_the_validated_index_is_cached(self, app_folder, monkeypatch):
        """The index is read and validated on the first await only, later
        awaits return the same decoder."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        await trio.to_thread.run_sync(job.unpack)
        await job.download()
        job.index_checksum = NEW_DECODER.index_checksum
        reads = []
        read_bytes = job_update.atomic_read_bytes

        def counting_read_bytes(path, *args, **kwargs):
            reads.append(path)
            return read_bytes(path, *args, **kwargs)

        monkeypatch.setattr(job_update, 'atomic_read_bytes', counting_read_bytes)
        assert reads == []
        first = await job._get_validated_index
        assert first.index_checksum == NEW_DECODER.index_checksum
        assert reads == [job.workspace.joinpath(job.NEW_INDEX)]
        assert await job._get_validated_index is first
        assert reads == [job.workspace.joinpath(job.NEW_INDEX)]

    @pytest.mark.trio
    async def test_another_index_is_refused_before_replace(self, app_folder):
        """A pack that carries the right version pair but another index fails
        after preparing the records and before any target file changes."""
        await setup_app()
        job = UpdateJob(
            WRONG_INDEX_UPDATE, server=SERVER,
            expected_old_version='old', expected_new_version='new')
        job.index_checksum = NEW_DECODER.index_checksum
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: The update pack produces an index pack with checksum "{WRONG_INDEX_CHECKSUM}", expected "{NEW_DECODER.index_checksum}", discarding the workspace
"""
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')
        assert read_tree() == OLD_TREE
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == \
            bytes(OLD_DECODER.extract_index_pack())


# ════════════════════════════════════════════════════════════════════════════
#  expected version pair
# ════════════════════════════════════════════════════════════════════════════


class TestVersionPair:
    """The version pair the update pack records inside."""

    @pytest.mark.parametrize("old, new, message", [
        ('other', 'new', 'updates from'),
        ('old', 'other', 'installs'),
    ])
    def test_an_update_pack_of_another_pair_is_rejected(self, old, new, message):
        """A self-consistent pack of another version pair is refused before
        any record is prepared."""
        job = UpdateJob(UPDATE, expected_old_version=old, expected_new_version=new)
        with pytest.raises(ValueError, match=message):
            job.unpack()


# ════════════════════════════════════════════════════════════════════════════
#  source repair
# ════════════════════════════════════════════════════════════════════════════


class TestSourceDownload:
    """A source that fails the size + sha1 check: the content of the
    record is downloaded from the new full pack instead."""

    @pytest.mark.trio
    async def test_missing_copied_source_downloaded(self, app_folder):
        """A missing old file of a C record: the copy is downloaded,
        the missing source is repaired by the remaining check."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        # the copies are downloaded from the new full pack
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme_copy.txt') == b'# Website\r\n'
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme_copy2.txt') == b'# Website\r\n'
        # the missing unchanged source is repaired by the remaining
        # check against the new index
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme.md') == b'# Website\n'
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_damaged_patch_source_downloaded(self, app_folder):
        """A wrong old file of an M record: the record is downloaded,
        its target path is the source path, the tree is complete."""
        await setup_app()
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'corrupt content')
        await run_update()

    @pytest.mark.trio
    async def test_missing_rename_source_downloaded(self, app_folder):
        """A missing old file of an R record: the moved file is
        downloaded, the tree is complete."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'scripts/run.sh')
        await run_update()

    @pytest.mark.trio
    async def test_missing_rm_source_downloaded(self, app_folder):
        """A missing old file of an RM record: the moved file is
        downloaded, the tree is complete."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'scripts/old_tool.py')
        await run_update()

    @pytest.mark.trio
    async def test_damaged_rename_source_removed(self, app_folder):
        """A source of an R / RM record that fails the size + sha1 check is
        downloaded from the full pack, and the damaged source is removed with
        the move: the new version has no file at that path.

        The record stays in error until download() fetches it, so the deletion
        can not be scheduled by unpack(): it follows the write of the target,
        and a target that was never written leaves its source alone.
        """
        await setup_app()
        with open(env.PROJECT_ROOT / 'scripts/run.sh', 'wb') as f:
            f.write(b'the user edited this file\n')
        with open(env.PROJECT_ROOT / 'scripts/old_tool.py', 'wb') as f:
            f.write(b'the user edited this one too\n')

        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)

        assert job.error == []
        assert not os.path.exists(env.PROJECT_ROOT / 'scripts/run.sh')
        assert not os.path.exists(env.PROJECT_ROOT / 'scripts/old_tool.py')
        assert read_tree() == NEW_TREE

    @pytest.mark.trio
    async def test_eol_mismatch_source_fixed_without_download(self, app_folder, monkeypatch):
        """A source whose EOL differs is converted, no download happens."""
        await setup_app()
        with open(env.PROJECT_ROOT / 'docs/readme.md', 'wb') as f:
            f.write(b'# Website\r\n')

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected for an EOL mismatch')
        monkeypatch.setattr(SERVER, 'get_file_data', _fail)
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        # the copy records are computed from the converted source blob,
        # the copies keep their own eol (crlf)
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme_copy.txt') == b'# Website\r\n'
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme_copy2.txt') == b'# Website\r\n'

    @pytest.mark.trio
    async def test_unsolvable_stays_in_error(self, app_folder, monkeypatch):
        """A record that cannot be downloaded stays in error."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        monkeypatch.setattr(SERVER, 'get_file_data', bad_content())
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download docs/readme_copy.txt: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to download docs/readme_copy2.txt: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to download docs/readme.md: Failed to decode header: not a pack file: b'bad '
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 3 file(s) stayed in error, the workspace is kept for the next run
"""
        # the failed copies and the missing unchanged source (failed
        # in the remaining check) stay in error
        assert [item.info.path for item in job.error] == \
            ['docs/readme_copy.txt', 'docs/readme_copy2.txt', 'docs/readme.md']
        # the other changes are still applied, the workspace is kept for
        # the next run to resume: the failed records are retried from it
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/a1.py') == NEW['backend/a1.py']
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == UPDATE
        # the new index pack is not committed: the local version does
        # not advance, the next check still sees the update available
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == \
            bytes(OLD_DECODER.extract_index_pack())

    @pytest.mark.trio
    async def test_no_server_sources_unsolvable(self, app_folder):
        """A missing server leaves the failed records in error."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        job = UpdateJob(UPDATE)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download the content of 2 files: no server provided
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 2 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == \
            ['docs/readme_copy.txt', 'docs/readme_copy2.txt']


class TestValidateRemaining:
    """UpdateJob verifies the local files not covered by the update pack."""

    @pytest.mark.trio
    async def test_damaged_unchanged_file_repaired(self, app_folder):
        """A damaged unchanged file is repaired with the new index."""
        await setup_app()
        # data/blob.png is unchanged between the versions, it is not a
        # record of the update pack
        target = env.PROJECT_ROOT / 'data/blob.png'
        with open(target, 'wb') as f:
            f.write(b'corrupt content')
        await run_update()
        assert file_read_bytes(target) == NEW['data/blob.png']

    @pytest.mark.trio
    async def test_remaining_download_failed_stays_in_error(self, app_folder, monkeypatch):
        """A remaining file that cannot be downloaded stays in error."""
        await setup_app()
        target = env.PROJECT_ROOT / 'data/blob.png'
        with open(target, 'wb') as f:
            f.write(b'corrupt content')
        monkeypatch.setattr(SERVER, 'get_file_data', bad_content())
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download data/blob.png: Failed to decode header: not a pack file: b'bad '
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['data/blob.png']

    @pytest.mark.trio
    async def test_index_failed_skips_remaining(self, app_folder, monkeypatch):
        """The remaining check is skipped when the index record failed."""
        await setup_app()
        bad = bytearray(file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack'))
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        # the damaged unchanged file stays damaged: the remaining check
        # is skipped, the local index is not the new one
        target = env.PROJECT_ROOT / 'data/blob.png'
        with open(target, 'wb') as f:
            f.write(b'corrupt content')
        monkeypatch.setattr(SERVER, 'get_index_pack', bad_content())
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download .pack/index.pack: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to validate the remaining files: the index pack record failed
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['.pack/index.pack']
        assert file_read_bytes(target) == b'corrupt content'

    @pytest.mark.trio
    async def test_no_server_skips_remaining(self, app_folder):
        """The remaining check is skipped without a server."""
        await setup_app()
        target = env.PROJECT_ROOT / 'data/blob.png'
        with open(target, 'wb') as f:
            f.write(b'corrupt content')
        job = UpdateJob(UPDATE)
        assert await run_update_job(job)
        assert job.error == []
        # the damaged remaining file is left as-is, no server to repair it
        assert file_read_bytes(target) == b'corrupt content'

    @pytest.mark.trio
    async def test_new_fileinfo_keeps_full_records(self, app_folder):
        """_validate_remaining() replaces the fileinfo cache of the new
        index decoder with the filtered view of the remaining check, the
        bound self.new_fileinfo keeps the full records of the new
        version."""
        await setup_app()
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        # a file the update pack itself records is still part of the
        # bound dict, the filtered view of the remaining check drops it
        assert 'backend/a1.py' in job.new_fileinfo
        # an unchanged file: no record of the update pack, only the new
        # index records it
        assert 'docs/readme.md' in job.new_fileinfo
        # a path deleted by the update is no record of the new version
        assert 'backend/legacy.py' not in job.new_fileinfo

    @pytest.mark.trio
    async def test_tmp_files_unique_across_the_flow(self, app_folder):
        """The update job and its nested reset write into the same
        workspace, so they share the tmp manager: no two records of the
        flow get the same tmp file (replace_data() moves every tmp file
        once), the counters continue with the records of the update."""
        await setup_app()
        # the missing source sends the two copied records to the download
        # of the update job, the nested reset repairs the source itself
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        job = UpdateJob(UPDATE, server=SERVER)
        job.write()
        assert await run_update_job(job)
        assert job.error == []
        names = {
            item.info.path: item.tmp
            for item in job.pending if item.tmp
        }
        assert len(set(names.values())) == len(names)
        # the two copied records of the update pack are rank 0 and 1 of
        # their content, the nested reset continues at rank 2
        assert names['docs/readme_copy.txt'].endswith('_0.tmp')
        assert names['docs/readme_copy2.txt'].endswith('_1.tmp')
        assert names['docs/readme.md'].endswith('_2.tmp')


# ════════════════════════════════════════════════════════════════════════════
#  download phase
# ════════════════════════════════════════════════════════════════════════════


class TestDownload:
    """download(): fetch the content of the failed records from the
    server and write their tmp files."""

    @pytest.mark.trio
    async def test_download_failed_records(self, app_folder):
        """The failed records are downloaded to tmp files."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        job = UpdateJob(UPDATE, server=SERVER)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        # the copied records cannot be computed without the source
        assert [item.info.path for item in job.error] == \
            ['docs/readme_copy.txt', 'docs/readme_copy2.txt']
        await job.download()
        assert job.error == []
        # the records are downloaded from the new full pack, the source
        # is not in pending
        paths = {item.info.path for item in job.pending}
        assert 'docs/readme.md' not in paths
        copy = next(item for item in job.pending if item.info.path == 'docs/readme_copy.txt')
        assert copy.tmp
        assert os.path.exists(copy.tmp)
        assert file_read_bytes(copy.tmp) == b'# Website\r\n'
        copy2 = next(item for item in job.pending if item.info.path == 'docs/readme_copy2.txt')
        assert file_read_bytes(copy2.tmp) == b'# Website\r\n'

    @pytest.mark.trio
    async def test_download_reuse_tmp(self, app_folder, monkeypatch):
        """A leftover tmp file that passes the check is reused."""
        await setup_app()
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        # write a valid tmp file at the record tmp name, the run should
        # reuse it: the name is {size}_{sha1hex}_{rank}, the copied record
        # is the first one of its content (readme_copy2.txt shares the
        # content, it is rank 1)
        decoder = PackDecodeBase(UPDATE)
        info = decoder.fileinfo['docs/readme_copy.txt']
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{info.size}_{info.sha1.hex()}_0.tmp'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(b'# Website\r\n')

        # the copy record is served from the leftover tmp without a
        # download; the second copy is downloaded by the update job, the
        # missing readme.md is repaired by the remaining check from the
        # content the downloads registered: two downloads less than
        # without the leftover
        original = SERVER.get_file_data
        calls = []

        async def _serve(decoder, info):
            calls.append(info.data_start)
            return await original(decoder, info)
        monkeypatch.setattr(SERVER, 'get_file_data', _serve)
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        # the leftover was claimed as the tmp file of one of the records
        # (it is moved to its target by replace_data(), no rewrite)
        assert tmp in {item.tmp for item in job.pending}
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme_copy.txt') == b'# Website\r\n'
        # the missing unchanged source is repaired by the remaining check
        assert file_read_bytes(env.PROJECT_ROOT / 'docs/readme.md') == b'# Website\n'
        # only the second copy is downloaded: the first copy reads the
        # leftover, the remaining check reads the content the download
        # phase registered (see ResetJob._read_available())
        assert len(calls) == 1
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_download_no_error_is_noop(self, app_folder, monkeypatch):
        """A healthy tree needs no download."""
        await setup_app()

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected for a healthy tree')
        monkeypatch.setattr(SERVER, 'get_file_data', _fail)
        job = UpdateJob(UPDATE, server=SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert read_tree() == NEW_TREE

    @pytest.mark.trio
    async def test_index_download_failed_stays_in_error(self, app_folder, monkeypatch):
        """A broken index pack that cannot be downloaded stays in error."""
        await setup_app()
        # corrupt the local index so the index record fails the
        # refinfo check in unpack()
        bad = bytearray(file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack'))
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        # the server index pack is broken too, the record is unsolvable
        monkeypatch.setattr(SERVER, 'get_index_pack', bad_content())
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download .pack/index.pack: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to validate the remaining files: the index pack record failed
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['.pack/index.pack']
        # the local index is not replaced, the workspace is kept as the
        # resume base of the next run
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == bytes(bad)
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == UPDATE

    @pytest.mark.trio
    async def test_index_download_http_error_stays_in_error(self, app_folder, monkeypatch):
        """A network error while downloading the index pack keeps the
        record in error."""
        await setup_app()
        # corrupt the local index so the index record fails the
        # refinfo check in unpack()
        bad = bytearray(file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack'))
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)

        async def _raise(*args, **kwargs):
            request = httpx2.Request('GET', 'http://mock/new/full.pack')
            response = httpx2.Response(500, request=request)
            raise httpx2.HTTPStatusError(
                '500 Internal Server Error', request=request, response=response)
        monkeypatch.setattr(SERVER, 'get_index_pack', _raise)
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download .pack/index.pack: 500 Internal Server Error
WARNING | Failed to validate the remaining files: the index pack record failed
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['.pack/index.pack']

    @pytest.mark.trio
    async def test_missing_index_and_download_failed(self, app_folder, monkeypatch):
        """The index pack cannot be downloaded and the local index is
        missing: every failed record stays in error."""
        await setup_app()
        # the local index is missing and the copied records cannot be
        # computed without their source
        os.remove(env.PROJECT_ROOT / '.pack/index.pack')
        os.remove(env.PROJECT_ROOT / 'docs/readme.md')
        monkeypatch.setattr(SERVER, 'get_index_pack', bad_content())
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to download .pack/index.pack: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to validate the remaining files: the index pack record failed
INFO | Replacing files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: 3 file(s) stayed in error, the workspace is kept for the next run
"""
        # the offsets are unavailable: the index record and every
        # record that could not be computed locally stay in error
        assert [item.info.path for item in job.error] == [
            '.pack/index.pack', 'docs/readme_copy.txt', 'docs/readme_copy2.txt']
        # the flow did not succeed: the workspace is kept as the resume
        # base of the next run
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == UPDATE


# ════════════════════════════════════════════════════════════════════════════
#  caller flow
# ════════════════════════════════════════════════════════════════════════════


class TestCallerFlow:
    """The exact caller usage of UpdateJob."""

    @pytest.mark.trio
    async def test_a_new_flow_converges_a_failed_run(self, app_folder):
        """A flow is always a new one: the job file of a previous run is a
        record (its records join the deletion base), never a task to
        resume -- a fresh UpdateJob of the same pack converges the tree."""
        await setup_app()
        # the state a failed run leaves: the job file of the update pack
        # written, no file of it applied
        UpdateJob(UPDATE, server=SERVER).write()
        job = UpdateJob(UPDATE, server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Update done
"""
        assert read_tree() == NEW_TREE
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == \
            bytes(NEW_DECODER.extract_index_pack())
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    def test_invalid_pack_raises(self, app_folder):
        """Not a pack file raises PackDecodeError."""
        with pytest.raises(PackDecodeError):
            UpdateJob(b'not a pack file').unpack()

    def test_full_pack_rejected(self, app_folder):
        """A full pack without an old version is rejected."""
        with pytest.raises(ValueError, match='update pack'):
            UpdateJob(OLD_PACK).unpack()

    def test_corrupt_update_pack_raises(self, app_folder):
        """An update pack with a corrupted data section fails validation."""
        decoder = PackDecodeBase(UPDATE)
        index_end = 5 + len(decoder.index_section)
        bad = bytearray(UPDATE)
        bad[index_end + 100] ^= 0xFF
        with pytest.raises(PackDecodeError):
            UpdateJob(bytes(bad)).unpack()

    def test_failure_keeps_job_file(self, app_folder):
        """job.pack survives a failed run: the next flow takes its records
        as a deletion base and its tmp files as a cache."""
        decoder = PackDecodeBase(UPDATE)
        index_end = 5 + len(decoder.index_section)
        bad = bytearray(UPDATE)
        bad[index_end + 100] ^= 0xFF
        job = UpdateJob(bytes(bad))
        job.write()
        with pytest.raises(PackDecodeError):
            job.unpack()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == bytes(bad)

    @pytest.mark.trio
    async def test_run_failure_keeps_the_workspace(self, app_folder):
        """A failed run logs a warning and keeps the workspace for the
        next run to resume."""
        await setup_app()
        decoder = PackDecodeBase(UPDATE)
        index_end = 5 + len(decoder.index_section)
        bad = bytearray(UPDATE)
        bad[index_end + 100] ^= 0xFF
        job = UpdateJob(bytes(bad), server=SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
WARNING | Failed to update: Failed to validate data checksum: checksum mismatch, keeping the workspace for the next run
"""
        # the job file of the failed run is the resume base of the next
        # run, the tmp files written so far are its cache
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == bytes(bad)


# ════════════════════════════════════════════════════════════════════════════
#  empty folder cleanup
# ════════════════════════════════════════════════════════════════════════════


# three versions where the middle one added b.txt and the last one dropped
# it again: b.txt is in no pack of the V1 -> V3 transition, it is on disk
# only because a flow failed half way through V2
INTER_REPO = make_repo({
    'old': {'a.txt': b'a\n', 'keep.txt': b'keep\n'},
    'new': {'a.txt': b'a\n', 'keep.txt': b'keep\n', 'b.txt': b'b\n'},
    'newer': {'a.txt': b'a\n', 'keep.txt': b'keep\n', 'c.txt': b'c\n'},
})
INTER_FULL_OLD = b''.join(PackFull(INTER_REPO, commit='old').iter_pack_data())
INTER_FULL_NEW = b''.join(PackFull(INTER_REPO, commit='new').iter_pack_data())
INTER_FULL_NEWER = b''.join(PackFull(INTER_REPO, commit='newer').iter_pack_data())
INTER_UPDATE_12 = b''.join(PackUpdate(PackFull(INTER_REPO, commit='new'), 'old').iter_pack_data())
INTER_UPDATE_13 = b''.join(PackUpdate(PackFull(INTER_REPO, commit='newer'), 'old').iter_pack_data())
INTER_INDEX_1 = bytes(PackDecodeBase(INTER_FULL_OLD).extract_index_pack())
INTER_TREE_1 = {'a.txt': b'a\n', 'keep.txt': b'keep\n'}
INTER_TREE_3 = {'a.txt': b'a\n', 'keep.txt': b'keep\n', 'c.txt': b'c\n'}
INTER_SERVER = MockServerFile()
INTER_SERVER.register_version('old', INTER_FULL_OLD, INTER_INDEX_1)
INTER_SERVER.register_version(
    'new', INTER_FULL_NEW, bytes(PackDecodeBase(INTER_FULL_NEW).extract_index_pack()))
INTER_SERVER.register_version(
    'newer', INTER_FULL_NEWER, bytes(PackDecodeBase(INTER_FULL_NEWER).extract_index_pack()))
INTER_SERVER.register_update('old', 'new', INTER_UPDATE_12)
INTER_SERVER.register_update('old', 'newer', INTER_UPDATE_13)
# a server whose latest version is V1 (the V2 release was withdrawn)
INTER_ROLLBACK_SERVER = MockServerFile()
INTER_ROLLBACK_SERVER.register_version('old', INTER_FULL_OLD, INTER_INDEX_1)


async def unpack_intermediate():
    """
    Build the state a failed V1 -> V2 apply leaves.

    The failed run kept its workspace (job.pack and the tmp files, see the
    jobs' run()): the job file of the V1 -> V2 update pack is in the
    workspace, b.txt (the file only V2 has) is on disk - the files the
    failed run applied before the failure - and the local index is still
    V1 (it is committed only when the flow fully succeeds).
    """
    await setup_app(INTER_FULL_OLD)
    UpdateJob(INTER_UPDATE_12, server=INTER_SERVER).write()
    with open(env.PROJECT_ROOT / 'b.txt', 'wb') as f:
        f.write(b'b\n')
    assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == INTER_UPDATE_12


class TestIntermediateLeftovers:
    """The files of an intermediate version, recorded by nothing.

    A flow that fails half way applies the files it computed and does not
    commit the local index: a file that only the intermediate version has
    is left in the tree while no index and no pack of the two versions a
    later flow compares records it. The records of the job file of the
    failed run (a pack, kept with the rest of the workspace) join the
    deletion base, so those files are removed like the leftover files of
    the old version.
    """

    @pytest.mark.trio
    async def test_update_removes_intermediate_file(self, app_folder):
        """The retry that goes to V3 removes b.txt (only V2 has it)."""
        await unpack_intermediate()
        # the premise: b.txt is neither in the local index nor in the
        # update pack the retry applies
        assert 'b.txt' not in PackDecodeBase(INTER_INDEX_1).fileinfo
        assert 'b.txt' not in PackDecodeBase(INTER_UPDATE_13).fileinfo
        job = UpdateJob(INTER_UPDATE_13, server=INTER_SERVER)
        # the deletion base: the records of the job file of the failed run
        assert 'b.txt' in job.residue_fileinfo
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Updating files to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Update done
"""
        assert not os.path.exists(env.PROJECT_ROOT / 'b.txt')
        assert read_tree() == INTER_TREE_3

    @pytest.mark.trio
    async def test_rebuild_removes_intermediate_file(self, app_folder):
        """The rebuild from the latest index removes b.txt too."""
        await unpack_intermediate()
        job = RebuildJob(INTER_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Rebuilding files to "{env.PROJECT_ROOT}"
INFO | Rebuild done
"""
        assert not os.path.exists(env.PROJECT_ROOT / 'b.txt')
        assert read_tree() == INTER_TREE_3

    @pytest.mark.trio
    async def test_reset_removes_intermediate_file(self, app_folder):
        """A reset (the latest version is the local one) removes b.txt
        as well: the withdrawn V2 release leaves no file behind."""
        await unpack_intermediate()
        job = ResetJob(INTER_ROLLBACK_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
INFO | Reset done
"""
        assert not os.path.exists(env.PROJECT_ROOT / 'b.txt')
        assert read_tree() == INTER_TREE_1


class TestEmptyFolderCleanup:
    """The folders left empty by the deleted files are removed."""

    @pytest.mark.trio
    async def test_deleted_folder_removed(self, app_folder):
        """The update deletes the last files of a folder, the folder is
        removed."""
        await setup_app(FOLDER_OLD_PACK)
        assert os.path.isdir(env.PROJECT_ROOT / 'pkg')
        job = UpdateJob(FOLDER_UPDATE, server=FOLDER_SERVER)
        assert await run_update_job(job)
        assert job.error == []
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg')
        assert read_tree() == FOLDER_NEW_TREE
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_empty_folder_chain_removed(self, app_folder):
        """A folder chain that becomes empty is removed bottom-up."""
        await setup_app(FOLDER_OLD_PACK)
        assert os.path.isdir(env.PROJECT_ROOT / 'a/b/c')
        job = UpdateJob(FOLDER_UPDATE, server=FOLDER_SERVER)
        assert await run_update_job(job)
        assert not os.path.exists(env.PROJECT_ROOT / 'a')

    @pytest.mark.trio
    async def test_unchanged_file_keeps_folder(self, app_folder):
        """A folder that still holds an unchanged file of the new version
        is kept."""
        await setup_app(FOLDER_OLD_PACK)
        job = UpdateJob(FOLDER_UPDATE, server=FOLDER_SERVER)
        assert await run_update_job(job)
        assert not os.path.exists(env.PROJECT_ROOT / 'keep/gone.txt')
        assert file_read_bytes(env.PROJECT_ROOT / 'keep/keep.txt') == b'keep\n'

    @pytest.mark.trio
    async def test_user_file_keeps_folder(self, app_folder):
        """A folder that still holds a file the update does not manage is
        kept."""
        await setup_app(FOLDER_OLD_PACK)
        user = env.PROJECT_ROOT / 'pkg/notes.txt'
        with open(user, 'wb') as f:
            f.write(b'my notes')
        job = UpdateJob(FOLDER_UPDATE, server=FOLDER_SERVER)
        assert await run_update_job(job)
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/tool.py')
        assert file_read_bytes(user) == b'my notes'

    @pytest.mark.trio
    async def test_no_server_still_removes_folder(self, app_folder):
        """No server: the new index is unavailable, the deleted markers
        do not make the folder non-empty and os.rmdir() confirms it, the
        folder is removed too. keep/ is kept by the unchanged file."""
        await setup_app(FOLDER_OLD_PACK)
        job = UpdateJob(FOLDER_UPDATE)
        assert await run_update_job(job)
        assert job.error == []
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg')
        assert not os.path.exists(env.PROJECT_ROOT / 'a')
        assert file_read_bytes(env.PROJECT_ROOT / 'keep/keep.txt') == b'keep\n'

    @pytest.mark.trio
    async def test_unknown_new_fileinfo_keeps_folder(self, app_folder):
        """Without the records of the new version (new_fileinfo empty)
        the emptiness is decided by os.rmdir() only: a folder holding a
        file is kept, an empty one is removed."""
        await setup_app(FOLDER_OLD_PACK)
        job = UpdateJob(FOLDER_UPDATE)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        job.new_fileinfo = {}
        job.replace()
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg')
        assert not os.path.exists(env.PROJECT_ROOT / 'a')
        assert file_read_bytes(env.PROJECT_ROOT / 'keep/keep.txt') == b'keep\n'
