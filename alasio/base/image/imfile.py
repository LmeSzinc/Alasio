import os

import cv2
import numpy as np

from alasio.base.image.version import OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF, OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP
from alasio.base.op import Area
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write

# Magic signatures of the formats whose cv2.imdecode support depends on the opencv version
GIF_SIGNATURES = (b'GIF87a', b'GIF89a')


class ImageBroken(Exception):
    """
    Raised if image failed to decode/encode
    Raised if image is empty
    """
    pass


class ImageNotSupported(Exception):
    """
    Raised if we can't perform image calculation on this image
    """
    pass


class OpencvVersionTooLow(ImageNotSupported):
    """
    Raised if the installed opencv is too old to decode the image format
    """
    pass


def image_channel(image) -> int:
    """
    Args:
        image (np.ndarray):

    Returns:
        int: 1 for grayscale, 3 for RGB, 4 for RGBA
    """
    shape = image.shape
    if len(shape) == 2:
        return 1
    else:
        return shape[2]


def image_size(image):
    """
    Args:
        image (np.ndarray):

    Returns:
        tuple[int, int]: width, height
    """
    shape = image.shape
    return shape[1], shape[0]


def image_shape(image):
    """
    Args:
        image (np.ndarray):

    Returns:
        tuple[int, int, int]: width, height, channel.
            channel: 1 for grayscale, 3 for RGB, 4 for RGBA
    """
    shape = image.shape
    if len(shape) == 2:
        return shape[1], shape[0], 1
    else:
        return shape[1], shape[0], shape[2]


def image_copy(src):
    """
    Equivalent to image.copy()

    Time cost to copy a 1280*720*3 image (numpy 1.24.4, opencv 4.13.0):
        src.copy()                                  0.57ms
        np.empty_like + cv2.copyTo(src, None, dst)  0.65ms
    """
    return src.copy()


def crop(image, area, copy=True):
    """
    Crop image like pillow, when using opencv / numpy.
    Provides a black background if cropping outside of image.

    Args:
        image (np.ndarray):
        area:
        copy (bool):

    Returns:
        np.ndarray:

    Raises:
        ValueError: If the area has reversed coordinates
    """
    # map(round, area)
    box = Area.new(area)
    x1, y1, x2, y2 = box.x1, box.y1, box.x2, box.y2
    x1 = round(x1)
    y1 = round(y1)
    x2 = round(x2)
    y2 = round(y2)
    # Reversed coordinates would produce a negative crop size, pillow refuses them too
    if x2 < x1:
        raise ValueError(f'Invalid area, right is less than left: {area}')
    if y2 < y1:
        raise ValueError(f'Invalid area, lower is less than upper: {area}')
    # h, w = image.shape[:2]
    shape = image.shape
    h = shape[0]
    w = shape[1]
    # top, bottom, left, right
    # border = np.maximum((0 - y1, y2 - h, 0 - x1, x2 - w), 0)
    overflow = False
    if y1 >= 0:
        top = 0
        if y1 >= h:
            overflow = True
    else:
        top = -y1
    if y2 > h:
        bottom = y2 - h
    else:
        bottom = 0
        if y2 <= 0:
            overflow = True
    if x1 >= 0:
        left = 0
        if x1 >= w:
            overflow = True
    else:
        left = -x1
    if x2 > w:
        right = x2 - w
    else:
        right = 0
        if x2 <= 0:
            overflow = True
    # If overflowed, return empty image
    if overflow:
        if len(shape) == 2:
            size = (y2 - y1, x2 - x1)
        else:
            size = (y2 - y1, x2 - x1, shape[2])
        return np.zeros(size, dtype=image.dtype)
    # x1, y1, x2, y2 = np.maximum((x1, y1, x2, y2), 0)
    if x1 < 0:
        x1 = 0
    if y1 < 0:
        y1 = 0
    if x2 < 0:
        x2 = 0
    if y2 < 0:
        y2 = 0
    # crop image
    image = image[y1:y2, x1:x2]
    # if border
    if top or bottom or left or right:
        if len(shape) == 2:
            value = 0
        else:
            value = tuple(0 for _ in range(image.shape[2]))
        result = cv2.copyMakeBorder(image, top, bottom, left, right, borderType=cv2.BORDER_CONSTANT, value=value)
        if len(shape) == 3 and result.ndim == 2:
            # OpenCV drops the channel axis of a single channel image
            result = result[:, :, np.newaxis]
        return result
    elif copy:
        return image_copy(image)
    else:
        return image


