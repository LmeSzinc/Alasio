"""
Tests for UnpackJob: interruptible and resumable full pack unpack.

Uses conftest.WEBSITE_FULL_PACK (mock modern full-stack website).
Every test runs in the in-memory fake filesystem, no real files are
written: the app_folder fixture points env.PROJECT_ROOT at the fake
filesystem. Tests running the job are async (pytest-trio); the local
phase tests (write, unpack, replace, matching) are async too, they await
the tmp manager init of the caller before the phases (see
JobBase.tmp_manager_init, the phases themselves stay sync).
"""
import os
import threading
import time
from hashlib import sha1

import pytest

from alasio.deploy.pack.decode_base import PackDecodeBase, PackDecodeError
from alasio.deploy.pack.job_base import CurrentFile, JobBase, MatchResult
from alasio.deploy.pack.job_unpack import PendingFile, UnpackJob
from alasio.deploy.pack.pack_model import IdxInfo
from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import (
    COMMIT, FULL_SCENARIO_NEW, FULL_SCENARIO_OLD, WEBSITE_FILES, WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK
)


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


# full upgrade scenario packs, module level singletons built before
# the fake filesystem is active (MockGitRepo reads the real
# .gitattributes file)
OLD_PACK = make_pack(FULL_SCENARIO_OLD, commit='old')
NEW_PACK = make_pack(FULL_SCENARIO_NEW, commit='new')
OLD_DECODER = PackDecodeBase(OLD_PACK)
NEW_DECODER = PackDecodeBase(NEW_PACK)
OLD_INDEX = bytes(OLD_DECODER.extract_index_pack())
NEW_INDEX = bytes(NEW_DECODER.extract_index_pack())
NEW_TREE = {
    path: bytes(NEW_DECODER.catfile(info))
    for path, info in NEW_DECODER.fileinfo.items()
    if info.edit != 2 and not path.startswith('.pack/')
}
# files of the old version that do not exist in the new one, the
# leftover files deleted by an unpack over an old version
OLD_ONLY = ['backend/legacy.py', 'scripts/old_tool.py', 'scripts/run.sh', 'data/cache.pkl']
# packs of the leftover combination matrix: pkg/__init__.py exists
# (present), is an auto deleted marker (no __init__.py under pkg/),
# or is not recorded at all
PKG_NO_INIT = make_pack({'pkg/tool.py': b'x\n'}, commit='no-init')
PKG_WITH_INIT = make_pack({'pkg/__init__.py': b'', 'pkg/tool.py': b'x\n'}, commit='with-init')
PKG_NO_PKG = make_pack({'app.py': b'y\n'}, commit='no-pkg')
# pkg/__init__.py only, no .py file under pkg/ so no deleted marker
PKG_INIT = make_pack({'pkg/__init__.py': b''}, commit='init')
# pkg/sub/tool.py only: pkg/__init__.py and pkg/sub/__init__.py are
# auto deleted markers, pkg/ holds no file of its own
PKG_SUB = make_pack({'pkg/sub/tool.py': b'x\n'}, commit='sub')
# a deep folder chain, the parent folders are auto deleted markers
PKG_DEEP = make_pack({'a/b/c/tool.py': b'x\n'}, commit='deep')


async def unpack(pack, *, old_index_missing=True):
    """Run an unpack job and assert the complete log of the run."""
    with logger.mock_capture_writer() as capture:
        await UnpackJob(pack).run()
    if old_index_missing:
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""
    else:
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""


def unpack_phase(job):
    """Run the unpack phase of a job and assert the complete log."""
    with logger.mock_capture_writer() as capture:
        job.unpack()
    assert capture.concat() == f"""\
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
"""


async def run_job(data=WEBSITE_FULL_PACK, *, old_index_missing=True):
    """The caller flow: run() does write, unpack and replace."""
    await unpack(data, old_index_missing=old_index_missing)


class TestJobFile:
    """write()."""

    def test_write_creates_job_file(self, app_folder):
        """write() stores the data to the job file for crash recovery."""
        UnpackJob(WEBSITE_FULL_PACK).write()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == \
            WEBSITE_FULL_PACK


