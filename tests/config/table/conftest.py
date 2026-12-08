import pytest

from alasio.config.table.key import AlasioKeyTable
from alasio.db.conn import SQLITE_POOL
from alasio.logger import logger

MEMORY = ':memory:'


@pytest.fixture(autouse=True)
def cleanup_memory_db():
    """Clear the in-memory config database after each test"""
    yield
    with logger.mock_capture_writer():
        SQLITE_POOL.delete_file(MEMORY)


@pytest.fixture
def table():
    return AlasioKeyTable(MEMORY)
