"""
Tests for ResetJob: validate local files against the local index pack,
download the failed files from the server and replace them.

Uses conftest.WEBSITE_FULL_PACK (mock modern full-stack website) and
WEBSITE_SERVER (in-memory MockServerFile).
Every test runs in the in-memory fake filesystem, no real files are
written: the app_folder fixture points env.PROJECT_ROOT at the fake
filesystem. Tests performing requests are async (pytest-trio); the
server stubs they monkeypatch are async functions too (the client
awaits them).
"""
import os
import time

import pytest

from alasio.deploy.pack.decode_base import PackDecodeBase, PackDecodeError
from alasio.deploy.pack.job_base import PendingFile
from alasio.deploy.pack.job_reset import ResetJob
from alasio.deploy.pack.job_unpack import UnpackJob
from alasio.deploy.pack.pack_model import IdxInfo
from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import WEBSITE_FILES, WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK, WEBSITE_SERVER


def make_pack(files, commit='c1'):
    """
    Build a full pack of a version.

    Args:
        files (dict[str, bytes]): {path: content}
        commit (str): Version of the pack. Defaults to 'c1'.

    Returns:
        bytes: Full pack data
    """
    repo = MockGitRepo()
    for path, content in files.items():
        repo.register_file(commit, path, content)
    repo.register_commit(commit, author_name='Author', message='')
    return b''.join(PackFull(repo, commit=commit).iter_pack_data())


async def setup_app(fs):
    """
    Unpack the website, so .pack/index.pack and all files exist.

    The 755 records are recreated with the execute bits on every
    platform: pyfakefs does not apply os.chmod on Windows, so the
    unpacked 755 files would have no execute bits there.
    """
    with logger.mock_capture_writer() as capture:
        await UnpackJob(WEBSITE_FULL_PACK).run()
    assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""
    for path in ('scripts/deploy.sh', 'scripts/run.sh'):
        target = env.PROJECT_ROOT / path
        fs.remove(target)
        fs.create_file(target, st_mode=0o100755, contents=WEBSITE_FILES[path][0])


async def run_reset(job):
    """Run a reset job and assert the complete log of the run."""
    with logger.mock_capture_writer() as capture:
        result = await job.run()
    assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
INFO | Reset done
"""
    return result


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


# a valid index pack of another version, its own checksum passes but
# the latest checksum differs, built before the fake filesystem is
# active (MockGitRepo reads the real .gitattributes file)
OTHER_INDEX = bytes(PackDecodeBase(
    make_pack({'x.txt': b'x'}, commit='other')).extract_index_pack())


class TestJobFile:
    """write() and the DeployJob dispatch."""

    def test_write_creates_job_file(self, app_folder):
        """write() stores the REST marker to the job file."""
        ResetJob(WEBSITE_SERVER).write()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == b'REST\x00'

    @pytest.mark.trio
    async def test_valid(self, app_folder, fs):
        """A valid index pack passes."""
        await setup_app(fs)
        assert ResetJob(WEBSITE_SERVER).validate_index()

    def test_missing(self, app_folder):
        """A missing index pack fails with a warning."""
        with logger.mock_capture_writer() as capture:
            assert not ResetJob(WEBSITE_SERVER).validate_index()
        assert capture.concat() == f"""\
WARNING | Failed to validate the index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
"""

    def test_corrupted(self, app_folder):
        """An index pack with a bad checksum fails."""
        bad = bytearray(WEBSITE_INDEX_PACK)
        # flip a byte inside the checksum digest (the last 20 bytes)
        bad[-5] ^= 0xFF
        os.makedirs(env.PROJECT_ROOT / '.pack', exist_ok=True)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        with logger.mock_capture_writer() as capture:
            assert not ResetJob(WEBSITE_SERVER).validate_index()
        assert capture.concat() == """\
WARNING | Failed to validate the index pack: Failed to validate index checksum: checksum mismatch
"""

    def test_broken_structure(self, app_folder):
        """A file that is not a pack fails."""
        os.makedirs(env.PROJECT_ROOT / '.pack', exist_ok=True)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(b'garbage')
        with logger.mock_capture_writer() as capture:
            assert not ResetJob(WEBSITE_SERVER).validate_index()
        assert capture.concat() == """\
