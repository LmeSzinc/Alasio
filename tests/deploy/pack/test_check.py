"""
Tests for DeployJob.check: the read-only version check of the update flow.

The server is an in-memory MockServerFile, the local ledger is built by
UnpackJob like the other e2e tests. check() is read-only: no lock is
taken and nothing is written, a check never conflicts with an update of
the same target. check(version) verifies additionally that the server
publishes the given version as its latest one: a server that publishes
another version provides no valid update and is refused.

Every test is async (pytest-trio): the network phase awaits the mock
transport on the test event loop, the local read runs in a worker thread.
"""
import os

import pytest

from alasio.deploy.pack.decode_base import PackDecodeBase
from alasio.deploy.pack.job import DeployCheck, DeployJob
from alasio.deploy.pack.job_unpack import UnpackJob
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK, MockServerFile

# the server publishes c1, a second server publishes c2 on top of it (the
# same packs under another version: the check only compares version strings
# and the latest checksum)
SERVER_C1 = MockServerFile()
SERVER_C1.register_version('c1', WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK)
SERVER_C2 = MockServerFile()
SERVER_C2.register_version('c1', WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK)
SERVER_C2.register_version('c2', WEBSITE_FULL_PACK, WEBSITE_INDEX_PACK)
# the checksum of the latest index pack, the trailing digest of the pack
LATEST_CHECKSUM = PackDecodeBase(WEBSITE_INDEX_PACK).index_checksum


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


class TestDeployCheck:
    """The read-only check of one deploy target."""

    @pytest.mark.trio
    async def test_uptodate(self, app_folder):
        """The local version is the latest one."""
        await unpack(WEBSITE_FULL_PACK)

        with logger.mock_capture_writer() as capture:
            check = await DeployJob(server=SERVER_C1).check()
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c1
INFO | Already up to date: c1
"""

        assert isinstance(check, DeployCheck)
        assert check.local == 'c1'
        assert check.latest == 'c1'
        assert check.checksum == LATEST_CHECKSUM
        assert check.uptodate() is True

    @pytest.mark.trio
    async def test_available(self, app_folder):
        """The local version is older than the latest one."""
        await unpack(WEBSITE_FULL_PACK)

        with logger.mock_capture_writer() as capture:
            check = await DeployJob(server=SERVER_C2).check()
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
"""

        assert (check.local, check.latest) == ('c1', 'c2')
        assert check.checksum == LATEST_CHECKSUM
        assert check.uptodate() is False

    @pytest.mark.trio
    async def test_local_missing(self, app_folder):
        """Without a local index pack the version is unknown: never up to date."""
        with logger.mock_capture_writer() as capture:
            check = await DeployJob(server=SERVER_C1).check()
        assert capture.concat() == f"""\
INFO | [CurrentVersion] 
INFO | [LatestVersion] c1
INFO | Update available: no local version, latest is c1
"""

        assert (check.local, check.latest) == ('', 'c1')
        assert check.uptodate() is False

    @pytest.mark.trio
    async def test_local_corrupted(self, app_folder):
        """A malformed local index pack reads as an unknown version."""
        os.makedirs(env.PROJECT_ROOT.joinpath('.pack'))
        with open(env.PROJECT_ROOT.joinpath('.pack/index.pack'), 'wb') as f:
            f.write(b'garbage')

        with logger.mock_capture_writer() as capture:
            check = await DeployJob(server=SERVER_C1).check()
        assert capture.concat() == f"""\
INFO | [CurrentVersion] 
INFO | [LatestVersion] c1
INFO | Update available: no local version, latest is c1
"""

        assert check.local == ''
        assert check.uptodate() is False

    @pytest.mark.trio
    async def test_known_version(self, app_folder):
        """The version-driven check accepts the version the server publishes
        as its latest: the pair is the one of the latest-driven check."""
        await unpack(WEBSITE_FULL_PACK)

        with logger.mock_capture_writer() as capture:
            check = await DeployJob(server=SERVER_C2).check(version='c2')
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
"""

        assert (check.local, check.latest) == ('c1', 'c2')
        assert check.checksum == LATEST_CHECKSUM
        assert check.uptodate() is False

    @pytest.mark.trio
    async def test_known_version_not_published(self, app_folder):
        """A server that does not publish the requested version provides no
        valid update, even when the local version already is the requested
        one."""
        await unpack(WEBSITE_FULL_PACK)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError, match='no valid update'):
                await DeployJob(server=SERVER_C2).check(version='c1')
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
"""

    @pytest.mark.trio
    async def test_no_server(self, app_folder):
        """A target created without a server cannot check."""
        with pytest.raises(ValueError, match='no server'):
            await DeployJob().check()
        with pytest.raises(ValueError, match='no server'):
            await DeployJob().check(version='c1')

    @pytest.mark.trio
    async def test_read_only(self, app_folder):
        """check() takes no lock and writes nothing."""
        await unpack(WEBSITE_FULL_PACK)
        index_before = file_read_bytes(env.PROJECT_ROOT.joinpath('.pack/index.pack'))

        with logger.mock_capture_writer() as capture:
            await DeployJob(server=SERVER_C2).check()
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
"""

        assert file_read_bytes(env.PROJECT_ROOT.joinpath('.pack/index.pack')) == index_before
        assert not os.path.exists(env.PROJECT_ROOT.joinpath('.pack/workspace'))
        assert not os.path.exists(env.PROJECT_ROOT.joinpath('.pack/lock'))


class TestCheckLogs:
    """The version pair is logged like the version step of update()."""

    @pytest.mark.trio
    async def test_check_logs_the_versions(self, app_folder):
        await unpack(WEBSITE_FULL_PACK)
        with logger.mock_capture_writer() as capture:
            await DeployJob(server=SERVER_C2).check()
        assert capture.concat() == """\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