class TestUnpack:
    """unpack() phase: write tmp files, real files untouched."""

    @pytest.mark.trio
    async def test_unpack_writes_tmp_only(self, app_folder):
        """unpack() writes tmp files, real files stay untouched."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        # real files are not applied yet
        assert not os.path.exists(env.PROJECT_ROOT / 'backend/main.py')
        # the index pack is prepared to the workspace, not applied yet
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/index.pack')
        assert os.path.exists(env.PROJECT_ROOT / f'.pack/workspace/{JobBase.NEW_INDEX}')
        # the workspace has the job file and tmp files
        assert os.listdir(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_unpack_does_not_write_job_file(self, app_folder):
        """unpack() does not write the job file, the caller does."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        unpack_phase(job)
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace/job.pack')

    @pytest.mark.trio
    async def test_index_pack_written(self, app_folder):
        """The front part of the full pack is prepared to the workspace
        and applied to .pack/index.pack in replace()."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{JobBase.NEW_INDEX}'
        data = file_read_bytes(tmp)
        assert data == WEBSITE_INDEX_PACK
        # it must be a valid index pack
        decoder = PackDecodeBase(data)
        decoder.validate_index()
        assert decoder.current_version == COMMIT
        # the real index pack is not touched until replace()
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/index.pack')
        job.replace()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == WEBSITE_INDEX_PACK

    @pytest.mark.trio
    async def test_pending_records(self, app_folder):
        """unpack() fills self.pending with the data records and
        pending_index with the index record."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        assert isinstance(job.pending, list)
        assert job.pending
        assert all(isinstance(item, PendingFile) for item in job.pending)
        # every fileinfo record is in pending, refinfo is not unpacked
        # + 2 for the D marker and the packed commit history
        assert len(job.pending) == len(WEBSITE_FILES) + 2
        # the index pack is the commit record, not a pending data file:
        # it is prepared to the workspace, replace_index() commits it
        assert all(
            item.info.path != '.pack/index.pack' for item in job.pending)
        index = job.pending_index
        assert index is not None
        assert index.info.path == '.pack/index.pack'
        assert index.info.edit == 0
        assert index.tmp
        # deleted marker record, its target is removed in replace()
        deleted = [
            item for item in job.pending
            if item.info.path == 'backend/tools/__init__.py'
        ]
        assert len(deleted) == 1
        assert deleted[0].info.edit == 2
        assert deleted[0].tmp == ''
        # a normal record carries the file info, the tmp file and the
        # mode after replace(), python writes 666 by default
        normal = [
            item for item in job.pending
            if item.info.path == 'backend/main.py'
        ]
        assert len(normal) == 1
        assert normal[0].info.edit == 0
        assert isinstance(normal[0].info, IdxInfo)
        assert normal[0].tmp
        # backend/main.py is a 644 record, python writes 666 which is
        # accepted as-is
        assert normal[0].mode is None
        # tmp file name is built from the record and the index
        info = normal[0].info
        assert os.path.exists(normal[0].tmp)


