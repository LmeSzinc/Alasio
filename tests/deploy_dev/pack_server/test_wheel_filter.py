"""
Tests for WheelFilter: the Python version and system filter of the pack server.

A wheel is downloaded when at least one of its tags is accepted by one of the
configured Python versions and one of the configured systems. An empty list
leaves that dimension unrestricted.
"""
import pytest

from alasio.deploy.pip_download._wheel import Wheel
from alasio.deploy_dev.pack_server.wheel_filter import WheelFilter, supported_systems

pytestmark = [
    pytest.mark.parallel,
]


class TestSystems:
    """The accepted system names."""

    def test_supported(self):
        """The six systems are the forks of the compile markers."""
        assert supported_systems() == (
            'windows_x64', 'windows_arm64', 'linux_x64',
            'linux_arm64', 'darwin_x64', 'darwin_arm64',
        )


class TestWheelFilter:
    """The function that selects the wheels of a version."""

    @staticmethod
    def matches(filename, python=(), system=()):
        """Build the filter and check one wheel filename."""
        return WheelFilter(python, system).matches(Wheel(filename))

    def test_empty_filter_accepts_everything(self):
        """Both lists empty keeps the default of the pack server: every wheel."""
        wheel_filter = WheelFilter()
        assert wheel_filter.active is False
        for filename in [
            'demo-1.0-cp38-cp38-win_amd64.whl',
            'demo-1.0-cp39-cp39-manylinux_2_17_x86_64.whl',
            'demo-1.0-cp314-cp314t-macosx_11_0_arm64.whl',
            'demo-1.0-py2.py3-none-any.whl',
        ]:
            assert wheel_filter.matches(Wheel(filename)) is True

    def test_active(self):
        """One list with a value restricts the wheels."""
        assert WheelFilter(['cp38']).active is True
        assert WheelFilter(system=['windows_x64']).active is True
        assert WheelFilter(['cp38'], ['windows_x64']).active is True

    def test_duplicate_values_are_kept_once(self):
        """A repeated value does not change the filter."""
        wheel_filter = WheelFilter(['cp38', 'cp38'], ['windows_x64', 'windows_x64'])
        assert wheel_filter.python == ('cp38',)
        assert wheel_filter.system == ('windows_x64',)
        assert wheel_filter.matches(Wheel('demo-1.0-cp38-cp38-win_amd64.whl')) is True

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-win_amd64.whl', True),
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl', True),
        ('demo-1.0-cp39-cp39-win_amd64.whl', False),
        ('demo-1.0-cp38-abi3-win_amd64.whl', True),
        ('demo-1.0-cp37-abi3-win_amd64.whl', True),
        ('demo-1.0-cp39-abi3-win_amd64.whl', False),
        ('demo-1.0-py3-none-any.whl', True),
        ('demo-1.0-py2.py3-none-any.whl', True),
        ('demo-1.0-py2-none-any.whl', False),
    ])
    def test_python_cp38(self, filename, expected):
        """CPython 3.8 accepts its ABI, older stable ABI and pure python wheels."""
        assert self.matches(filename, python=['cp38']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-abi3-win_amd64.whl', True),
        ('demo-1.0-cp39-abi3-win_amd64.whl', True),
        ('demo-1.0-cp39-cp39-win_amd64.whl', True),
        ('demo-1.0-cp38-cp38-win_amd64.whl', False),
        ('demo-1.0-cp310-cp310-win_amd64.whl', False),
    ])
    def test_python_cp39_stable_abi(self, filename, expected):
        """CPython 3.9 installs the stable ABI wheels of the older versions."""
        assert self.matches(filename, python=['cp39']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp314-cp314t-win_amd64.whl', True),
        ('demo-1.0-cp314-cp314-win_amd64.whl', False),
        ('demo-1.0-cp313-cp313t-win_amd64.whl', False),
        ('demo-1.0-cp313-abi3t-win_amd64.whl', True),
        ('demo-1.0-cp315-abi3t-win_amd64.whl', False),
        ('demo-1.0-cp314-abi3-win_amd64.whl', False),
        ('demo-1.0-py3-none-any.whl', True),
    ])
    def test_python_cp314t(self, filename, expected):
        """A free-threaded version rejects the GIL builds and accepts abi3t."""
        assert self.matches(filename, python=['cp314t']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp314-cp314-win_amd64.whl', True),
        ('demo-1.0-cp314-cp314t-win_amd64.whl', False),
        ('demo-1.0-cp314-abi3-win_amd64.whl', True),
        ('demo-1.0-cp314-abi3t-win_amd64.whl', False),
    ])
    def test_python_cp314(self, filename, expected):
        """A GIL build rejects the free-threaded and abi3t wheels."""
        assert self.matches(filename, python=['cp314']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-win_amd64.whl', True),
        ('demo-1.0-cp314-cp314t-win_amd64.whl', True),
        ('demo-1.0-cp38-cp38-win_arm64.whl', False),
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl', False),
        ('demo-1.0-cp38-cp38-macosx_10_9_x86_64.whl', False),
        ('demo-1.0-py3-none-any.whl', True),
    ])
    def test_system_windows_x64(self, filename, expected):
        """Windows x64 accepts win_amd64 and the platform independent wheels."""
        assert self.matches(filename, system=['windows_x64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-win_arm64.whl', True),
        ('demo-1.0-cp38-cp38-win_amd64.whl', False),
    ])
    def test_system_windows_arm64(self, filename, expected):
        """Windows arm64 accepts win_arm64 only."""
        assert self.matches(filename, system=['windows_arm64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-manylinux2014_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-manylinux1_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-musllinux_1_2_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-manylinux_2_17_aarch64.whl', False),
        ('demo-1.0-cp38-cp38-win_amd64.whl', False),
        ('demo-1.0-py3-none-any.whl', True),
    ])
    def test_system_linux_x64(self, filename, expected):
        """Linux x64 accepts the manylinux chains and the musllinux tags."""
        assert self.matches(filename, system=['linux_x64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-manylinux_2_17_aarch64.whl', True),
        ('demo-1.0-cp38-cp38-musllinux_1_1_aarch64.whl', True),
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl', False),
    ])
    def test_system_linux_arm64(self, filename, expected):
        """Linux arm64 accepts the aarch64 tags only."""
        assert self.matches(filename, system=['linux_arm64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-macosx_10_9_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-macosx_15_0_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-macosx_11_0_universal2.whl', True),
        ('demo-1.0-cp38-cp38-macosx_11_0_arm64.whl', False),
        ('demo-1.0-cp38-cp38-win_amd64.whl', False),
    ])
    def test_system_darwin_x64(self, filename, expected):
        """macOS x64 accepts the x86_64 and universal2 tags of its releases."""
        assert self.matches(filename, system=['darwin_x64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-macosx_11_0_arm64.whl', True),
        ('demo-1.0-cp38-cp38-macosx_15_0_arm64.whl', True),
        ('demo-1.0-cp38-cp38-macosx_10_9_arm64.whl', False),
        ('demo-1.0-cp38-cp38-macosx_10_9_x86_64.whl', False),
    ])
    def test_system_darwin_arm64(self, filename, expected):
        """macOS arm64 accepts the arm64 tags from macOS 11 on."""
        assert self.matches(filename, system=['darwin_arm64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp314-cp314t-win_amd64.whl', True),
        ('demo-1.0-cp314-cp314t-manylinux_2_17_x86_64.whl', False),
        ('demo-1.0-cp314-cp314-win_amd64.whl', False),
        ('demo-1.0-py3-none-any.whl', True),
    ])
    def test_both_dimensions(self, filename, expected):
        """A wheel must satisfy the Python version and the system together."""
        assert self.matches(filename, python=['cp314t'], system=['windows_x64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38.cp39-cp38.cp39-win_amd64.whl', True),
        ('demo-1.0-cp310-cp310-win_amd64.whl', False),
    ])
    def test_compressed_tags(self, filename, expected):
        """A compressed tag set is accepted when one of its tags matches."""
        assert self.matches(filename, python=['cp38', 'cp39'], system=['windows_x64']) is expected

    @pytest.mark.parametrize('filename, expected', [
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.manylinux2014_x86_64.whl', True),
        ('demo-1.0-cp38-cp38-win_amd64.whl', False),
    ])
    def test_compressed_platforms(self, filename, expected):
        """A wheel with several platform tags matches the selected system."""
        assert self.matches(filename, system=['linux_x64']) is expected