WARNING | Failed to validate the index pack: Failed to decode header: not a pack file: b'garb'
"""

    @pytest.mark.trio
    async def test_index_pack_read_once(self, app_folder, fs, monkeypatch):
        """validate_index() and validate_files() share one index read."""
        await setup_app(fs)
        import alasio.deploy.pack.job_reset as module
        reads = []

        def _counting(file):
            reads.append(file)
            return file_read_bytes(file)
        monkeypatch.setattr(module, 'atomic_read_bytes', _counting)
        job = ResetJob(WEBSITE_SERVER)
        assert job.validate_index()
        assert job.validate_files()
        assert len(reads) == 1


class TestValidateLatest:
    """validate_latest(): compare the local index pack with the latest one."""

    @pytest.mark.trio
    async def test_latest_matches(self, app_folder, fs):
        """A fresh index pack matches the server checksum."""
        await setup_app(fs)
        assert await ResetJob(WEBSITE_SERVER).validate_latest()

    @pytest.mark.trio
    async def test_latest_outdated(self, app_folder, fs):
        """A self-consistent but outdated index pack fails the check."""
        await setup_app(fs)
        # a valid index pack of another version, its own checksum
        # passes but the latest checksum differs
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(OTHER_INDEX)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.validate_latest()
        assert capture.concat() == """\