class TestUnpackIndex:
    """unpack(): reuse of a leftover workspace index pack."""

    @pytest.mark.trio
    async def test_reuse_valid_new_index(self, app_folder, monkeypatch):
        """A valid leftover new_index.tmp is reused without a rewrite."""
        # the workspace tmp left by an interrupted run, already the
        # index pack of this version
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{JobBase.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(WEBSITE_INDEX_PACK)
        import alasio.deploy.pack.job_unpack as module
        writes = []
        original = module.file_write

        def _counting(file, data):
            writes.append(file)
            return original(file, data)
        monkeypatch.setattr(module, 'file_write', _counting)
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        # the valid leftover tmp is reused: the index pack is not
        # written again (job.pack and the other tmp files still are)
        assert tmp not in writes
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK

    @pytest.mark.trio
    async def test_broken_new_index_rewritten(self, app_folder):
        """A broken leftover new_index.tmp is rewritten."""
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{JobBase.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(b'garbage')
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        # the broken tmp fails the content check and is overwritten
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK


class TestUnpackReplace:
    """Full flow: unpack() then replace()."""

    @pytest.mark.trio
    async def test_unpack_replace_all_files(self, app_folder):
        """Every file in the pack exists with the exact content."""
        await run_job()
        for path, (content, _) in WEBSITE_FILES.items():
            assert file_read_bytes(env.PROJECT_ROOT / path) == content, path

    @pytest.mark.trio
    async def test_empty_file(self, app_folder):
        """Empty files are created as empty files."""
        await run_job()
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/__init__.py') == b''

    @pytest.mark.trio
    async def test_deleted_marker_removes_file(self, app_folder):
        """D (deleted) marker files must not exist after replace()."""
        # simulate a stale file left by a previous version
        stale = env.PROJECT_ROOT / 'backend/tools/__init__.py'
        os.makedirs(stale.uppath(), exist_ok=True)
        with open(stale, 'wb') as f:
            f.write(b'old')
        await run_job()
        assert not os.path.exists(stale)

    @pytest.mark.trio
    async def test_workspace_cleaned(self, app_folder):
        """job.pack and tmp files are removed after a successful run."""
        await run_job()
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_unpack_replace_twice_is_idempotent(self, app_folder):
        """Running into a folder with valid files succeeds and skips."""
        await run_job()
        await run_job(old_index_missing=False)
        for path, (content, _) in WEBSITE_FILES.items():
            assert file_read_bytes(env.PROJECT_ROOT / path) == content, path
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')


class TestCurrentRead:
    """_read_current() and _matches() with CurrentFile."""

    def test_read_current(self, app_folder):
        """_read_current() reads data and st_mode in one file open."""
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        content = WEBSITE_FILES['backend/config.py'][0]
        with open(target, 'wb') as f:
            f.write(content)
        current = UnpackJob(WEBSITE_FULL_PACK)._read_current(target)
        assert isinstance(current, CurrentFile)
        assert current.exist
        assert current.data == content
        # st_mode is stored as-is, type bits included
        assert current.mode == 0o100666

    def test_read_current_missing(self, app_folder):
        """_read_current() returns exist=False for a missing file."""
        current = UnpackJob(WEBSITE_FULL_PACK)._read_current(
            env.PROJECT_ROOT / 'not/exist.py')
        assert isinstance(current, CurrentFile)
        assert not current.exist
        assert current.data == b''
        assert current.mode == 0

    def test_matches_with_current(self, app_folder):
        """_matches() takes a CurrentFile, a missing file never matches."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        info = decoder.fileinfo['backend/config.py']
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0])
        assert job._matches(info, job._read_current(target))
        assert not job._matches(info, job._read_current(env.PROJECT_ROOT / 'not/exist.py'))

    def test_matches_wrong_content(self, app_folder):
        """A CurrentFile with wrong content does not match."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        info = decoder.fileinfo['backend/config.py']
        current = CurrentFile(exist=True, data=b'wrong content', mode=0o100644)
        assert not job._matches(info, current)


class TestMatchResult:
    """_matches() returns MatchResult: match and fixable match_data."""

    @staticmethod
    def _match(path, content):
        """_matches() of a record against an existing file content."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        info = PackDecodeBase(WEBSITE_FULL_PACK).fileinfo[path]
        current = CurrentFile(exist=True, data=content, mode=0o100644)
        return job._matches(info, current)

    def test_exact_match(self, app_folder):
        """A file with the record EOL matches, match_data is empty."""
        # backend/config.py is eol=0 (LF)
        result = self._match('backend/config.py', WEBSITE_FILES['backend/config.py'][0])
        assert isinstance(result, MatchResult)
        assert result.match
        assert result.match_data == b''

    def test_crlf_record_crlf_file(self, app_folder):
        """A clean CRLF file of a CRLF record matches as-is."""
        result = self._match(
            'backend/requirements.txt', WEBSITE_FILES['backend/requirements.txt'][0])
        assert result.match
        assert result.match_data == b''

    def test_eol_mismatch_lf_vs_crlf(self, app_folder):
        """A LF file of a CRLF record matches after converting to CRLF."""
        content = WEBSITE_FILES['backend/requirements.txt'][0].replace(b'\r\n', b'\n')
        result = self._match('backend/requirements.txt', content)
        assert not result.match
        assert result.match_data == WEBSITE_FILES['backend/requirements.txt'][0]

    def test_eol_mismatch_crlf_vs_lf(self, app_folder):
        """A CRLF file of a LF record matches after converting to LF."""
        content = WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n')
        result = self._match('backend/config.py', content)
        assert not result.match
        assert result.match_data == WEBSITE_FILES['backend/config.py'][0]

    def test_eol_mismatch_mixed_vs_crlf(self, app_folder):
        """A mixed LF/CRLF file of a CRLF record matches after converting."""
        content = WEBSITE_FILES['backend/requirements.txt'][0].replace(b'\r\n', b'\n', 1)
        result = self._match('backend/requirements.txt', content)
        assert not result.match
        assert result.match_data == WEBSITE_FILES['backend/requirements.txt'][0]

    def test_eol_mismatch_mixed_vs_lf(self, app_folder):
        """A mixed LF/CRLF file of a LF record matches after converting."""
        content = WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n', 1)
        result = self._match('backend/config.py', content)
        assert not result.match
        assert result.match_data == WEBSITE_FILES['backend/config.py'][0]

    def test_lone_cr_not_fixable(self, app_folder):
        """A lone CR cannot be converted cleanly, no match_data."""
        content = b'HOST = "0.0.0.0"\rPORT = 8000\nDEBUG = False\n'
        result = self._match('backend/config.py', content)
        assert not result.match
        assert result.match_data == b''

    def test_wrong_content_not_fixable(self, app_folder):
        """Wrong content with an EOL mismatch is not fixable."""
        result = self._match('backend/config.py', b'wrong\r\ncontent\r\n')
        assert not result.match
        assert result.match_data == b''

    def test_binary_compared_as_is(self, app_folder):
        """Binary (eol=2) is compared as-is, never converted."""
        content = WEBSITE_FILES['backend/static/logo.png'][0]
        result = self._match('backend/static/logo.png', content)
        assert result.match
        assert result.match_data == b''

    def test_eol0_file_equals_blob_with_cr(self, app_folder):
        """A file that is exactly the record blob matches, even with CR."""
        # a pathological LF record whose blob contains a lone CR
        content = b'HOST = "0.0.0.0"\rPORT = 8000\n'
        info = IdxInfo(path='x', size=len(content), sha1=sha1(content).digest(), eol=0)
        job = UnpackJob(WEBSITE_FULL_PACK)
        current = CurrentFile(exist=True, data=content, mode=0o100644)
        result = job._matches(info, current)
        assert result.match
        assert result.match_data == b''

    def test_missing_file(self, app_folder):
        """A missing file never matches and has no match_data."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        info = PackDecodeBase(WEBSITE_FULL_PACK).fileinfo['backend/config.py']
        result = job._matches(info, CurrentFile(exist=False, data=b'', mode=0))
        assert not result.match
        assert result.match_data == b''

    def test_truthy_is_match_flag(self, app_folder):
        """A result can be used as the old boolean return of _matches()."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        info = PackDecodeBase(WEBSITE_FULL_PACK).fileinfo['backend/config.py']
        match = CurrentFile(exist=True, data=WEBSITE_FILES['backend/config.py'][0],
                            mode=0o100644)
        mismatch = CurrentFile(exist=True, data=b'wrong', mode=0o100644)
        assert bool(job._matches(info, match))
        assert not bool(job._matches(info, mismatch))


class TestCallerFlow:
    """The exact caller usage of UnpackJob."""

    @pytest.mark.trio
    async def test_skip_existing_valid_file(self, app_folder):
        """A valid existing file is kept as-is."""
        content = WEBSITE_FILES['backend/config.py'][0]
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(content)
        await run_job()
        assert file_read_bytes(target) == content

    @pytest.mark.trio
    async def test_skip_existing_crlf_file(self, app_folder):
        """A valid CRLF file (eol=1) is recognized and skipped."""
        content = WEBSITE_FILES['backend/requirements.txt'][0]
        target = env.PROJECT_ROOT / 'backend/requirements.txt'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(content)
        await run_job()
        assert file_read_bytes(target) == content

    @pytest.mark.trio
    async def test_eol_mismatch_lf_vs_crlf(self, app_folder):
        """A LF file is replaced when the record expects CRLF (eol=1)."""
        # backend/requirements.txt is eol=1 (CRLF), the local file is LF
        lf_content = WEBSITE_FILES['backend/requirements.txt'][0].replace(b'\r\n', b'\n')
        target = env.PROJECT_ROOT / 'backend/requirements.txt'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(lf_content)
        await run_job()
        # replaced with the CRLF content of the record
        assert file_read_bytes(target) == WEBSITE_FILES['backend/requirements.txt'][0]

    @pytest.mark.trio
    async def test_eol_mismatch_crlf_vs_lf(self, app_folder):
        """A CRLF file is replaced when the record expects LF (eol=0)."""
        # backend/config.py is eol=0 (LF), the local file is CRLF
        crlf_content = WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n')
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(crlf_content)
        await run_job()
        # replaced with the LF content of the record
        assert file_read_bytes(target) == WEBSITE_FILES['backend/config.py'][0]

    @pytest.mark.trio
    async def test_eol_mismatch_mixed_vs_crlf(self, app_folder):
        """A mixed LF/CRLF file is replaced when the record expects CRLF."""
        # backend/requirements.txt is eol=1 (CRLF), the local file is mixed
        content = WEBSITE_FILES['backend/requirements.txt'][0]
        mixed = content.replace(b'\r\n', b'\n', 1)
        target = env.PROJECT_ROOT / 'backend/requirements.txt'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(mixed)
        await run_job()
        # replaced with the pure CRLF content of the record
        assert file_read_bytes(target) == content

    @pytest.mark.trio
    async def test_eol_mismatch_mixed_vs_lf(self, app_folder):
        """A mixed LF/CRLF file is replaced when the record expects LF."""
        # backend/config.py is eol=0 (LF), the local file is mixed
        content = WEBSITE_FILES['backend/config.py'][0]
        mixed = content.replace(b'\n', b'\r\n', 1)
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(mixed)
        await run_job()
        # replaced with the pure LF content of the record
        assert file_read_bytes(target) == content

    @pytest.mark.trio
    async def test_eol_mismatch_fixed_without_decompress(self, app_folder, monkeypatch):
        """A fixable EOL mismatch is converted, catfile is not called."""
        # backend/config.py is eol=0 (LF), the local file is CRLF
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n'))
        calls = []
        original = PackDecodeBase.catfile

        def _counting(self, info):
            calls.append(info.path)
            return original(self, info)
        monkeypatch.setattr(PackDecodeBase, 'catfile', _counting)
        await run_job()
        # the EOL conversion must not decompress the record
        assert 'backend/config.py' not in calls
        assert file_read_bytes(target) == WEBSITE_FILES['backend/config.py'][0]

    @pytest.mark.trio
    async def test_overwrite_invalid_file(self, app_folder):
        """A file with wrong content is overwritten by the pack data."""
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(b'stale content, should be replaced')
        await run_job()
        assert file_read_bytes(target) == WEBSITE_FILES['backend/config.py'][0]

    @pytest.mark.trio
    async def test_reuse_tmp_file(self, app_folder):
        """A valid leftover tmp file is moved without decompressing again."""
        # the record of backend/main.py in the pack: its content is the
        # only one of its kind, so its tmp rank is 0
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        info = decoder.fileinfo['backend/main.py']
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{info.size}_{info.sha1.hex()}_0.tmp'
        # the name is the one unpack() applies for on the record
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        assert job.tmp_file('backend/main.py', info) == tmp
        # write a valid tmp file, unpack() should reuse it
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(WEBSITE_FILES['backend/main.py'][0])
        await run_job()
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/main.py') == \
            WEBSITE_FILES['backend/main.py'][0]
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')


class TestTmpNames:
    """The tmp file names of the run: {size}_{sha1hex}_{rank}, the rank
    being the occurrence index of the content, see TmpManager."""

    @pytest.mark.trio
    async def test_duplicate_content_records_do_not_share_a_tmp(self, app_folder):
        """Three records of the same content get three tmp files: every
        tmp file is moved to its own target by replace_data()."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        unpack_phase(job)
        pending = {item.info.path: item for item in job.pending}
        same = ['backend/config.py', 'backend/settings.py', 'backend/utils.py']
        tmps = [pending[path].tmp for path in same]
        assert len(set(tmps)) == 3
        # the workers apply for the names concurrently, the records take
        # the three ranks of the content in any order
        assert sorted(tmp.rpartition('_')[2] for tmp in tmps) == [
            '0.tmp', '1.tmp', '2.tmp']
        assert all(os.path.exists(tmp) for tmp in tmps)

    @pytest.mark.trio
    async def test_rerun_reuses_all_tmps(self, app_folder, monkeypatch):
        """A rerun of the same pack reuses every tmp file of the
        interrupted run: the names are the occurrence indices of the
        contents, so the second run computes the ones of the first."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        job.write()
        unpack_phase(job)
        tmps = [item.tmp for item in job.pending if item.tmp]
        assert tmps
        # the workspace is kept (as an interrupted run leaves it), the
        # second run writes nothing again
        import alasio.deploy.pack.job_unpack as module
        writes = []
        original = module.file_write

        def _counting(file, data):
            writes.append(file)
            return original(file, data)
        monkeypatch.setattr(module, 'file_write', _counting)
        second = UnpackJob(WEBSITE_FULL_PACK)
        await second.tmp_manager_init()
        unpack_phase(second)
        assert writes == []
        assert {item.tmp for item in second.pending if item.tmp} == set(tmps)

    @pytest.mark.trio
    async def test_matched_record_applies_for_no_name(self, app_folder):
        """A record whose target already matches needs no tmp file and
        consumes no rank: the later records of the same content keep the
        low ranks and hit the leftovers of the first run."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        same = ['backend/config.py', 'backend/settings.py', 'backend/utils.py']
        assert len({decoder.fileinfo[path].sha1 for path in same}) == 1
        # the first record of the content is already applied
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0])
        job = UnpackJob(WEBSITE_FULL_PACK)
        await job.tmp_manager_init()
        unpack_phase(job)
        pending = {item.info.path: item for item in job.pending}
        # only the records that need a tmp file applied for a name
        assert 'backend/config.py' not in pending
        # the two records share the content, the workers apply for the
        # two ranks of it concurrently, in any order
        ranks = {
            pending[path].tmp.rpartition('_')[2]
            for path in ('backend/settings.py', 'backend/utils.py')
        }
        assert ranks == {'0.tmp', '1.tmp'}