def cvt_color_decode(image, area=None, keep_alpha=False):
    """
    Convert color from opencv to RGB or grayscale

    Args:
        image (np.ndarray):
        area (tuple):
        keep_alpha (bool): True to keep the alpha channel of a 4 channel
            image as RGBA instead of dropping it to RGB. Defaults to False.

    Returns:
        np.ndarray
    """
    channel = image_channel(image)
    if area:
        # If image get cropped, return image should be copied to re-order array,
        # making later usages faster
        if channel == 3:
            # RGB
            image = crop(image, area, copy=False)
            return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        elif channel == 1:
            # grayscale
            return crop(image, area, copy=True)
        elif channel == 4:
            # RGBA
            image = crop(image, area, copy=False)
            if keep_alpha:
                return cv2.cvtColor(image, cv2.COLOR_BGRA2RGBA)
            return cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
        else:
            raise ImageNotSupported(f'shape={image.shape}')
    else:
        if channel == 3:
            # RGB
            cv2.cvtColor(image, cv2.COLOR_BGR2RGB, dst=image)
            return image
        elif channel == 1:
            # grayscale
            return image
        elif channel == 4:
            # RGBA
            if keep_alpha:
                cv2.cvtColor(image, cv2.COLOR_BGRA2RGBA, dst=image)
                return image
            return cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
        else:
            raise ImageNotSupported(f'shape={image.shape}')


def _is_gif_bytes(data):
    """
    Check whether encoded image bytes hold a GIF file.

    Args:
        data (bytes): Encoded image content

    Returns:
        bool: True for a GIF file signature
    """
    return data.startswith(GIF_SIGNATURES)


def _is_gif(data):
    """
    Check whether encoded image array holds a GIF file.

    Args:
        data (np.ndarray): Encoded image content

    Returns:
        bool: True for a GIF file signature
    """
    return data[:6].tobytes() in GIF_SIGNATURES


def _webp_is_animated(data):
    """
    Check whether encoded image bytes hold an animated WebP file.

    Only extended WebP files have a VP8X chunk, whose flags byte carries the
    animation flag in bit 1 (0x02).

    Args:
        data (np.ndarray): Encoded image content

    Returns:
        bool: True for an animated WebP file
    """
    if len(data) < 21:
        return False
    if data[:4].tobytes() != b'RIFF' or data[8:12].tobytes() != b'WEBP':
        return False
    if data[12:16].tobytes() != b'VP8X':
        return False
    return bool(int(data[20]) & 0x02)


def _imdecode_error(data):
    """
    Build the error for a cv2.imdecode that returned no image.

    The decode is attempted before any version check: a file the installed
    opencv can decode never reaches this classification. If the bytes are a
    GIF or an animated WebP and the installed opencv predates the imgcodecs
    decoder of that format, the error reports the opencv version is too low;
    any other failure is a broken image.

    Args:
        data (np.ndarray): Encoded image content

    Returns:
        Exception: OpencvVersionTooLow for an old opencv, ImageBroken otherwise
    """
    if not OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF and _is_gif(data):
        return OpencvVersionTooLow(
            f'GIF decoding with cv2.imdecode requires opencv >= 4.12 '
            f'(opencv-python-headless>=4.12.0.88), current version is {cv2.__version__}'
        )
    if not OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP and _webp_is_animated(data):
        return OpencvVersionTooLow(
            f'Animated WebP decoding with cv2.imdecode requires opencv >= 4.11 '
            f'(opencv-python-headless>=4.11.0.86), current version is {cv2.__version__}'
        )
    return ImageBroken('Empty image after cv2.imdecode')


def image_decode(data, area=None, keep_alpha=False):
    """
    Args:
        data (np.ndarray): Encoded image content
        area (tuple): Crop area (x1, y1, x2, y2)
        keep_alpha (bool): True to keep the alpha channel of a 4 channel
            image as RGBA instead of dropping it to RGB. Defaults to False.

    Returns:
        np.ndarray:

    Raises:
        ImageBroken:
        ImageNotSupported:
        OpencvVersionTooLow:
    """
    # cv2.imdecode raises instead of returning None on an empty array
    if not data.size:
        raise ImageBroken('Empty image data')
    # Decode image, the opencv version is not checked beforehand
    image = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if image is None:
        raise _imdecode_error(data)
    shape = image.shape
    if not shape:
        raise ImageBroken('Empty image after cv2.imdecode')

    return cvt_color_decode(image, area=area, keep_alpha=keep_alpha)


