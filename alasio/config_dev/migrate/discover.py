import re

import msgspec as m

from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.path.calc import get_name, to_posix
from alasio.ext.path.iter import iter_files

# A version file of the config migration chain: `v1.py`, `v2.py`, ...
# The number starts at 1, because version 0 is the state with no migration, so
# it has no file. A leading zero is not a version number either. Any other file
# of the folder, `v0.py` and `v01.py` included, is not a version file.
RE_VERSION_FILE = re.compile(r'^v([1-9][0-9]*)\.py$')

# Folder of the version files, relative to the config folder of a mod or of the
# library: <config>/_migrate/v{N}.py. Both layouts name it the same way, and the
# runtime never builds the path: it reads the file of a version from
# migrate.index.json. The underscore keeps the folder out of the nav scan, which
# reads every other folder of the config folder as a nav.
MIGRATE_FOLDER = '_migrate'


class VersionStep(m.Struct):
    """
    One version file of the config migration chain.

    Attributes:
        version (int): Version this step migrates to, starting at 1
        file (str): Path of the version file
    """
    version: int
    file: str


def discover_versions(folder):
    """
    Discover the config migration chain of a folder by file name only.

    The version files are never imported nor read. Only `v{i}.py` is a version
    file, every other file of the folder is treated as if it were not there.
    The chain is validated here, in the generator, so a broken chain never
    ships; the runtime runs the versions of `migrate.index.json` in order.

    Args:
        folder (str): Folder holding the version files, usually
            `<mod>/module/config/_migrate`

    Returns:
        tuple[int, tuple[VersionStep, ...]]:
            target: Highest version, 0 when the folder is missing, is not a
                folder, or holds no version file
            steps: One step per version from 1 to target, ordered by version

    Raises:
        DefinitionError: A version is missing between 1 and the target
    """
    found = {}
    for file in iter_files(folder, ext='.py'):
        file = to_posix(file)
        match = RE_VERSION_FILE.match(get_name(file))
        if match is None:
            continue
        found[int(match[1])] = file

    if not found:
        return 0, ()

    target = max(found)
    missing = [version for version in range(1, target + 1) if version not in found]
    if missing:
        names = ', '.join(f'"v{version}.py"' for version in missing)
        raise DefinitionError(
            f'Config migration chain is broken: missing {names} for target version {target}',
            file=folder)
    steps = tuple(VersionStep(version, found[version]) for version in range(1, target + 1))
    return target, steps
