"""
Fixtures for the tests of the config repair process.

A job repairs a real config table, and the tests of a job run on the in-memory
database of the repair domain: it is dropped between two tests, or the second one
reads what the first one repaired.
"""
import pytest

from alasio.db.conn import SQLITE_POOL
from alasio.logger import logger


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the in-memory config database after each test"""
    yield
    # delete_file(':memory:') will release the pool and clear the database, and
    # the pool logs what it drops: that line belongs to the teardown. The writer
    # is not captured while the test runs, so a test can drive it itself (the
    # repair entry mutes the logger of its spawn child)
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(':memory:')
