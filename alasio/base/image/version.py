"""
OpenCV version capability flags shared by the image helpers.
"""
import cv2


def _parse_opencv_version():
    """
    Parse the version of the imported opencv from cv2.__version__.

    Returns:
        tuple[int, ...]: Major, minor and patch version numbers, e.g. (4, 12, 0)
    """
    version = []
    for part in cv2.__version__.split('.'):
        digits = ''
        for char in part:
            if not char.isdigit():
                break
            digits += char
        version.append(int(digits) if digits else 0)
    while len(version) < 3:
        version.append(0)
    return tuple(version[:3])


OPENCV_VERSION = _parse_opencv_version()

# Whether the installed opencv can decode GIF / animated WebP through
# cv2.imdecode. The first supporting wheels are opencv-python-headless 4.12.0.88
# for GIF and 4.11.0.86 for animated WebP.
OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF = OPENCV_VERSION >= (4, 12, 0)
OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP = OPENCV_VERSION >= (4, 11, 0)
