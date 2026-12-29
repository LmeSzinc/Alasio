"""
Tests for alasio.base.image.version.
"""
import pytest

import alasio.base.image.version as version_module

pytestmark = [
    pytest.mark.parallel,
]


class TestParseOpencvVersion:
    """Tests for _parse_opencv_version()"""

    @pytest.mark.parametrize(
        'raw, expected',
        [
            ('4.13.0', (4, 13, 0)),
            ('4.5.4', (4, 5, 4)),
            ('4.10.0', (4, 10, 0)),
            ('4.12.0.88', (4, 12, 0)),
            ('4.12.0-dev', (4, 12, 0)),
            ('4.12.0rc1', (4, 12, 0)),
            ('4.12.0.dev1', (4, 12, 0)),
            ('5.1', (5, 1, 0)),
            ('', (0, 0, 0)),
            ('not-a-version', (0, 0, 0)),
        ],
        ids=[
            '4.13.0', '4.5.4', '4.10.0', 'four_parts', 'suffix', 'prerelease',
            'dev', 'short', 'empty', 'invalid',
        ],
    )
    def test_parse_opencv_version(self, monkeypatch, raw, expected):
        """The version string is parsed into a tuple of integers"""
        monkeypatch.setattr(version_module.cv2, '__version__', raw)
        assert version_module._parse_opencv_version() == expected


class TestOpencvImdecodeFlags:
    """Tests for the opencv imdecode capability flags"""

    def test_flags_match_opencv_version(self):
        """The capability flags match the version thresholds"""
        version = version_module.OPENCV_VERSION
        assert isinstance(version, tuple)
        assert version_module.OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF is (version >= (4, 12, 0))
        assert version_module.OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP is (version >= (4, 11, 0))