class TestParallelRecords:
    """unpack() checks the records in parallel, in pack order."""

    @pytest.mark.trio
    async def test_pending_keeps_pack_order(self, app_folder):
        """The results are collected in submission order: pending keeps
        the order of the pack whatever worker finished first."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        job = UnpackJob(WEBSITE_FULL_PACK)
        # one record per batch: the order must survive the collection
        # across the batches of the loop
        job.VALIDATE_BATCH = 1
        await job.tmp_manager_init()
        unpack_phase(job)
        # an empty tree: every record needs a change, the deleted markers
        # included
        assert [item.info.path for item in job.pending] == list(decoder.fileinfo)

    @pytest.mark.trio
    async def test_records_checked_concurrently(self, app_folder, monkeypatch):
        """The records are dispatched to the workers of the pool: a
        worker runs while another one is still blocked."""
        first = threading.Event()
        second = threading.Event()
        overlapped = []
        original = UnpackJob._unpack_file

        def _unpack(self, path, info, decoder):
            if first.is_set():
                second.set()
            else:
                first.set()
                # a second worker must reach the loop while this one runs
                overlapped.append(second.wait(10))
            return original(self, path, info, decoder)
        monkeypatch.setattr(UnpackJob, '_unpack_file', _unpack)
        job = UnpackJob(WEBSITE_FULL_PACK)
        # one record per batch: every record is a worker of its own
        job.VALIDATE_BATCH = 1
        await job.tmp_manager_init()
        unpack_phase(job)
        # every worker that was the first of a round had a partner
        assert overlapped
        assert all(overlapped)

    @pytest.mark.trio
    async def test_parallel_error_waits_the_workers(self, app_folder, monkeypatch):
        """An error of one worker reaches the caller after every worker
        finished, no worker keeps writing a tmp file behind the caller."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        paths = list(decoder.fileinfo)
        # the first record fails at once, the second one is still running
        # when the failure is known
        failing, slow = paths[0], paths[1]
        original = UnpackJob._unpack_file
        done = []

        def _unpack(self, path, info, decoder):
            if path == failing:
                raise PermissionError('locked')
            if path == slow:
                time.sleep(0.2)
            done.append(path)
            return original(self, path, info, decoder)
        monkeypatch.setattr(UnpackJob, '_unpack_file', _unpack)
        job = UnpackJob(WEBSITE_FULL_PACK)
        # one record per batch: the failing record is the job of its own,
        # the slow one keeps running
        job.VALIDATE_BATCH = 1
        await job.tmp_manager_init()
        with logger.mock_capture_writer() as capture:
            with pytest.raises(PermissionError, match='locked'):
                job.unpack()
        assert capture.concat() == f"""\
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
"""
        # every other record was checked, the slow worker included, before
        # the error left unpack()
        assert sorted(done) == sorted(set(paths) - {failing})