WARNING | Failed to validate the latest index: local checksum d7431ce092c43d751ef433cabd431ee3b003cad6 != 887e26978116304ea3a5b23c8b41f88a838d0e61
"""

    @pytest.mark.trio
    async def test_no_server(self, app_folder):
        """A missing server raises PackDecodeError."""
        with pytest.raises(PackDecodeError, match='no server provided'):
            await ResetJob(None).validate_latest()


class TestValidateFiles:
    """validate_files()."""

    @pytest.mark.trio
    async def test_all_valid(self, app_folder, fs):
        """Every recorded file matches after a fresh unpack."""
        await setup_app(fs)
        job = ResetJob(WEBSITE_SERVER)
        assert job.validate_files()
        assert job.error == []

    @pytest.mark.trio
    async def test_missing_file(self, app_folder, fs):
        """A missing file is recorded in error."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        job = ResetJob(WEBSITE_SERVER)
        assert not job.validate_files()
        assert [item.info.path for item in job.error] == ['backend/__init__.py']

    @pytest.mark.trio
    @pytest.mark.parametrize('content', [
        b'wrong content',
        b'',
        b'A' * len(WEBSITE_FILES['backend/config.py'][0]),
    ])
    async def test_wrong_content(self, app_folder, fs, content):
        """A file with wrong size or sha1 is recorded in error."""
        await setup_app(fs)
        with open(env.PROJECT_ROOT / 'backend/config.py', 'wb') as f:
            f.write(content)
        job = ResetJob(WEBSITE_SERVER)
        assert not job.validate_files()
        assert [item.info.path for item in job.error] == ['backend/config.py']

    @pytest.mark.trio
    async def test_mode_mismatch(self, app_folder, fs):
        """A file with the wrong execute bits is recorded in error."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/main.py'
        # pyfakefs does not apply os.chmod on Windows, recreate the file
        fs.remove(target)
        fs.create_file(target, st_mode=0o100755, contents=WEBSITE_FILES['backend/main.py'][0])
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        assert not job.validate_files()
        error = job.error[0]
        assert error.info.path == 'backend/main.py'
        # the current content is written to a tmp file, replace()
        # chmod-ed the target to the record mode, no download is needed
        assert error.tmp
        assert error.mode == 0o644
        assert file_read_bytes(error.tmp) == WEBSITE_FILES['backend/main.py'][0]
        assert job._matches(error.info, job._read_current(error.tmp)).match

    @pytest.mark.trio
    async def test_mode_755_matches(self, app_folder, fs):
        """A 755 record with execute bits passes."""
        await setup_app(fs)
        # after unpack, 755 records are chmod-ed in replace()
        target = env.PROJECT_ROOT / 'scripts/deploy.sh'
        assert os.stat(target).st_mode & 0o111 == 0o111
        job = ResetJob(WEBSITE_SERVER)
        assert job.validate_files()
        assert job.error == []

    @pytest.mark.trio
    async def test_deleted_marker_file_exists(self, app_folder, fs):
        """A file that should be deleted is recorded in error."""
        await setup_app(fs)
        stale = env.PROJECT_ROOT / 'backend/tools/__init__.py'
        os.makedirs(stale.uppath(), exist_ok=True)
        with open(stale, 'wb') as f:
            f.write(b'old')
        job = ResetJob(WEBSITE_SERVER)
        assert not job.validate_files()
        assert [item.info.path for item in job.error] == ['backend/tools/__init__.py']

    @pytest.mark.trio
    async def test_deleted_marker_missing(self, app_folder, fs):
        """A deleted marker file that does not exist passes."""
        await setup_app(fs)
        assert not os.path.exists(env.PROJECT_ROOT / 'backend/tools/__init__.py')
        assert ResetJob(WEBSITE_SERVER).validate_files()

    @pytest.mark.trio
    async def test_error_records(self, app_folder, fs):
        """Failed files are recorded as PendingFile with an empty tmp."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'wrong')
        job = ResetJob(WEBSITE_SERVER)
        assert not job.validate_files()
        assert len(job.error) == 2
        for item in job.error:
            assert isinstance(item, PendingFile)
            assert isinstance(item.info, IdxInfo)
            assert item.tmp == ''
            # 644 records, the rewrite with mode 666 needs no chmod
            assert item.mode is None

    @pytest.mark.trio
    async def test_parallel_order(self, app_folder, fs):
        """The worker pool keeps the verdict and the order of the index."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'wrong')
        job = ResetJob(WEBSITE_SERVER)
        # force a pool batch per record on the small fixture tree: the
        # records are validated by the thread pool, not inline
        job.VALIDATE_BATCH = 1
        assert not job.validate_files()
        # every record is still checked once, in the order of the index
        # pack, whatever worker it ran on
        assert [item.info.path for item in job.error] == [
            path for path in job._index_pack.fileinfo
            if path in ('backend/__init__.py', 'backend/main.py')
        ]

    @pytest.mark.trio
    async def test_parallel_mode_fix(self, app_folder, fs):
        """A mode mismatch is fixed by a worker of the pool."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/main.py'
        # pyfakefs does not apply os.chmod on Windows, recreate the file
        fs.remove(target)
        fs.create_file(target, st_mode=0o100755, contents=WEBSITE_FILES['backend/main.py'][0])
        job = ResetJob(WEBSITE_SERVER)
        # force a pool batch per record on the small fixture tree: the
        # record is checked by the thread pool, not inline
        job.VALIDATE_BATCH = 1
        await job.tmp_manager_init()
        assert not job.validate_files()
        error = job.error[0]
        assert error.info.path == 'backend/main.py'
        # the tmp file is written by the worker that checked the record
        assert error.tmp
        assert file_read_bytes(error.tmp) == WEBSITE_FILES['backend/main.py'][0]

    @pytest.mark.trio
    async def test_parallel_shared_content_tmp(self, app_folder, fs):
        """Records sharing one stored block get a tmp file of their own."""
        await setup_app(fs)
        # config.py, settings.py and utils.py share one stored block; all
        # three are written with CRLF against eol=0 records, so the workers
        # of the three records apply for a tmp file of the same content at
        # the same time
        same = ['backend/config.py', 'backend/settings.py', 'backend/utils.py']
        for path in same:
            with open(env.PROJECT_ROOT / path, 'wb') as f:
                f.write(WEBSITE_FILES[path][0].replace(b'\n', b'\r\n'))
        job = ResetJob(WEBSITE_SERVER)
        job.VALIDATE_BATCH = 1
        await job.tmp_manager_init()
        assert not job.validate_files()
        assert [item.info.path for item in job.error] == same
        # every record owns its tmp file and the converted content in it,
        # no two records share the name of a tmp file
        tmps = [item.tmp for item in job.error]
        assert len(set(tmps)) == len(same)
        for item in job.error:
            assert file_read_bytes(item.tmp) == WEBSITE_FILES[item.info.path][0]

    @pytest.mark.trio
    async def test_parallel_error_waits_the_workers(self, app_folder, fs, monkeypatch):
        """An error of one worker reaches the caller after every worker
        finished, no worker keeps writing a tmp file behind the caller."""
        await setup_app(fs)
        job = ResetJob(WEBSITE_SERVER)
        paths = list(job._index_pack.fileinfo)
        # the first record of the index fails at once, the second one is
        # still running when the failure is known
        failing, slow = paths[0], paths[1]
        original = ResetJob._validate_file
        done = []

        def _validate(self, path, info):
            if path == failing:
                raise PermissionError('locked')
            if path == slow:
                time.sleep(0.2)
            done.append(path)
            return original(self, path, info)
        monkeypatch.setattr(ResetJob, '_validate_file', _validate)
        job.VALIDATE_BATCH = 1
        with pytest.raises(PermissionError, match='locked'):
            job.validate_files()
        # every other record was checked, the slow worker included, before
        # the error left validate_files()
        assert sorted(done) == sorted(set(paths) - {failing})

    def test_files_without_index_raises(self, app_folder):
        """validate_files() assumes the caller validated the index pack."""
        with pytest.raises(FileNotFoundError):
            ResetJob(WEBSITE_SERVER).validate_files()


