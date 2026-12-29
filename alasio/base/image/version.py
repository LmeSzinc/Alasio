"""
OpenCV version capability flags shared by the image helpers.
"""
import cv2

from alasio.ext.version import InvalidVersion, Version


def _parse_opencv_version():
    """
    Parse the version of the imported opencv from cv2.__version__.

    Returns:
        tuple[int, ...]: Major, minor and patch version numbers, e.g. (4, 12, 0);
            (0, 0, 0) when the string is not a PEP 440 version
    """
    try:
        release = Version(cv2.__version__).release
    except InvalidVersion:
        return 0, 0, 0
    # the build number of the wheel (the fourth part of '4.12.0.88') is not a
    # capability threshold, only the release triple is kept
    release = release[:3]
    return release + (0,) * (3 - len(release))


OPENCV_VERSION = _parse_opencv_version()

# Whether the installed opencv can decode GIF / animated WebP through
# cv2.imdecode. The first supporting wheels are opencv-python-headless 4.12.0.88
# for GIF and 4.11.0.86 for animated WebP.
OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF = OPENCV_VERSION >= (4, 12, 0)
OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP = OPENCV_VERSION >= (4, 11, 0)
