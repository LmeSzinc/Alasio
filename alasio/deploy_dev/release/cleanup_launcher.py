"""
Cleanup the Windows launchers of the release toolkit for the target platform

pip vendors distlib and setuptools ships the launchers of every Windows
architecture (32 bit, x64 and arm64). The runtime reads only the launcher of
the target platform (see EntryScripts.launcher_name). The other binaries are
dead weight, and on an x64 or POSIX build the arm64 launchers also make
7-Zip pack a separate ARM64 filter block, which extractors older than
7-Zip 23.00 cannot decode.
"""
import struct

from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, file_remove
from alasio.ext.path.iter import iter_folders

# Machine values of the PE header, the field the Windows loader and 7-Zip read
# to pick the architecture of an executable
PE_MACHINE_I386 = 0x014C
PE_MACHINE_AMD64 = 0x8664
PE_MACHINE_ARM64 = 0xAA64

# Platform name (the sysconfig.get_platform() spelling) of each machine type
PE_PLATFORMS = {
    PE_MACHINE_I386: 'win32',
    PE_MACHINE_AMD64: 'win-amd64',
    PE_MACHINE_ARM64: 'win-arm64',
}

# Windows launchers of distlib shipped in pip (vendored or standalone).
# EntryScripts.launcher_name() picks the launcher of the target environment:
# t/w for console/gui scripts, the pointer width and the arm suffix. A POSIX
# toolkit reads no launcher at all.
DISTLIB_LAUNCHERS = {
    'win32': {'t32.exe', 'w32.exe'},
    'win-amd64': {'t64.exe', 'w64.exe'},
    'win-arm64': {'t64-arm.exe', 'w64-arm.exe'},
}
DISTLIB_LAUNCHER_NAMES = frozenset().union(*DISTLIB_LAUNCHERS.values())

# Windows launchers of setuptools, picked by get_win_launcher() from the same
# machine type. cli.exe and gui.exe are copies of the 32 bit launchers, kept
# for old setuptools versions.
SETUPTOOLS_LAUNCHERS = {
    'win32': {'cli-32.exe', 'gui-32.exe', 'cli.exe', 'gui.exe'},
    'win-amd64': {'cli-64.exe', 'gui-64.exe'},
    'win-arm64': {'cli-arm64.exe', 'gui-arm64.exe'},
}
SETUPTOOLS_LAUNCHER_NAMES = frozenset().union(*SETUPTOOLS_LAUNCHERS.values())


def rm(path):
    """
    Remove a file

    Args:
        path (str | PathStr): Path of the file to remove
    """
    if file_remove(path):
        print(f'remove {path}')


def read_pe_machine(file):
    """
    Read the machine type from the PE header of an executable

    Args:
        file (str | PathStr): Path to the executable

    Returns:
        int | None: Machine field of the PE header, e.g. 0x8664 for x64 and
            0xAA64 for arm64, None when the file is not a PE image
    """
    try:
        data = atomic_read_bytes(file)
    except OSError:
        return None
    if len(data) < 0x40 or data[:2] != b'MZ':
        return None
    offset = struct.unpack_from('<I', data, 0x3C)[0]
    if offset + 6 > len(data) or data[offset:offset + 4] != b'PE\0\0':
        return None
    return struct.unpack_from('<H', data, offset + 4)[0]


def find_toolkit_platform(root: PathStr):
    """
    Find the platform of the bundled toolkit

    The stdlib layout tells Windows from POSIX, the PE header of the Windows
    interpreter tells the machine type of a Windows toolkit. The running
    interpreter is not read: the cleanup can be started by another interpreter.

    Args:
        root (PathStr): Path to the release folder

    Returns:
        str | None: 'win-amd64', 'win-arm64', 'win32' or 'posix', None when
            the toolkit layout is not recognized
    """
    toolkit = root / 'toolkit'
    lib = toolkit / 'Lib'
    if (lib / 'os.py').exists():
        machine = read_pe_machine(toolkit / 'python.exe')
        return PE_PLATFORMS.get(machine)
    for path in iter_folders(toolkit / 'lib', recursive=False):
        path = PathStr.new(path)
        if path.name.startswith('python') and (path / 'os.py').exists():
            return 'posix'
    return None


def cleanup_python_launchers(root: PathStr, site_packages: PathStr):
    """
    Remove the Windows launchers of the other platforms from pip and setuptools

    Only the known launcher file names of pip's distlib and setuptools are
    considered, other files in the same folders are not touched. A Windows
    toolkit keeps the launchers of its interpreter, a POSIX toolkit reads no
    Windows launcher and keeps none. Nothing is removed when the toolkit
    platform can not be read.

    Args:
        root (PathStr): Path to the release folder
        site_packages (PathStr): Path to the toolkit site-packages folder
    """
    platform = find_toolkit_platform(root)
    if platform is None:
        print(f'Skip platform launcher cleanup, unknown toolkit platform: {root}')
        return
    keep_distlib = DISTLIB_LAUNCHERS.get(platform, frozenset())
    keep_setuptools = SETUPTOOLS_LAUNCHERS.get(platform, frozenset())
    print(f'Cleanup platform launchers ({platform}): {site_packages}')
    for folder, names, keep in (
        (site_packages / 'pip/_vendor/distlib', DISTLIB_LAUNCHER_NAMES, keep_distlib),
        (site_packages / 'distlib', DISTLIB_LAUNCHER_NAMES, keep_distlib),
        (site_packages / 'setuptools', SETUPTOOLS_LAUNCHER_NAMES, keep_setuptools),
    ):
        for name in sorted(names - keep):
            rm(folder / name)