class TestValidateEolFix:
    """validate_files(): a fixable EOL mismatch is written to a tmp file."""

    @pytest.mark.trio
    async def test_eol_fix_writes_tmp(self, app_folder, fs):
        """The converted content is written to a tmp, the record has it set."""
        await setup_app(fs)
        # backend/config.py is eol=0 (LF), the local file is CRLF
        target = env.PROJECT_ROOT / 'backend/config.py'
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n'))
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        assert not job.validate_files()
        assert len(job.error) == 1
        item = job.error[0]
        assert item.info.path == 'backend/config.py'
        assert item.tmp
        # backend/config.py is a 644 record, the converted content is
        # written with mode 666 which needs no chmod
        assert item.mode is None
        # the tmp carries the converted content, it passes the check
        assert file_read_bytes(item.tmp) == WEBSITE_FILES['backend/config.py'][0]
        assert job._matches(item.info, job._read_current(item.tmp)).match

    @pytest.mark.trio
    async def test_eol_fix_no_download(self, app_folder, fs):
        """download() moves a validation-fixed tmp to pending directly."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/config.py'
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n'))
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        await job.download()
        assert job.error == []
        assert len(job.pending) == 1
        item = job.pending[0]
        assert item.info.path == 'backend/config.py'
        assert file_read_bytes(item.tmp) == WEBSITE_FILES['backend/config.py'][0]

    @pytest.mark.trio
    async def test_run_eol_fix_without_download(self, app_folder, fs, monkeypatch):
        """run() repairs an EOL mismatch locally, no download is needed."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/config.py'
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['backend/config.py'][0].replace(b'\n', b'\r\n'))

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected for an EOL mismatch')
        monkeypatch.setattr(WEBSITE_SERVER, 'get_file_data', _fail)
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert job.error == []
        assert file_read_bytes(target) == WEBSITE_FILES['backend/config.py'][0]
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_eol_fix_755_record(self, app_folder, fs, monkeypatch):
        """An EOL-fixed 755 file keeps the execute bits after replace()."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'scripts/deploy.sh'
        # deploy.sh is eol=0 (LF) mode=755, the local file is CRLF
        with open(target, 'wb') as f:
            f.write(WEBSITE_FILES['scripts/deploy.sh'][0].replace(b'\n', b'\r\n'))
        monkeypatch.setattr(WEBSITE_SERVER, 'get_file_data', bad_content())
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert file_read_bytes(target) == WEBSITE_FILES['scripts/deploy.sh'][0]
        # the fake filesystem simulates the POSIX file modes
        assert os.stat(target).st_mode & 0o111 == 0o111


class TestValidateModeFix:
    """validate_files(): a mode-only mismatch is fixed without a download."""

    @pytest.mark.trio
    async def test_mode_fix_no_download(self, app_folder, fs, monkeypatch):
        """download() moves a validation-fixed tmp to pending directly."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/main.py'
        # 644 record, the local file has the execute bits
        fs.remove(target)
        fs.create_file(target, st_mode=0o100755, contents=WEBSITE_FILES['backend/main.py'][0])
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        await job.download()
        assert job.error == []
        assert len(job.pending) == 1
        item = job.pending[0]
        assert item.info.path == 'backend/main.py'
        assert item.mode == 0o644
        assert file_read_bytes(item.tmp) == WEBSITE_FILES['backend/main.py'][0]

    @pytest.mark.trio
    async def test_run_mode_fix_without_download(self, app_folder, fs, monkeypatch):
        """run() fixes a mode mismatch locally, no download is needed."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'backend/main.py'
        fs.remove(target)
        fs.create_file(target, st_mode=0o100755, contents=WEBSITE_FILES['backend/main.py'][0])

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected for a mode mismatch')
        monkeypatch.setattr(WEBSITE_SERVER, 'get_file_data', _fail)
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert job.error == []
        assert file_read_bytes(target) == WEBSITE_FILES['backend/main.py'][0]
        # the fake filesystem simulates the POSIX file modes, the
        # target is chmod-ed to the record mode
        assert os.stat(target).st_mode & 0o111 == 0

    @pytest.mark.trio
    async def test_run_mode_fix_755_record(self, app_folder, fs, monkeypatch):
        """A mode-only mismatch of a 755 record sets the execute bits."""
        await setup_app(fs)
        target = env.PROJECT_ROOT / 'scripts/deploy.sh'
        # deploy.sh is mode=755, the local file has no execute bits
        fs.remove(target)
        fs.create_file(target, st_mode=0o100644, contents=WEBSITE_FILES['scripts/deploy.sh'][0])
        monkeypatch.setattr(WEBSITE_SERVER, 'get_file_data', bad_content())
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert file_read_bytes(target) == WEBSITE_FILES['scripts/deploy.sh'][0]
        assert os.stat(target).st_mode & 0o111 == 0o111


class TestDownloadIndex:
    """download_index(): download the index pack from the server."""

    @pytest.mark.trio
    async def test_download_index(self, app_folder, monkeypatch):
        """The new index pack is prepared in the workspace."""
        bad = bytearray(WEBSITE_INDEX_PACK)
        bad[-5] ^= 0xFF
        os.makedirs(env.PROJECT_ROOT / '.pack', exist_ok=True)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        import alasio.deploy.pack.job_reset as module
        reads = []

        def _counting(file):
            reads.append(file)
            return file_read_bytes(file)
        monkeypatch.setattr(module, 'atomic_read_bytes', _counting)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert not job.validate_index()
        assert capture.concat() == """\