class TestTmpManagerInit:
    """The tmp manager of the job: the caller creates it before the
    phases that use tmp files, see JobBase.tmp_manager_init()."""

    def test_tmp_files_require_the_manager(self, app_folder):
        """A job whose tmp manager was not created rejects tmp_file() and
        register_tmp(): the caller must await tmp_manager_init() first."""
        job = UnpackJob(WEBSITE_FULL_PACK)
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        info = decoder.fileinfo['backend/main.py']
        with pytest.raises(RuntimeError, match='tmp_manager_init'):
            job.tmp_file('backend/main.py', info)
        with pytest.raises(RuntimeError, match='tmp_manager_init'):
            job.register_tmp('backend/main.py', info, job.workspace.joinpath('1_00_0.tmp'))

    @pytest.mark.trio
    async def test_init_creates_and_scans(self, app_folder):
        """tmp_manager_init() creates the manager of the workspace and
        scans it: the leftovers of an interrupted run are pooled. The init
        is idempotent, the manager of the run is created once."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        info = decoder.fileinfo['backend/main.py']
        workspace = env.PROJECT_ROOT / '.pack/workspace'
        tmp = workspace.joinpath(f'{info.size}_{info.sha1.hex()}_0.tmp')
        os.makedirs(workspace, exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(WEBSITE_FILES['backend/main.py'][0])
        job = UnpackJob(WEBSITE_FULL_PACK)
        assert job.tmp_manager is None
        manager = await job.tmp_manager_init()
        assert manager is job.tmp_manager
        # the scan pooled the leftover of the interrupted run
        assert (info.size, info.sha1.hex()) in manager.leftover
        assert await job.tmp_manager_init() is manager


class TestFailure:
    """Failure keeps the workspace for the next run to resume."""

    def test_invalid_pack_raises(self, app_folder):
        """Not a pack file raises PackDecodeError."""
        with pytest.raises(PackDecodeError):
            UnpackJob(b'not a pack file').unpack()

    def test_corrupt_pack_raises(self, app_folder):
        """A pack with a corrupted data section fails validation."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        index_end = 5 + len(decoder.index_section)
        bad = bytearray(WEBSITE_FULL_PACK)
        bad[index_end + 100] ^= 0xFF
        with pytest.raises(PackDecodeError):
            UnpackJob(bytes(bad)).unpack()

    def test_failure_keeps_job_file(self, app_folder):
        """job.pack survives a failed run: the next flow takes its records
        as a deletion base and its tmp files as a cache."""
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        index_end = 5 + len(decoder.index_section)
        bad = bytearray(WEBSITE_FULL_PACK)
        bad[index_end + 100] ^= 0xFF
        job = UnpackJob(bytes(bad))
        job.write()
        with pytest.raises(PackDecodeError):
            job.unpack()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == bytes(bad)


