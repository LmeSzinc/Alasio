"""
Tests for the launcher cleanup (alasio/deploy_dev/release/cleanup_launcher.py):

- ``read_pe_machine`` / ``find_toolkit_platform``, the target platform read
  from the toolkit interpreter;
- ``cleanup_python_launchers``, the Windows launchers of the other platforms
  removed from pip and setuptools.
"""
import os
import struct

import pytest

from alasio.deploy_dev.release.cleanup_launcher import cleanup_python_launchers, find_toolkit_platform, read_pe_machine
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

# Toolkit layout of a release
RELEASE = '/release'
TOOLKIT = f'{RELEASE}/toolkit'
SITE_PACKAGES = f'{TOOLKIT}/Lib/site-packages'

# Windows launchers shipped by pip's vendored distlib and by setuptools
DISTLIB_LAUNCHERS = (
    't32.exe',
    't64.exe',
    't64-arm.exe',
    'w32.exe',
    'w64.exe',
    'w64-arm.exe',
)
SETUPTOOLS_LAUNCHERS = (
    'cli-32.exe',
    'cli-64.exe',
    'cli-arm64.exe',
    'cli.exe',
    'gui-32.exe',
    'gui-64.exe',
    'gui-arm64.exe',
    'gui.exe',
)


def make_pe(machine, offset=0x40):
    """
    Build a minimal PE image header with the given machine type.

    Args:
        machine (int): Machine field of the PE header
        offset (int): Offset of the PE signature, written to e_lfanew

    Returns:
        bytes: The PE image header
    """
    data = bytearray(offset + 0x20)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 0x3C, offset)
    data[offset:offset + 4] = b'PE\0\0'
    struct.pack_into('<H', data, offset + 4, machine)
    return bytes(data)


def create_windows_toolkit(fake, machine):
    """
    Create the layout of a Windows toolkit with the given interpreter machine.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        machine (int): Machine field of toolkit/python.exe
    """
    fake.create_file(f'{TOOLKIT}/python.exe', contents=make_pe(machine))
    fake.create_file(f'{TOOLKIT}/Lib/os.py', contents=b'')


def create_launchers(fake, site_packages=SITE_PACKAGES):
    """
    Create the launcher stubs of pip's distlib (vendored and standalone) and
    setuptools, plus non-executable files that the cleanup must keep.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        site_packages (str): Path to the toolkit site-packages folder
    """
    for name in DISTLIB_LAUNCHERS:
        fake.create_file(f'{site_packages}/pip/_vendor/distlib/{name}', contents=b'launcher')
        fake.create_file(f'{site_packages}/distlib/{name}', contents=b'launcher')
    for name in SETUPTOOLS_LAUNCHERS:
        fake.create_file(f'{site_packages}/setuptools/{name}', contents=b'launcher')
    fake.create_file(f'{site_packages}/pip/_vendor/distlib/scripts.py', contents=b'')
    fake.create_file(f'{site_packages}/setuptools/script.tmpl', contents=b'')


def list_exes(fake, folder):
    """
    Sorted names of the executable files left in a folder.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        folder (str): Path of the folder

    Returns:
        list[str]: Sorted names of the .exe files in the folder
    """
    return sorted(name for name in os.listdir(folder) if name.endswith('.exe'))


class TestReadPeMachine:
    @pytest.mark.parametrize('machine', [0x014C, 0x8664, 0xAA64])
    def test_reads_the_machine(self, fs, machine):
        """The Machine field is read from the PE header."""
        fs.create_file('/python.exe', contents=make_pe(machine))
        assert read_pe_machine('/python.exe') == machine

    @pytest.mark.parametrize('contents', [
        b'',
        b'MZ',
        b'not a pe file' * 8,
        b'MZ' + b'\0' * 0x3E,
    ])
    def test_rejects_non_pe(self, fs, contents):
        """A file that is not a PE image has no machine type."""
        fs.create_file('/python.exe', contents=contents)
        assert read_pe_machine('/python.exe') is None

    def test_rejects_a_bad_pe_signature(self, fs):
        """An MZ file without the PE signature is not a PE image."""
        data = bytearray(make_pe(0x8664))
        data[0x40:0x44] = b'NE\0\0'
        fs.create_file('/python.exe', contents=bytes(data))
        assert read_pe_machine('/python.exe') is None

    def test_rejects_a_pe_offset_out_of_range(self, fs):
        """An e_lfanew past the end is not a PE image."""
        data = bytearray(0x40)
        data[:2] = b'MZ'
        struct.pack_into('<I', data, 0x3C, 0x1000)
        fs.create_file('/python.exe', contents=bytes(data))
        assert read_pe_machine('/python.exe') is None

    def test_missing_file(self, fs):
        """A missing file has no machine type."""
        assert read_pe_machine('/missing.exe') is None