WARNING | Failed to validate the index pack: Failed to validate index checksum: checksum mismatch
"""
        await job.download_index()
        # the decoder of the downloaded index pack is cached, the next
        # validation reads it without the file again
        assert job.validate_index()
        # the local index pack is not replaced directly, the new index
        # pack is prepared in the workspace and replace_index() commits it
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == bytes(bad)
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{ResetJob.NEW_INDEX}'
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK
        # one read of the local index, one probe of the workspace tmp
        assert len(reads) == 2

    @pytest.mark.trio
    async def test_download_index_invalid(self, app_folder, monkeypatch):
        """An index pack that fails to decode or validate raises."""
        server = WEBSITE_SERVER
        monkeypatch.setattr(server, 'get_index_pack', bad_content())
        job = ResetJob(server)
        with pytest.raises(PackDecodeError):
            await job.download_index()

    @pytest.mark.trio
    async def test_download_index_reuse_tmp(self, app_folder, monkeypatch):
        """A leftover tmp file that matches the latest checksum is
        reused without a download."""
        # a valid new index pack in the workspace, the download is skipped
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{ResetJob.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(WEBSITE_INDEX_PACK)

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected, the tmp file is reused')
        monkeypatch.setattr(WEBSITE_SERVER, 'get_index_pack', _fail)
        job = ResetJob(WEBSITE_SERVER)
        await job.download_index()
        # the reused decoder is cached, the next validation passes
        assert job.validate_index()
        # the local index pack is not replaced, the tmp file is kept
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/index.pack')
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK
        # the record is ready for the commit: pending_index carries the
        # tmp file, replace_index() moves it to the local index pack
        index = job.pending_index
        assert index is not None
        assert index.info.path == '.pack/index.pack'
        assert index.tmp
        assert job.pending == []

    @pytest.mark.trio
    async def test_download_index_outdated_tmp_redownloaded(self, app_folder):
        """A leftover tmp file that mismatches the latest checksum is
        downloaded again."""
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{ResetJob.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(OTHER_INDEX)
        job = ResetJob(WEBSITE_SERVER)
        await job.download_index()
        # the outdated tmp file is replaced by the download
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK
        assert job.validate_index()

    @pytest.mark.trio
    async def test_download_index_broken_tmp_redownloaded(self, app_folder):
        """A leftover tmp file that fails to decode is downloaded again."""
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{ResetJob.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(b'garbage')
        job = ResetJob(WEBSITE_SERVER)
        await job.download_index()
        # the broken tmp file is replaced by the download
        assert file_read_bytes(tmp) == WEBSITE_INDEX_PACK
        assert job.validate_index()


class TestDownload:
    """download(): fetch the failed files from the server."""

    @pytest.mark.trio
    async def test_download_failed_files(self, app_folder, fs):
        """Failed files are downloaded to tmp files and moved to pending."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'wrong')
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        await job.download()
        assert job.error == []
        assert len(job.pending) == 2
        for item in job.pending:
            assert isinstance(item, PendingFile)
            assert item.tmp
            assert os.path.exists(item.tmp)
            # the tmp content passes the size + sha1 check
            assert job._matches(item.info, job._read_current(item.tmp))

    @pytest.mark.trio
    async def test_download_unsolvable(self, app_folder, fs, monkeypatch):
        """A file that cannot be downloaded stays in error."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        server = WEBSITE_SERVER
        monkeypatch.setattr(server, 'get_file_data', bad_content())
        job = ResetJob(server)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        with logger.mock_capture_writer() as capture:
            await job.download()
        assert capture.concat() == """\