class TestExecutableMode:
    """Executable bit handling.

    The fake filesystem simulates the POSIX file modes, so the tests
    run on every platform.
    """

    @pytest.mark.trio
    async def test_mode_755_is_executable(self, app_folder):
        """Files with mode 755 are executable after replace()."""
        await run_job()
        assert os.stat(env.PROJECT_ROOT / 'scripts/deploy.sh').st_mode & 0o111

    @pytest.mark.trio
    async def test_mode_644_is_not_executable(self, app_folder):
        """Files with mode 644 are not executable after replace()."""
        await run_job()
        assert not os.stat(env.PROJECT_ROOT / 'backend/main.py').st_mode & 0o111

    @pytest.mark.trio
    async def test_mode_only_fixed(self, app_folder):
        """A file with the right content but the wrong mode is fixed
        without rewriting the content."""
        # backend/config.py is a 644 record, the local file is 755
        content = WEBSITE_FILES['backend/config.py'][0]
        target = env.PROJECT_ROOT / 'backend/config.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(content)
        os.chmod(target, 0o755)
        await run_job()
        assert not os.stat(target).st_mode & 0o111
        assert file_read_bytes(target) == content

    @pytest.mark.trio
    async def test_mode_755_restored(self, app_folder):
        """A 755 record whose file lost the execute bit is fixed
        without rewriting the content."""
        # scripts/deploy.sh is a 755 record, the local file is 644
        content = WEBSITE_FILES['scripts/deploy.sh'][0]
        target = env.PROJECT_ROOT / 'scripts/deploy.sh'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(content)
        os.chmod(target, 0o644)
        await run_job()
        assert os.stat(target).st_mode & 0o111
        assert file_read_bytes(target) == content


