import pytest

from alasio.db.conn import SQLITE_POOL
from alasio.logger import logger

MEMORY = ':memory:'


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the shared in-memory config database around each test."""
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)
    yield
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)
