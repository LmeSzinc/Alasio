"""
Filter the wheels of a version by the Python versions and systems to publish.

The pack server publishes the wheels of the pins that are not pack
dependencies to a pip index that the clients install from. A compiled
distribution carries one wheel per Python version and platform, and the
release usually publishes far more than the clients of a repo install: the
config can name the Python versions and the systems the wheels are downloaded
for, so the rest of the index page is never
transferred:

    Wheel:
      Python: ['cp38', 'cp39', 'cp314', 'cp314t']
      System: ['windows_x64', 'linux_x64']

An empty list means no restriction on that dimension: a config with both lists
empty keeps the default of the pack server and downloads every wheel of the
version.

The Python versions are CPython tags from cp38 to cp315 and the free-threaded
builds cp313t to cp315t, validated by the WheelConfig model. A version accepts
the wheels of its interpreter and ABI, the stable ABI wheels of the older
versions (abi3, or abi3t for a free-threaded build) and the pure python wheels
(py3-none-any), by the tag rules of ``TargetPython``. A free-threaded version
does not accept the GIL builds.

The systems are the six forks of ``alasio.deploy_dev.compile.markers.Forks``
(windows_x64, windows_arm64, linux_x64, linux_arm64, darwin_x64 and
darwin_arm64), with the platform tags of each fork. A wheel whose platform tag
is ``any`` is installable on every system.

Usage:
    from alasio.deploy_dev.pack_server.wheel_filter import WheelFilter

    wheel_filter = WheelFilter(['cp38', 'cp314'], ['windows_x64'])
    wheel_filter.matches(wheel)
"""

from alasio.deploy.pip_download._compatibility_tags import _expand_allowed_platforms
from alasio.deploy.pip_download._target_python import TargetPython

__all__ = [
    'WheelFilter',
    'supported_systems',
]

# The one platform used to read the interpreter and ABI tags of a Python
# version: the platform dimension is checked by the systems of the filter (or
# not at all), so the tags only need to name each supported pair once
_PLATFORM_PROBE = 'probe_platform'


def supported_systems():
    """
    The names of the systems a wheel can be downloaded for.

    The names and the platform tags are the six forks of the compile, so the
    filter of the pack server and the lock of the same machines agree.

    Returns:
        tuple[str, ...]: The fork names, e.g. 'windows_x64'
    """
    from alasio.deploy_dev.compile.markers import Forks

    return tuple(fork.name for fork in Forks.forks)


def _version_info(tag):
    """
    The Python version info of one version tag.

    Args:
        tag (str): Python version tag, e.g. 'cp38' or 'cp314t'

    Returns:
        tuple[int, int]: The (major, minor) version, e.g. (3, 8)
    """
    suffix = tag[3:]
    if suffix.endswith('t'):
        suffix = suffix[:-1]
    return 3, int(suffix)


def _python_tag_pairs(tag):
    """
    The (interpreter, abi) pairs a Python version tag accepts.

    The stable ABI wheels of the older versions and the pure python wheels are
    in the pairs, see ``TargetPython``. The platform tag is not part of the
    pair, the systems of the filter decide that dimension.

    Args:
        tag (str): Python version tag, e.g. 'cp38' or 'cp314t'

    Returns:
        frozenset[tuple[str, str]]: The accepted (interpreter, abi) pairs
    """
    target = TargetPython(
        platforms=[_PLATFORM_PROBE],
        py_version_info=_version_info(tag),
        abis=[tag],
        implementation='cp',
    )
    return frozenset((item.interpreter, item.abi) for item in target.get_unsorted_tags())


def _system_platforms(systems):
    """
    The platform tags the given systems accept.

    Args:
        systems (tuple[str, ...]): System names, see supported_systems

    Returns:
        frozenset[str]: The platform tags of the systems
    """
    from alasio.deploy_dev.compile.markers import Forks

    platforms = []
    for fork in Forks.select(systems):
        platforms.extend(fork.platforms)
    return frozenset(_expand_allowed_platforms(platforms) or ())


class WheelFilter:
    """
    The Python versions and systems a downloaded wheel must be compatible with.

    An empty list of Python versions leaves the interpreter unrestricted, an
    empty list of systems leaves the platform unrestricted: both empty accepts
    every wheel of the version, the default of the pack server.
    """

    def __init__(self, python=(), system=()):
        """
        Args:
            python (Iterable[str]): Python version tags, e.g. ['cp38', 'cp314t'].
                An empty collection accepts every Python version
            system (Iterable[str]): System names, e.g. ['windows_x64']. An
                empty collection accepts every system
        """
        self.python = tuple(dict.fromkeys(python or ()))
        self.system = tuple(dict.fromkeys(system or ()))
        pairs = set()
        for tag in self.python:
            pairs.update(_python_tag_pairs(tag))
        # None means the dimension is unrestricted
        self._python_pairs = frozenset(pairs) if self.python else None
        self._platforms = _system_platforms(self.system) if self.system else None

    @property
    def active(self):
        """
        Whether the filter restricts the wheels at all.

        Returns:
            bool: False when both dimensions are unrestricted
        """
        return self._python_pairs is not None or self._platforms is not None

    def matches(self, wheel):
        """
        Whether a wheel is installable on one of the selected targets.

        A tag of the wheel must satisfy both dimensions: its interpreter and
        ABI must be accepted by one of the Python versions, and its platform
        must be accepted by one of the systems (``any`` is accepted by every
        system). A dimension without selected values is not checked.

        Args:
            wheel (Wheel): The parsed wheel of the index page

        Returns:
            bool: True when the wheel is downloaded
        """
        if not self.active:
            return True
        for tag in wheel.file_tags:
            if self._python_pairs is not None and (
                    tag.interpreter, tag.abi) not in self._python_pairs:
                continue
            if self._platforms is not None and tag.platform != 'any' \
                    and tag.platform not in self._platforms:
                continue
            return True
        return False