class TestFileMode:
    """File mode matching rules: the execute bits must match the record.

    The mode check is embedded in MatchResult.mode_matched by
    _matches(), replace() chmod-ed the target to pending.mode when it
    is set. The decision rules are verified on every platform, the
    actual chmod effect is covered by TestExecutableMode on POSIX
    platforms.
    """

    @staticmethod
    def _current(mode):
        """CurrentFile with a given mode, the content does not matter."""
        return CurrentFile(exist=True, data=b'x', mode=mode)

    @staticmethod
    def _info(path):
        """FileInfo of a file in the pack."""
        return PackDecodeBase(WEBSITE_FULL_PACK).fileinfo[path]

    def test_match_embeds_mode(self, app_folder):
        """_matches() embeds the mode check in mode_matched."""
        info = self._info('backend/config.py')
        data = WEBSITE_FILES['backend/config.py'][0]
        result = JobBase._matches(info, CurrentFile(exist=True, data=data, mode=0o755))
        assert result.match
        assert not result.mode_matched
        result = JobBase._matches(info, CurrentFile(exist=True, data=data, mode=0o644))
        assert result.match
        assert result.mode_matched

    def test_mode_ignored_on_windows(self, app_folder, monkeypatch):
        """Windows determines executability by the file extension, the
        exec bits cannot be set, the mode always matches."""
        monkeypatch.setattr(env, 'POSIX', False)
        assert JobBase._mode_matches(self._info('backend/config.py'), self._current(0o777))
        assert JobBase._mode_matches(self._info('scripts/deploy.sh'), self._current(0o644))

    @pytest.mark.parametrize('current', [0o644, 0o666, 0o646, 0o664])
    def test_644_record_accepts_no_exec(self, app_folder, current):
        """A 644 record accepts any mode without execute bits."""
        assert JobBase._mode_matches(self._info('backend/config.py'), self._current(current))

    @pytest.mark.parametrize('current', [0o755, 0o777, 0o757, 0o775])
    def test_644_record_rejects_exec(self, app_folder, current):
        """A 644 record rejects any mode with execute bits."""
        assert not JobBase._mode_matches(self._info('backend/config.py'), self._current(current))

    @pytest.mark.parametrize('current', [0o755, 0o777, 0o757, 0o775])
    def test_755_record_accepts_exec(self, app_folder, current):
        """A 755 record accepts any mode with execute bits."""
        assert JobBase._mode_matches(self._info('scripts/deploy.sh'), self._current(current))

    @pytest.mark.parametrize('current', [0o644, 0o666, 0o646, 0o664])
    def test_755_record_rejects_no_exec(self, app_folder, current):
        """A 755 record rejects any mode without execute bits."""
        assert not JobBase._mode_matches(self._info('scripts/deploy.sh'), self._current(current))


