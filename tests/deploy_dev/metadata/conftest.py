"""
Fixtures of the metadata reader: an in-memory index and a wheel builder.

The index is the shared double of tests/deploy_dev/pypi_mock.py, which answers
the pages, the files, the byte ranges and the PEP 658 metadata file of a wheel.
Nothing reaches the network and nothing reaches the disk.
"""
import pytest

from alasio.logger.writer import LogWriter
from tests.deploy_dev.pypi_mock import INDEX_URL, MockIndex

__all__ = ['INDEX_URL', 'index']


@pytest.fixture(autouse=True)
def mute_log_file():
    """
    Keep the tests from opening log files in the project log directory.

    The provider tests read the mock index pages through the real fetcher
    without the in-memory filesystem: their index page downloads would create
    log/{date}__main__.txt in the repository. The in-memory filesystem fixture
    redirects the writes already, this also covers the tests that do not use
    it.

    The log assertions keep working: the tests capture with
    logger.mock_capture_writer(), which swaps the writer in front of the
    (muted) file target.
    """
    LogWriter().mute(fd=True)
    yield
    # Drop whatever fd the test left cached (real or fake) before unmuting
    LogWriter().close_fd()


@pytest.fixture
def index():
    """
    The mock index of one test.

    Returns:
        MockIndex: The index
    """
    return MockIndex()