def _gif_open_error(file):
    """
    Build the error of a gif that cv2.VideoCapture failed to open.

    VideoCapture answers isOpened() False both for a missing file and for a
    file that is not a decodable gif, so the disk is asked which one it is.
    The check runs on the failure path only, the normal path pays no io.

    Args:
        file (str): Gif file path

    Returns:
        Exception: FileNotFoundError for a path that is not there, an OSError
            keeping the errno of the disk for a path that cannot be read,
            ImageBroken otherwise
    """
    try:
        os.stat(file)
    except (FileNotFoundError, NotADirectoryError):
        # the path is not there, and a folder of the path that is a file
        return FileNotFoundError(f'No such GIF file: {file}')
    except OSError as e:
        # the path is there but the disk refuses to report it:
        # a permission, a path too long, a loop of links. The errno is kept,
        # so a caller can still tell a permission from another refusal
        return OSError(e.errno, f'Cannot read GIF file: {file}, {e.strerror}')
    return ImageBroken(f'Failed to decode GIF file: {file}')


def gif_load_fframe(file, area=None):
    """
    Load the first frame of a GIF image using pure opencv.

    Args:
        file (str):
        area (tuple):

    Returns:
        np.ndarray: First frame as numpy array in RGB format

    Raises:
        FileNotFoundError:
        OSError: If the file cannot be read
        ImageBroken:
    """
    cap = cv2.VideoCapture(file)
    if not cap.isOpened():
        raise _gif_open_error(file)

    try:
        ret, image = cap.read()
        if not ret:
            raise ImageBroken(f'Empty image after reading GIF: {file}')
        # note that VideoCapture always returns BGR/BGRA
        # if original image is in grayscale, you would get in RGB
    finally:
        cap.release()

    return cvt_color_decode(image, area=area)


def gif_load(file, area=None):
    """
    Load all frames of a GIF image using pure opencv.

    Args:
        file (str):
        area (tuple):

    Returns:
        list[np.ndarray]: List of frames as numpy array in RGB format

    Raises:
        FileNotFoundError:
        OSError: If the file cannot be read
        ImageBroken:
    """
    cap = cv2.VideoCapture(file)
    if not cap.isOpened():
        raise _gif_open_error(file)

    frames = []
    try:
        while 1:
            ret, image = cap.read()
            if not ret:
                break
            # note that VideoCapture always returns BGR/BGRA
            # if original image is in grayscale, you would get in RGB
            image = cvt_color_decode(image, area=area)
            frames.append(image)
    finally:
        cap.release()
    if not frames:
        raise ImageBroken(f'Empty image after reading GIF: {file}')

    return frames


def image_load(file, area=None, keep_alpha=False):
    """
    Load an image using pure opencv, dropping the alpha channel unless
    keep_alpha is True.
    On opencv 4 ~ 4.11, whose cv2.imdecode has no GIF decoder, a file with a
    .gif suffix is optimistically loaded with gif_load_fframe and only its
    first frame is read; the bytes are only read when that fails and the
    content is not a GIF. Other images are decoded with image_decode.

    Args:
        file (str):
        area (tuple):
        keep_alpha (bool): True to keep the alpha channel of a 4 channel
            image as RGBA instead of dropping it to RGB. Defaults to False.

    Returns:
        np.ndarray:

    Raises:
        FileNotFoundError:
        OSError: If the file cannot be read
        ImageBroken:
        ImageNotSupported:
        OpencvVersionTooLow: If the image is an animated WebP and the
            installed opencv is too old for cv2.imdecode to decode it
    """
    # opencv 4 ~ 4.11 has no GIF decoder in cv2.imdecode; assume a .gif suffix
    # is a GIF and read the first frame with cv2.VideoCapture directly, so the
    # file is not read twice
    if not OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF and file.lower().endswith('.gif'):
        try:
            return gif_load_fframe(file, area=area)
        except ImageBroken as e:
            gif_error = e

        # The suffix may not match the content: read the bytes to tell a real
        # GIF (keep the VideoCapture error) from another format
        content = atomic_read_bytes(file)
        if _is_gif_bytes(content):
            raise gif_error
        data = np.frombuffer(content, dtype=np.uint8)
        if not data.size:
            raise ImageBroken(f'Image with size=0: {file}')
        return image_decode(data, area=area, keep_alpha=keep_alpha)
    # cv2.imread can't handle non-ascii filepath and PIL.Image.open is slow
    # Here we read with numpy first
    # may raise FileNotFoundError
    content = atomic_read_bytes(file)
    data = np.frombuffer(content, dtype=np.uint8)
    if not data.size:
        raise ImageBroken(f'Image with size=0: {file}')
    return image_decode(data, area=area, keep_alpha=keep_alpha)


def cvt_color_encode(image):
    """
    Convert color from RGB or grayscale to opencv

    Args:
        data (np.ndarray):

    Returns:
        np.ndarray
    """
    channel = image_channel(image)
    if channel == 3:
        # RGB
        return cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    elif channel == 1:
        # grayscale, keep grayscale unchanged
        return image
    elif channel == 4:
        # RGBA
        return cv2.cvtColor(image, cv2.COLOR_RGBA2BGRA)
    else:
        raise ImageNotSupported(f'shape={image.shape}')