class TestUnpackRebuild:
    """Unpacking over an old version is a local rebuild: the leftover
    files of the old version are removed, the new index pack replaces
    .pack/index.pack last."""

    @pytest.mark.trio
    async def test_leftover_files_deleted(self, app_folder):
        """Unpacking the new pack over the old one deletes the old-only
        files and converges the tree."""
        await unpack(OLD_PACK)
        await unpack(NEW_PACK, old_index_missing=False)
        assert read_tree() == NEW_TREE
        for path in OLD_ONLY:
            assert not os.path.exists(env.PROJECT_ROOT / path), path
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == NEW_INDEX
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_leftover_and_deleted_marker(self, app_folder):
        """The leftover deletion and the deleted marker of the new
        pack work together."""
        await unpack(OLD_PACK)
        # a file the new pack marks as deleted
        target = env.PROJECT_ROOT / 'scripts/__init__.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(b'stale')
        await unpack(NEW_PACK, old_index_missing=False)
        assert read_tree() == NEW_TREE
        for path in OLD_ONLY:
            assert not os.path.exists(env.PROJECT_ROOT / path), path
        assert not os.path.exists(target)
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_user_file_kept(self, app_folder):
        """A file outside every index is not a managed file and is
        kept."""
        await unpack(OLD_PACK)
        target = env.PROJECT_ROOT / 'user/notes.txt'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(b'my notes')
        await unpack(NEW_PACK, old_index_missing=False)
        # the user file is not a managed file: the tree is the new
        # tree plus the user file
        tree = read_tree()
        assert all(tree[path] == content for path, content in NEW_TREE.items())
        assert tree['user/notes.txt'] == b'my notes'
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_old_index_missing_ignored(self, app_folder):
        """A missing old index is ignored: the unpack proceeds, the
        leftovers are kept, a warning is logged."""
        await unpack(OLD_PACK)
        os.remove(env.PROJECT_ROOT / '.pack/index.pack')
        with logger.mock_capture_writer() as capture:
            await UnpackJob(NEW_PACK).run()
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == NEW_INDEX
        tree = read_tree()
        assert all(tree[path] == content for path, content in NEW_TREE.items())
        # without the old index the leftovers cannot be computed and
        # are kept
        for path in OLD_ONLY:
            assert os.path.exists(env.PROJECT_ROOT / path), path
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_old_index_corrupted_ignored(self, app_folder):
        """A corrupted old index is ignored: the unpack proceeds, the
        leftovers are kept, a warning is logged."""
        await unpack(OLD_PACK)
        bad = bytearray(OLD_INDEX)
        # flip a byte inside the checksum digest (the last 20 bytes)
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        with logger.mock_capture_writer() as capture:
            await UnpackJob(NEW_PACK).run()
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: Failed to validate index checksum: checksum mismatch
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == NEW_INDEX
        tree = read_tree()
        assert all(tree[path] == content for path, content in NEW_TREE.items())
        for path in OLD_ONLY:
            assert os.path.exists(env.PROJECT_ROOT / path), path
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_index_replaced_last(self, app_folder):
        """The new index pack is the commit record, not a pending data
        file: replace_index() commits it after the data files, the
        leftover deletions are pending data records."""
        await unpack(OLD_PACK)
        job = UnpackJob(NEW_PACK)
        await job.tmp_manager_init()
        job.write()
        job.unpack()
        assert job.pending_index is not None
        assert job.pending_index.info.path == '.pack/index.pack'
        assert all(
            item.info.path != '.pack/index.pack' for item in job.pending)
        # the leftover deletions are pending data records
        leftover = [item for item in job.pending
                    if item.info.path in OLD_ONLY]
        assert len(leftover) == len(OLD_ONLY)
        for item in leftover:
            assert item.info.edit == 2
            assert item.tmp == ''

    @pytest.mark.trio
    async def test_interrupted_replace_keeps_old_index(self, app_folder, monkeypatch):
        """An interruption during the data pass keeps the old index: the
        new index pack is committed by replace_index() only after every
        data file landed."""
        await unpack(OLD_PACK)
        import alasio.deploy.pack.job_base as job_base
        original = job_base.atomic_replace
        calls = []

        def _fail(tmp, target):
            if calls:
                raise PermissionError('interrupted')
            calls.append(target)
            return original(tmp, target)
        monkeypatch.setattr(job_base, 'atomic_replace', _fail)
        with logger.mock_capture_writer() as capture:
            assert not await UnpackJob(NEW_PACK).run()
        # the replace failure is an error: real files may be partially
        # replaced (see the run() docstring)
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
INFO | Replacing files to "{env.PROJECT_ROOT}"
ERROR | Failed to replace file: interrupted, keeping the workspace for the next run
"""
        # the interrupted pass replaced a data file, never the index pack
        assert len(calls) == 1
        assert not str(calls[0]).endswith('index.pack')
        # the commit never ran: the old index pack is still in place
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == OLD_INDEX

    @pytest.mark.trio
    async def test_old_deleted_new_added_downloaded(self, app_folder):
        """Old D marker + new added record counts as added: the file
        is unpacked, never treated as a leftover."""
        await unpack(PKG_NO_INIT)
        await unpack(PKG_WITH_INIT, old_index_missing=False)
        # pkg/__init__.py is a record of the new pack, unpacked
        assert file_read_bytes(env.PROJECT_ROOT / 'pkg/__init__.py') == b''
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_old_deleted_new_missing_local_kept(self, app_folder):
        """Old D marker + new pack without the path: the old D marker
        is ignored by the leftover check, a local file is kept."""
        await unpack(PKG_NO_INIT)
        target = env.PROJECT_ROOT / 'pkg/__init__.py'
        os.makedirs(target.uppath(), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(b'stale')
        await unpack(PKG_NO_PKG, old_index_missing=False)
        # not a managed file of the new pack, kept
        assert file_read_bytes(target) == b'stale'
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_old_added_new_deleted_local_good_deleted(self, app_folder):
        """Old record + new D marker: the file is removed by the
        deleted marker of the new pack."""
        await unpack(PKG_WITH_INIT)
        await unpack(PKG_NO_INIT, old_index_missing=False)
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/__init__.py')
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')


class TestEmptyFolderCleanup:
    """The folders left empty by the deleted files are removed."""

    @pytest.mark.trio
    async def test_leftover_removes_empty_folder(self, app_folder):
        """The folder of the last leftover file is removed."""
        await unpack(PKG_WITH_INIT)
        assert os.path.isdir(env.PROJECT_ROOT / 'pkg')
        await unpack(PKG_NO_PKG, old_index_missing=False)
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg')
        assert file_read_bytes(env.PROJECT_ROOT / 'app.py') == b'y\n'
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_empty_folder_chain_removed(self, app_folder):
        """A parent folder that becomes empty because its child folder
        was removed is removed too."""
        await unpack(PKG_DEEP)
        assert os.path.isdir(env.PROJECT_ROOT / 'a/b/c')
        await unpack(PKG_NO_PKG, old_index_missing=False)
        assert not os.path.exists(env.PROJECT_ROOT / 'a')

    @pytest.mark.trio
    async def test_user_file_keeps_folder(self, app_folder):
        """A folder that still holds a file the pack does not manage is
        kept."""
        await unpack(PKG_WITH_INIT)
        user = env.PROJECT_ROOT / 'pkg/notes.txt'
        with open(user, 'wb') as f:
            f.write(b'my notes')
        await unpack(PKG_NO_PKG, old_index_missing=False)
        # the managed files are gone, the folder is kept by the user file
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/__init__.py')
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/tool.py')
        assert file_read_bytes(user) == b'my notes'

    @pytest.mark.trio
    async def test_recorded_file_keeps_folder(self, app_folder):
        """A folder that still holds a file of the new version, at any
        depth, is kept."""
        await unpack(PKG_WITH_INIT)
        # the new pack records pkg/tool.py and marks pkg/__init__.py as
        # deleted: the folder is not empty
        await unpack(PKG_NO_INIT, old_index_missing=False)
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/__init__.py')
        assert os.path.isdir(env.PROJECT_ROOT / 'pkg')
        assert file_read_bytes(env.PROJECT_ROOT / 'pkg/tool.py') == b'x\n'

    @pytest.mark.trio
    async def test_nested_record_keeps_folder(self, app_folder):
        """A folder that holds no file of its own but a subfolder with a
        file of the new version is kept."""
        # pkg/ holds pkg/__init__.py only
        await unpack(PKG_INIT)
        # the new pack records pkg/sub/tool.py and marks pkg/__init__.py
        # and pkg/sub/__init__.py as deleted
        await unpack(PKG_SUB, old_index_missing=False)
        assert not os.path.exists(env.PROJECT_ROOT / 'pkg/__init__.py')
        assert os.path.isdir(env.PROJECT_ROOT / 'pkg')
        assert file_read_bytes(env.PROJECT_ROOT / 'pkg/sub/tool.py') == b'x\n'
