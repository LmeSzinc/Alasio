"""
Windows ICO container assembly.
"""
import struct

import numpy as np

from alasio.base.image.imfile import cvt_color_encode
from alasio.codegen.icon.const import ICO_PNG_SIZE


def encode_bmp_frame(image):
    """
    Encode an RGBA image as a 32-bit BMP DIB frame of an ICO file.

    The DIB contains a 40-byte BITMAPINFOHEADER with doubled height (XOR bitmap
    and AND mask), a bottom-up BGRA XOR bitmap and a bottom-up 1-bit AND mask
    with rows padded to 4 bytes. Pixels with alpha below 128 have the AND bit
    set, pixels with alpha 0 have their RGB zeroed.

    Args:
        image (np.ndarray): Square RGBA image of shape (size, size, 4), dtype
            uint8, with size smaller than ICO_PNG_SIZE (256)

    Returns:
        bytes: BMP frame data, including the 40-byte header

    Raises:
        ValueError: If the image is not 8-bit square RGBA or is too large for
            a BMP frame
    """
    if image.ndim != 3 or image.shape[2] != 4:
        raise ValueError(f'Expected an RGBA image, got shape={image.shape}')
    if image.dtype != np.uint8:
        raise ValueError(f'Expected an 8-bit RGBA image, got dtype={image.dtype}')
    height, width = image.shape[:2]
    if width != height:
        raise ValueError(f'ICO frame must be square, got {width}x{height}')
    if width >= ICO_PNG_SIZE:
        raise ValueError(f'BMP frame is only used below {ICO_PNG_SIZE}x{ICO_PNG_SIZE}, got {width}x{height}')

    header = struct.pack(
        '<IiiHHIIiiII',
        40,  # biSize
        width,  # biWidth
        height * 2,  # biHeight, XOR bitmap + AND mask
        1,  # biPlanes
        32,  # biBitCount
        0,  # biCompression (BI_RGB)
        width * height * 4,  # biSizeImage, XOR bitmap only
        0,  # biXPelsPerMeter
        0,  # biYPelsPerMeter
        0,  # biClrUsed
        0,  # biClrImportant
    )

    bgra = cvt_color_encode(image)
    bgra[image[:, :, 3] == 0] = 0
    xor_bitmap = bgra[::-1].tobytes()

    row_bytes = ((width + 31) // 32) * 4
    padded = np.zeros((height, row_bytes * 8), dtype=np.uint8)
    padded[:, :width] = (image[:, :, 3] < 128).astype(np.uint8)
    and_mask = np.packbits(padded, axis=1, bitorder='big')[::-1].tobytes()

    return header + xor_bitmap + and_mask


def build_ico(frames):
    """
    Assemble an ICO file from frames.

    The directory is written in ascending frame size order, with the 256 size
    stored as 0 in the one-byte width/height fields.

    Args:
        frames (Iterable): Iterable of (size, frame_data) tuples. ``size`` is
            the square frame size in pixels (1..256), ``frame_data`` is the
            encoded BMP or PNG frame bytes.

    Returns:
        bytes: ICO file content

    Raises:
        ValueError: If the frame list is empty, a size is duplicated or out of
            range, or a frame payload is empty or not bytes
    """
    frame_list = list(frames)
    if not frame_list:
        raise ValueError('ICO needs at least one frame')

    seen = set()
    normalized = []
    for size, data in frame_list:
        if isinstance(size, bool) or not isinstance(size, int) or size < 1 or size > ICO_PNG_SIZE:
            raise ValueError(f'Invalid ICO frame size: {size!r}')
        if size in seen:
            raise ValueError(f'Duplicate ICO frame size: {size}')
        seen.add(size)
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError(f'ICO frame data must be bytes, got {type(data).__name__}')
        data = bytes(data)
        if not data:
            raise ValueError(f'ICO frame data is empty for size {size}')
        if len(data) > 0xFFFFFFFF:
            raise ValueError(f'ICO frame data is too large for size {size}')
        normalized.append((size, data))
    normalized.sort(key=lambda item: item[0])

    count = len(normalized)
    offset = 6 + 16 * count
    entries = []
    payloads = []
    for size, data in normalized:
        dimension = 0 if size == ICO_PNG_SIZE else size
        entries.append(struct.pack('<BBBBHHII', dimension, dimension, 0, 0, 1, 32, len(data), offset))
        payloads.append(data)
        offset += len(data)

    return struct.pack('<HHH', 0, 1, count) + b''.join(entries) + b''.join(payloads)