def image_encode(image, ext='png', encode=None):
    """
    Encode image
    Note that if you need bytes output, do "data.tobytes()"

    Args:
        image (np.ndarray):
        ext:
        encode (list): Extra encode options

    Returns:
        np.ndarray:
    """
    # Prepare encode params
    ext = ext.lower()
    if encode is None:
        if ext == 'png':
            # Best compression, 0~9
            encode = [cv2.IMWRITE_PNG_COMPRESSION, 9]
        elif ext == 'jpg' or ext == 'jpeg':
            # Best quality
            encode = [cv2.IMWRITE_JPEG_QUALITY, 100]
        elif ext.lower() == 'webp':
            # 0~100 is lossy, >100 is lossless
            encode = [cv2.IMWRITE_WEBP_QUALITY, 101]
        elif ext == 'tiff' or ext == 'tif':
            # LZW compression in TIFF
            encode = [cv2.IMWRITE_TIFF_COMPRESSION, 5]
        else:
            raise ImageNotSupported(f'Unsupported file extension "{ext}"')

    # Encode
    image = cvt_color_encode(image)
    ret, buf = cv2.imencode(f'.{ext}', image, encode)
    if not ret:
        raise ImageBroken('cv2.imencode failed')

    return buf


def image_save(file, image, encode=None, skip_same=False):
    """
    Save an image using pure opencv

    Args:
        file (str):
        image (np.ndarray):
        encode: (list): Encode params
        skip_same (bool):
            True to skip writing if existing content is the same as content to write.
            This would reduce disk write but add disk read

    Returns:
        bool: if write
    """
    _, _, ext = file.rpartition('.')
    data = image_encode(image, ext=ext, encode=encode).tobytes()
    if skip_same:
        try:
            old = atomic_read_bytes(file)
            if data == old:
                return False
        except FileNotFoundError:
            pass

    atomic_write(file, data)
    return True


def image_fixup(file, need_crop=False):
    """
    Save image using opencv again, making it smaller and shutting up libpng
    libpng warning: iCCP: known incorrect sRGB profile
    libpng warning: iCCP: cHRM chunk does not match sRGB
    libpng warning: sBIT: invalid
    The alpha channel is dropped, the image is saved as RGB or grayscale,
    which is what an asset of the framework is.
    A jpeg is never re-encoded, because every encode of a jpeg loses quality.

    Args:
        file (str):
        need_crop (bool): True to fixup cropped only and ignore full screenshots

    Returns:
        bool: If file changed
    """
    _, _, ext = file.rpartition('.')
    # Re-encoding a jpeg is lossy, every call would change the image again
    if ext.lower() in ('jpg', 'jpeg'):
        return False

    # image_load
    try:
        content = atomic_read_bytes(file)
    except FileNotFoundError:
        # File not exist, no need to fixup
        return False
    data = np.frombuffer(content, dtype=np.uint8)
    if not data.size:
        return False
    try:
        image = image_decode(data)
    except (ImageBroken, ImageNotSupported):
        # Ignore errors because broken or unsupported images don't need fixup
        return False

    if need_crop:
        from alasio.base.image.draw import get_bbox
        try:
            bbox = get_bbox(image)
        except ImageNotSupported:
            return False
        w, h = image_size(image)
        if bbox == (0, 0, w, h):
            return False

    # image_save
    try:
        data = image_encode(image, ext=ext)
    except (ImageBroken, ImageNotSupported):
        # Ignore errors because broken or unsupported images don't need fixup
        return False

    # Convert numpy array to bytes is slower than directly writing into file
    # but here we want to compare before and after
    new_content = data.tobytes()
    if content != new_content:
        atomic_write(file, new_content)
        return True
    else:
        # Same as before, no need to write
        return False


def image_fixup_any(path):
    """
    Fixup a file or a directory of files
    Note that this function should only be used in develop environment.

    Args:
        path (str): If path is a directory fixup .png files recursively,
            otherwise fixup this image only.

    Returns:
        int: Amount of fixed up images
    """
    # If path is a directory fixup .png files recursively
    if os.path.isdir(path):
        count = 0
        # Local import
        from alasio.ext.path.iter import iter_files

        # The extension of an image may be uppercase, as image_encode accepts
        files = (file for file in iter_files(path, recursive=True) if file.lower().endswith('.png'))
        for file in files:
            if image_fixup(file):
                count += 1
        return count
    # Fixup image directly
    if image_fixup(path):
        return 1
    else:
        return 0
