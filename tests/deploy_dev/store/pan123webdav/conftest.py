"""
Fixtures of the 123pan WebDAV tests.

The API and the store are exercised against a fake 123pan WebDAV service that
runs as a starlette app in the event loop of the test (see
fake_pan123webdav.py, over httpx2.ASGITransport): no socket is bound, so the
workers that run these files in parallel never compete for a port, and the
client parses a real answer instead of a canned one.
"""

import pytest

from tests.deploy_dev.store.pan123webdav.fake_pan123webdav import FakePan123WebDav


@pytest.fixture
async def fake_webdav():
    """
    The fake 123pan WebDAV service of one test.

    Yields:
        FakePan123WebDav: The service, its clients are closed when the test ends
    """
    service = FakePan123WebDav()
    try:
        yield service
    finally:
        await service.aclose()


@pytest.fixture
async def api(fake_webdav):
    """
    An API client of the fake service, bound to the base collection.

    Yields:
        Pan123WebDavApi: The API, closed when the test ends
    """
    client = fake_webdav.api()
    try:
        yield client
    finally:
        await client.aclose()