"""

    @pytest.mark.trio
    async def test_update_logs_the_versions_once(self, app_folder):
        """update() takes the versions from check(), the pair is logged once."""
        await unpack(WEBSITE_FULL_PACK)
        with logger.mock_capture_writer() as capture:
            assert await DeployJob(server=SERVER_C2).update()
        # the pair is logged once, by the check of the flow (the server
        # publishes no update pack: the flow falls back to the rebuild)
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
WARNING | Request to "http://mock/c2/update_c1.pack" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://mock/c2/update_c1.pack'
WARNING | Failed to get the update pack c1 -> c2: Client error '404 Not Found' for url 'http://mock/c2/update_c1.pack', rebuilding from the latest index
INFO | Rebuilding files to "{env.PROJECT_ROOT}"
INFO | Rebuild done
"""

    @pytest.mark.trio
    async def test_check_logs_the_pair_with_a_version(self, app_folder):
        """A given version only verifies the latest one: the pair is logged
        like the latest-driven check logs it."""
        await unpack(WEBSITE_FULL_PACK)
        with logger.mock_capture_writer() as capture:
            await DeployJob(server=SERVER_C2).check(version='c2')
        assert capture.concat() == """\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
"""

    @pytest.mark.trio
    async def test_update_with_a_version_logs_the_pair_once(self, app_folder):
        """The version-driven update() takes the pair from check(version),
        the pair is logged once."""
        await unpack(WEBSITE_FULL_PACK)
        with logger.mock_capture_writer() as capture:
            assert await DeployJob(server=SERVER_C2).update(version='c2')
        # the pair is logged once, by the check(version) of the flow (the
        # server publishes no update pack: the flow falls back to the rebuild)
        assert capture.concat() == f"""\
INFO | [CurrentVersion] c1
INFO | [LatestVersion] c2
INFO | Update available: c1 -> c2
WARNING | Request to "http://mock/c2/update_c1.pack" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://mock/c2/update_c1.pack'
WARNING | Failed to get the update pack c1 -> c2: Client error '404 Not Found' for url 'http://mock/c2/update_c1.pack', rebuilding from the latest index
INFO | Rebuilding files to "{env.PROJECT_ROOT}"
INFO | Rebuild done
"""
