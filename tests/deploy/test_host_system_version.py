"""
Tests for the host system version the deployment tests run with.

The tag generation of macOS reads the version of the system from
/System/Library/CoreServices/SystemVersion.plist, and the in-memory filesystem
of the filesystem fixture cannot answer that read. A test that builds the tags
of the running interpreter would then fail on int('') of an empty version, a
failure of the harness and not of the code under test. These tests pin that a
test under the in-memory filesystem still sees the version of the host.
"""
import platform

import pytest

from alasio.deploy.pip_download._tags import mac_platforms
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy import conftest

# A version the host never reports, so the answer of the fixture is the version
# the test gave and not the one of the runner
FAKE_MAC_VER = ('14.0', ('', '', ''), 'arm64')


class TestHostSystemVersion:
    """The macOS version of the host survives the in-memory filesystem."""

    def test_the_version_is_read_from_the_host(self):
        """The version of the host is read before a test replaces the disk."""
        assert conftest.HOST_MAC_VER == platform.mac_ver()

    def test_the_version_survives_the_in_memory_filesystem(self, fs, monkeypatch):
        """A test under the in-memory filesystem answers the host version."""
        monkeypatch.setattr(conftest, 'HOST_MAC_VER', FAKE_MAC_VER)
        # the in-memory filesystem has no system version file at all
        assert not fs.exists('/System/Library/CoreServices/SystemVersion.plist')
        assert platform.mac_ver() == FAKE_MAC_VER

    def test_the_tags_of_the_host_version_are_generated(self, fs, monkeypatch):
        """The version the host reports yields the tags of its release."""
        monkeypatch.setattr(conftest, 'HOST_MAC_VER', FAKE_MAC_VER)
        assert list(mac_platforms())[:2] == [
            'macosx_14_0_arm64',
            'macosx_14_0_universal2',
        ]


if __name__ == '__main__':
    pytest.main([__file__, '-q'])