class TestFindToolkitPlatform:
    @pytest.mark.parametrize('machine, expected', [
        (0x8664, 'win-amd64'),
        (0xAA64, 'win-arm64'),
        (0x014C, 'win32'),
    ])
    def test_windows_toolkit(self, fs, machine, expected):
        """The machine of toolkit/python.exe names the target platform."""
        create_windows_toolkit(fs, machine)
        assert find_toolkit_platform(PathStr.new(RELEASE)) == expected

    def test_posix_toolkit(self, fs):
        """The POSIX stdlib layout is a POSIX toolkit."""
        fs.create_file(f'{TOOLKIT}/lib/python3.8/os.py', contents=b'')
        assert find_toolkit_platform(PathStr.new(RELEASE)) == 'posix'

    def test_windows_layout_without_pe(self, fs):
        """A Windows layout without a readable interpreter is unknown."""
        fs.create_file(f'{TOOLKIT}/Lib/os.py', contents=b'')
        assert find_toolkit_platform(PathStr.new(RELEASE)) is None

    def test_missing_toolkit(self, fs):
        """A release without a toolkit has no target platform."""
        assert find_toolkit_platform(PathStr.new(RELEASE)) is None


class TestCleanupPythonLaunchers:
    @pytest.mark.parametrize('machine, kept_distlib, kept_setuptools', [
        (0x8664, ['t64.exe', 'w64.exe'], ['cli-64.exe', 'gui-64.exe']),
        (
            0xAA64,
            ['t64-arm.exe', 'w64-arm.exe'],
            ['cli-arm64.exe', 'gui-arm64.exe'],
        ),
        (
            0x014C,
            ['t32.exe', 'w32.exe'],
            ['cli-32.exe', 'cli.exe', 'gui-32.exe', 'gui.exe'],
        ),
    ])
    def test_windows_keeps_the_target_launchers(
            self, fs, machine, kept_distlib, kept_setuptools):
        """The launchers of the toolkit interpreter stay, the others are removed."""
        create_windows_toolkit(fs, machine)
        create_launchers(fs)
        cleanup_python_launchers(PathStr.new(RELEASE), PathStr.new(SITE_PACKAGES))
        assert list_exes(fs, f'{SITE_PACKAGES}/pip/_vendor/distlib') == kept_distlib
        assert list_exes(fs, f'{SITE_PACKAGES}/distlib') == kept_distlib
        assert list_exes(fs, f'{SITE_PACKAGES}/setuptools') == kept_setuptools
        assert os.path.exists(f'{SITE_PACKAGES}/pip/_vendor/distlib/scripts.py')
        assert os.path.exists(f'{SITE_PACKAGES}/setuptools/script.tmpl')

    def test_posix_removes_all_windows_launchers(self, fs):
        """A POSIX toolkit reads no Windows launcher, so none is kept."""
        fs.create_file(f'{TOOLKIT}/lib/python3.8/os.py', contents=b'')
        site = f'{TOOLKIT}/lib/python3.8/site-packages'
        create_launchers(fs, site)
        cleanup_python_launchers(PathStr.new(RELEASE), PathStr.new(site))
        assert list_exes(fs, f'{site}/pip/_vendor/distlib') == []
        assert list_exes(fs, f'{site}/distlib') == []
        assert list_exes(fs, f'{site}/setuptools') == []
        assert os.path.exists(f'{site}/pip/_vendor/distlib/scripts.py')
        assert os.path.exists(f'{site}/setuptools/script.tmpl')

    def test_unknown_toolkit_keeps_every_launcher(self, fs, capsys):
        """Without a known toolkit platform nothing is removed."""
        create_launchers(fs)
        cleanup_python_launchers(PathStr.new(RELEASE), PathStr.new(SITE_PACKAGES))
        assert list_exes(fs, f'{SITE_PACKAGES}/pip/_vendor/distlib') == sorted(DISTLIB_LAUNCHERS)
        assert list_exes(fs, f'{SITE_PACKAGES}/distlib') == sorted(DISTLIB_LAUNCHERS)
        assert list_exes(fs, f'{SITE_PACKAGES}/setuptools') == sorted(SETUPTOOLS_LAUNCHERS)
        assert 'Skip platform launcher cleanup' in capsys.readouterr().out
