"""
Configuration of the deployment tests.

The deployment code asks the running system for the tags a wheel has to match,
and macOS is the one platform whose tags need a version the host reports: the
tag generation reads /System/Library/CoreServices/SystemVersion.plist through
os.path.exists() and open(). The in-memory filesystem of the filesystem fixture
answers that read with "no such file", platform.mac_ver() returns an empty
release, and the tag generation fails on int('') of that empty version. Every
other platform derives its tags without that file.

The version of the host is read here, while the disk of the process is the real
one, and a test that runs under the in-memory filesystem still answers
mac_ver() with it. The deployment code keeps the behavior of pip, which has no
fallback for a system version it cannot read.
"""
import platform

import pytest

# The macOS version of the host, read before a test can replace the filesystem
HOST_MAC_VER = platform.mac_ver()


@pytest.fixture(autouse=True)
def host_system_version(monkeypatch):
    """
    Answer platform.mac_ver() with the version of the host.

    Args:
        monkeypatch (MonkeyPatch): The monkeypatch fixture of pytest
    """
    monkeypatch.setattr(platform, 'mac_ver', lambda: HOST_MAC_VER)