WARNING | Failed to download backend/__init__.py: Failed to decode header: not a pack file: b'bad '
"""
        assert [item.info.path for item in job.error] == ['backend/__init__.py']
        assert job.pending == []

    @pytest.mark.trio
    async def test_download_deleted_marker(self, app_folder, fs):
        """A deleted marker needs no download, its target is removed."""
        await setup_app(fs)
        stale = env.PROJECT_ROOT / 'backend/tools/__init__.py'
        os.makedirs(stale.uppath(), exist_ok=True)
        with open(stale, 'wb') as f:
            f.write(b'old')
        job = ResetJob(WEBSITE_SERVER)
        job.validate_index()
        job.validate_files()
        await job.download()
        # no download for the deleted marker, but it is ready to replace
        assert job.error == []
        assert len(job.pending) == 1
        assert job.pending[0].info.edit == 2
        assert job.pending[0].tmp == ''

    @pytest.mark.trio
    async def test_download_reuse_tmp(self, app_folder, fs):
        """A leftover tmp file that passes the check is reused."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        # write a valid tmp file at the name download() applies for, it
        # should reuse it: the empty content of the record is the only one
        # of its kind in the index, so its rank is 0
        item = job.error[0]
        tmp = job.workspace.joinpath(f'{item.info.size}_{item.info.sha1.hex()}_0.tmp')
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(b'')
        await job.download()
        assert job.error == []
        assert job.pending[0].tmp == tmp

    @pytest.mark.trio
    async def test_download_shared_block_fetched_once(self, app_folder, fs, monkeypatch):
        """A stored block shared by several records is fetched once: the
        later records are written from the content the first one prepared
        instead of downloading the same range again."""
        await setup_app(fs)
        # config.py <- settings.py <- utils.py: one stored block,
        # three records
        same = ['backend/config.py', 'backend/settings.py', 'backend/utils.py']
        decoder = PackDecodeBase(WEBSITE_FULL_PACK)
        block = (decoder.fileinfo['backend/config.py'].data_start,
                 decoder.fileinfo['backend/config.py'].data_size)
        for path in same:
            info = decoder.fileinfo[path]
            assert (info.data_start, info.data_size) == block
            os.remove(env.PROJECT_ROOT / path)
        calls = []
        original = WEBSITE_SERVER.get_file_data

        async def _serve(dec, info):
            calls.append((info.data_start, info.data_size))
            return await original(dec, info)
        monkeypatch.setattr(WEBSITE_SERVER, 'get_file_data', _serve)
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert job.error == []
        for path in same:
            assert file_read_bytes(env.PROJECT_ROOT / path) == WEBSITE_FILES[path][0]
        # the shared range of the full pack is fetched once, not once
        # per record
        assert calls == [block]
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')


class TestReplace:
    """replace(): apply the downloaded files to the real files."""

    @pytest.mark.trio
    async def test_replace_downloaded_files(self, app_folder, fs):
        """The tmp files are moved to the target paths."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'wrong')
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        await job.download()
        job.replace()
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/__init__.py') == b''
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/main.py') == \
            WEBSITE_FILES['backend/main.py'][0]
        # the workspace is kept, run() cleans it up
        assert os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_replace_deleted_marker(self, app_folder, fs):
        """A deleted marker removes the stale file."""
        await setup_app(fs)
        stale = env.PROJECT_ROOT / 'backend/tools/__init__.py'
        os.makedirs(stale.uppath(), exist_ok=True)
        with open(stale, 'wb') as f:
            f.write(b'old')
        job = ResetJob(WEBSITE_SERVER)
        job.validate_index()
        job.validate_files()
        await job.download()
        job.replace()
        assert not os.path.exists(stale)

    @pytest.mark.trio
    async def test_replace_mode(self, app_folder, fs):
        """A downloaded 755 file is executable after replace."""
        await setup_app(fs)
        # remove the 755 record, download and replace it
        target = env.PROJECT_ROOT / 'scripts/deploy.sh'
        os.remove(target)
        job = ResetJob(WEBSITE_SERVER)
        await job.tmp_manager_init()
        job.validate_index()
        job.validate_files()
        await job.download()
        job.replace()
        assert file_read_bytes(target) == WEBSITE_FILES['scripts/deploy.sh'][0]
        assert os.stat(target).st_mode & 0o111 == 0o111


class TestRun:
    """run(): write the marker, validate, download, replace."""

    @pytest.mark.trio
    async def test_run_valid(self, app_folder, fs):
        """A valid folder passes and the workspace is cleaned."""
        await setup_app(fs)
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert job.error == []
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_repairs_files(self, app_folder, fs):
        """Failed files are downloaded and replaced."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        with open(env.PROJECT_ROOT / 'backend/main.py', 'wb') as f:
            f.write(b'wrong')
        job = ResetJob(WEBSITE_SERVER)
        assert await run_reset(job)
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/__init__.py') == b''
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/main.py') == \
            WEBSITE_FILES['backend/main.py'][0]
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_downloads_index(self, app_folder):
        """A missing index pack is downloaded from the server."""
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
INFO | Reset done
"""
        # the index pack is downloaded and all files are unpacked
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == WEBSITE_INDEX_PACK
        assert file_read_bytes(env.PROJECT_ROOT / 'backend/main.py') == \
            WEBSITE_FILES['backend/main.py'][0]
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_corrupted_index(self, app_folder):
        """A corrupted index pack is downloaded from the server."""
        bad = bytearray(WEBSITE_INDEX_PACK)
        bad[-5] ^= 0xFF
        os.makedirs(env.PROJECT_ROOT / '.pack', exist_ok=True)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the index pack: Failed to validate index checksum: checksum mismatch
INFO | Reset done
"""
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == WEBSITE_INDEX_PACK
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_reuses_leftover_tmp(self, app_folder, fs, monkeypatch):
        """A run resumed from an interruption reuses the leftover
        new index tmp instead of downloading it again."""
        await setup_app(fs)
        # the local index is broken (an interruption after
        # download_index(), before replace())
        bad = bytearray(WEBSITE_INDEX_PACK)
        bad[-5] ^= 0xFF
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        # the new index tmp left by the interruption, self-consistent
        # and matching the latest checksum
        tmp = env.PROJECT_ROOT / f'.pack/workspace/{ResetJob.NEW_INDEX}'
        os.makedirs(tmp.uppath(), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(WEBSITE_INDEX_PACK)

        async def _fail(*args, **kwargs):
            raise AssertionError('no download expected, the tmp file is reused')
        monkeypatch.setattr(WEBSITE_SERVER, 'get_index_pack', _fail)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the index pack: Failed to validate index checksum: checksum mismatch
INFO | Reset done
"""
        assert job.error == []
        # the new index pack is applied by replace()
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == WEBSITE_INDEX_PACK
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_outdated_index_repaired(self, app_folder, fs):
        """A self-consistent but outdated index pack is downloaded
        again, the files are checked against the latest index."""
        await setup_app(fs)
        # a valid index pack of another version, its own checksum
        # passes but the latest checksum differs
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(OTHER_INDEX)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the latest index: local checksum d7431ce092c43d751ef433cabd431ee3b003cad6 != 887e26978116304ea3a5b23c8b41f88a838d0e61
INFO | Reset done
"""
        assert job.error == []
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == WEBSITE_INDEX_PACK
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    @pytest.mark.trio
    async def test_run_download_index_invalid(self, app_folder, monkeypatch):
        """A downloaded index pack that fails validation is cleaned up."""
        # the local index pack is broken, the server one is broken too
        bad = bytearray(WEBSITE_INDEX_PACK)
        bad[-5] ^= 0xFF
        os.makedirs(env.PROJECT_ROOT / '.pack', exist_ok=True)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(bad)
        server = WEBSITE_SERVER
        monkeypatch.setattr(server, 'get_index_pack', bad_content(bytes(bad)))
        job = ResetJob(server)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the index pack: Failed to validate index checksum: checksum mismatch
WARNING | Failed to reset: Failed to validate index checksum: checksum mismatch, keeping the workspace for the next run
"""
        # the broken index pack is not replaced, the workspace is kept
        # as the resume base of the next run
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == bytes(bad)
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == ResetJob.MARK

    @pytest.mark.trio
    async def test_run_unsolvable(self, app_folder, fs, monkeypatch):
        """A file that cannot be downloaded stays in error."""
        await setup_app(fs)
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        server = WEBSITE_SERVER
        monkeypatch.setattr(server, 'get_file_data', bad_content())
        job = ResetJob(server)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to download backend/__init__.py: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to reset: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['backend/__init__.py']
        # the failed record is retried by the next run from the kept
        # workspace
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == ResetJob.MARK

    @pytest.mark.trio
    async def test_run_no_server(self, app_folder):
        """A missing server fails the run with a warning, the job file
        is kept for the next run to resume."""
        job = ResetJob(None)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT}/.pack/index.pack'
WARNING | Failed to reset: Failed to download the index pack: no server provided, keeping the workspace for the next run
"""
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/workspace/job.pack') == ResetJob.MARK

    @pytest.mark.trio
    async def test_failed_run_keeps_the_old_index(self, app_folder, fs, monkeypatch):
        """A flow with records left in error does not commit the new
        index pack: the local version does not advance."""
        await setup_app(fs)
        # an outdated (self-consistent but not the latest) local index:
        # the run prepares the latest one during the flow
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(OTHER_INDEX)
        # a file that cannot be downloaded: the run ends with an error
        os.remove(env.PROJECT_ROOT / 'backend/__init__.py')
        server = WEBSITE_SERVER

        async def _index_pack(version, checksum=''):
            return PackDecodeBase(WEBSITE_INDEX_PACK)
        monkeypatch.setattr(server, 'get_index_pack', _index_pack)
        monkeypatch.setattr(server, 'get_file_data', bad_content())
        job = ResetJob(server)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the latest index: local checksum d7431ce092c43d751ef433cabd431ee3b003cad6 != 887e26978116304ea3a5b23c8b41f88a838d0e61
WARNING | Failed to download backend/__init__.py: Failed to decode header: not a pack file: b'bad '
WARNING | Failed to reset: 1 file(s) stayed in error, the workspace is kept for the next run
"""
        assert [item.info.path for item in job.error] == ['backend/__init__.py']
        # the new index pack was prepared but not committed: the local
        # index pack is still the outdated one, the next check still
        # sees the target as updatable
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == OTHER_INDEX

    @pytest.mark.trio
    async def test_interrupted_replace_keeps_the_old_index(self, app_folder, fs, monkeypatch):
        """An interruption during the data pass does not commit the new
        index pack: the version only advances when every file landed."""
        await setup_app(fs)
        with open(env.PROJECT_ROOT / '.pack/index.pack', 'wb') as f:
            f.write(OTHER_INDEX)
        # two damaged files: the first replace succeeds, the second
        # raises, the index commit at the end of replace() never runs
        for path in ('backend/config.py', 'backend/main.py'):
            with open(env.PROJECT_ROOT / path, 'wb') as f:
                f.write(b'wrong')
        import alasio.deploy.pack.job_base as job_base
        original = job_base.atomic_replace
        calls = []

        def _fail(tmp, target):
            if calls:
                raise PermissionError('interrupted')
            calls.append(target)
            return original(tmp, target)
        monkeypatch.setattr(job_base, 'atomic_replace', _fail)
        job = ResetJob(WEBSITE_SERVER)
        with logger.mock_capture_writer() as capture:
            assert not await job.run()
        # the replace failure is an error: real files may be partially
        # replaced, it is not the safe "no real file was written" case
        assert capture.concat() == f"""\
INFO | Resetting files to "{env.PROJECT_ROOT}"
WARNING | Failed to validate the latest index: local checksum d7431ce092c43d751ef433cabd431ee3b003cad6 != 887e26978116304ea3a5b23c8b41f88a838d0e61
ERROR | Failed to replace file: interrupted, keeping the workspace for the next run
"""
        # the interrupted pass replaced a data file, never the index pack
        assert len(calls) == 1
        assert not str(calls[0]).endswith('index.pack')
        # the commit never ran: the old index pack is still in place
        assert file_read_bytes(env.PROJECT_ROOT / '.pack/index.pack') == OTHER_INDEX
