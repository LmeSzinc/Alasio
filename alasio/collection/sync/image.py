"""
Collection image loading and WebP conversion.

The screenshots of a mod live under `<mod root>/collection`, a tree kept out of
the git history that a test binds by its relative path. This module provides
the file side of that tree: `CollectionImage` reads one absolute image file in
a single open, records its size and sha1, decodes it to an RGB numpy array, and
writes the image as a lossless WebP file next to the source.

The class is deliberately permissive on reading and strict on rewriting:
opencv decodes the supported formats (PNG, JPEG, WebP, BMP, TIFF, ...); a GIF
on opencv 4 ~ 4.11, whose cv2.imdecode has no GIF decoder, is read through the
opencv video reader, the same path image_load() takes, while animated WebP on
those versions raises `OpencvVersionTooLow`. `write()` refuses to flatten an
animated GIF/WebP, to convert an indexed/palette image or to re-encode a lossy
JPEG/WebP unless `force` is given. A file whose content is not any known image
encoding raises `ImageNotSupported`, or is deleted by `load(force=True)`.
Temporary files are written next to the target and moved into place atomically,
so an interrupted write leaves neither a half file nor a `.tmp` file behind.
"""
import os
import struct
from hashlib import sha1

import numpy as np

from alasio.base.image.imfile import (
    ImageBroken, ImageNotSupported, OpencvVersionTooLow, gif_load_fframe, image_decode, image_encode
)
from alasio.base.image.version import OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF
from alasio.collection.sync.error import (
    AnimatedGifError, AnimatedWebpError, ExtensionMismatchError, ImageNotLoadedError, IndexedColorError, LossyImageError
)
from alasio.ext.path.atomic import (
    atomic_read_bytes, atomic_remove, atomic_rename, atomic_replace_tmp, file_remove, file_write, to_tmp_file
)
from alasio.ext.path.calc import get_suffix

# File signatures of the formats whose metadata is inspected before decoding
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
GIF_SIGNATURES = (b'GIF87a', b'GIF89a')
TIFF_SIGNATURES = (b'II*\x00', b'MM\x00*')
JP2_SIGNATURE = b'\x00\x00\x00\x0cjP  \r\n\x87\n'
PNM_SIGNATURES = (b'P1', b'P2', b'P3', b'P4', b'P5', b'P6')
# GIF block introducers
GIF_EXTENSION = 0x21
GIF_IMAGE_DESCRIPTOR = 0x2C
GIF_TRAILER = 0x3B
# PNG IHDR color type of indexed-color images
PNG_COLOR_TYPE_INDEXED = 3
# TIFF tag PhotometricInterpretation and its palette value
TIFF_TAG_PHOTOMETRIC = 262
TIFF_PHOTOMETRIC_PALETTE = 3
# WebP RIFF chunk fourcc values and the animation frame header size
WEBP_VP8_CHUNK = b'VP8 '
WEBP_VP8L_CHUNK = b'VP8L'
WEBP_ANMF_CHUNK = b'ANMF'
WEBP_FRAME_HEADER_SIZE = 16
# Image file suffixes and the format their content must be
EXTENSION_FORMATS = {
    '.png': 'png',
    '.jpg': 'jpeg',
    '.jpeg': 'jpeg',
    '.gif': 'gif',
    '.bmp': 'bmp',
    '.tif': 'tiff',
    '.tiff': 'tiff',
    '.webp': 'webp',
}


def _detect_image_format(data):
    """
    Detect the image format from the magic bytes of the file content

    Args:
        data (bytes): Encoded image content

    Returns:
        str: Lowercase format name, or an empty string for an unknown format
    """
    if data.startswith(PNG_SIGNATURE):
        return 'png'
    if data[:6] in GIF_SIGNATURES:
        return 'gif'
    if data[:2] == b'BM':
        return 'bmp'
    if data[:4] in TIFF_SIGNATURES:
        return 'tiff'
    if data[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    if data[:2] in PNM_SIGNATURES:
        return 'pnm'
    if data.startswith(JP2_SIGNATURE):
        return 'jp2'
    return ''


def _png_is_indexed(data):
    """
    Check whether a PNG file uses indexed color (color type 3)

    Args:
        data (bytes): PNG file content

    Returns:
        bool: True for an indexed-color PNG

    Raises:
        ImageBroken: If the PNG IHDR chunk is missing or truncated
    """
    if len(data) < 26 or data[12:16] != b'IHDR' or data[8:12] != b'\x00\x00\x00\x0d':
        raise ImageBroken('Invalid PNG IHDR chunk')
    return data[25] == PNG_COLOR_TYPE_INDEXED


def _skip_gif_sub_blocks(data, pos):
    """
    Skip a sequence of GIF length-prefixed data sub-blocks

    Args:
        data (bytes): GIF file content
        pos (int): Offset of the first sub-block length byte

    Returns:
        int: Offset just after the zero-length terminator

    Raises:
        ImageBroken: If the sub-block sequence is truncated
    """
    length = len(data)
    while True:
        if pos >= length:
            raise ImageBroken('Truncated GIF data sub-block')
        size = data[pos]
        pos += 1
        if not size:
            return pos
        pos += size
        if pos > length:
            raise ImageBroken('Truncated GIF data sub-block')


def _gif_frame_count(data):
    """
    Count the image frames of a GIF file from its block structure

    Args:
        data (bytes): GIF file content

    Returns:
        int: Number of image descriptors (frames)

    Raises:
        ImageBroken: If the GIF structure is truncated or malformed
    """
    if len(data) < 13:
        raise ImageBroken('Truncated GIF header')
    packed = data[10]
    pos = 13
    if packed & 0x80:
        pos += 3 * (1 << ((packed & 0x07) + 1))
        if pos > len(data):
            raise ImageBroken('Truncated GIF global color table')

    length = len(data)
    frames = 0
    while pos < length:
        block = data[pos]
        pos += 1
        if block == GIF_TRAILER:
            return frames
        elif block == GIF_IMAGE_DESCRIPTOR:
            if pos + 9 > length:
                raise ImageBroken('Truncated GIF image descriptor')
            image_packed = data[pos + 8]
            pos += 9
            if image_packed & 0x80:
                pos += 3 * (1 << ((image_packed & 0x07) + 1))
                if pos > length:
                    raise ImageBroken('Truncated GIF local color table')
            if pos >= length:
                raise ImageBroken('Truncated GIF image data')
            # Skip the LZW minimum code size and the compressed sub-blocks
            pos = _skip_gif_sub_blocks(data, pos + 1)
            frames += 1
        elif block == GIF_EXTENSION:
            if pos >= length:
                raise ImageBroken('Truncated GIF extension')
            # Skip the extension label and its length-prefixed sub-blocks
            pos = _skip_gif_sub_blocks(data, pos + 1)
        else:
            raise ImageBroken(f'Invalid GIF block: 0x{block:02x}')
    return frames


def _bmp_is_indexed(data):
    """
    Check whether a BMP file uses an indexed color table

    Args:
        data (bytes): BMP file content

    Returns:
        bool: True for a 1/4/8-bit palette BMP

    Raises:
        ImageBroken: If the DIB header is truncated
    """
    if len(data) < 18:
        raise ImageBroken('Truncated BMP header')
    header_size = struct.unpack_from('<I', data, 14)[0]
    if header_size == 12:
        if len(data) < 26:
            raise ImageBroken('Truncated BMP core header')
        bit_count = struct.unpack_from('<H', data, 24)[0]
    elif header_size >= 40:
        if len(data) < 30:
            raise ImageBroken('Truncated BMP info header')
        bit_count = struct.unpack_from('<H', data, 28)[0]
    else:
        return False
    return 0 < bit_count <= 8


def _tiff_is_indexed(data):
    """
    Check whether the first IFD of a TIFF file declares a palette image

    Args:
        data (bytes): TIFF file content

    Returns:
        bool: True when PhotometricInterpretation is Palette (3)

    Raises:
        ImageBroken: If the TIFF header or IFD is truncated
    """
    if len(data) < 8:
        raise ImageBroken('Truncated TIFF header')
    endian = '<' if data[:2] == b'II' else '>'
    ifd_offset = struct.unpack_from(endian + 'I', data, 4)[0]
    if ifd_offset + 2 > len(data):
        raise ImageBroken('Truncated TIFF IFD')
    entry_count = struct.unpack_from(endian + 'H', data, ifd_offset)[0]
    pos = ifd_offset + 2
    for _ in range(entry_count):
        if pos + 12 > len(data):
            raise ImageBroken('Truncated TIFF IFD entry')
        tag, field_type, count = struct.unpack_from(endian + 'HHI', data, pos)
        if tag == TIFF_TAG_PHOTOMETRIC:
            if field_type == 3 and count:
                value = struct.unpack_from(endian + 'H', data, pos + 8)[0]
            elif field_type == 4 and count:
                value = struct.unpack_from(endian + 'I', data, pos + 8)[0]
            else:
                return False
            return value == TIFF_PHOTOMETRIC_PALETTE
        pos += 12
    return False


def _iter_webp_chunks(data, start, end):
    """
    Iterate the RIFF chunks of a WebP container

    Args:
        data (bytes): WebP file content
        start (int): Offset of the first chunk
        end (int): Offset just after the last chunk

    Yields:
        tuple[bytes, bytes]: FourCC and payload of each chunk

    Raises:
        ImageBroken: If a chunk header or payload is truncated
    """
    pos = start
    while pos < end:
        if pos + 8 > end:
            raise ImageBroken('Truncated WebP chunk header')
        fourcc = data[pos:pos + 4]
        size = struct.unpack_from('<I', data, pos + 4)[0]
        payload_start = pos + 8
        payload_end = payload_start + size
        if payload_end > end:
            raise ImageBroken('Truncated WebP chunk')
        yield fourcc, data[payload_start:payload_end]
        pos = payload_end
        if size & 1 and pos < end:
            pos += 1


def _webp_info(data):
    """
    Read the frame count and first-frame lossy flag of a WebP file

    A simple WebP file has one `VP8 ` (lossy) or `VP8L` (lossless) chunk; an
    extended file adds `VP8X`, metadata chunks and, for an animation, `ANIM`
    and `ANMF` frame chunks whose payload holds the frame bitstream chunks.
    Only the first frame is inspected for the lossy flag, because write()
    outputs that frame only.

    Args:
        data (bytes): WebP file content

    Returns:
        tuple[int, bool]: Number of frames and whether the first frame uses
            lossy VP8

    Raises:
        ImageBroken: If the RIFF container is malformed or holds no image data
    """
    if len(data) < 12 or data[:4] != b'RIFF' or data[8:12] != b'WEBP':
        raise ImageBroken('Invalid WebP header')
    frames = 0
    first_lossy = False
    first_frame_found = False
    for fourcc, payload in _iter_webp_chunks(data, 12, len(data)):
        if fourcc == WEBP_VP8_CHUNK:
            if frames == 0:
                frames = 1
            if not first_frame_found:
                first_lossy = True
                first_frame_found = True
        elif fourcc == WEBP_VP8L_CHUNK:
            if frames == 0:
                frames = 1
            if not first_frame_found:
                first_frame_found = True
        elif fourcc == WEBP_ANMF_CHUNK:
            if len(payload) < WEBP_FRAME_HEADER_SIZE:
                raise ImageBroken('Truncated WebP animation frame')
            frames += 1
            if frames == 1:
                frame_lossy = None
                for sub_fourcc, _ in _iter_webp_chunks(payload, WEBP_FRAME_HEADER_SIZE, len(payload)):
                    if sub_fourcc == WEBP_VP8_CHUNK:
                        frame_lossy = True
                        break
                    elif sub_fourcc == WEBP_VP8L_CHUNK:
                        frame_lossy = False
                        break
                if frame_lossy is None:
                    raise ImageBroken('WebP animation frame contains no image data')
                first_lossy = frame_lossy
                first_frame_found = True
    if not first_frame_found:
        raise ImageBroken('WebP contains no image data')
    return frames, first_lossy


def _inspect_image(data):
    """
    Read the format, frame count, color mode and lossy metadata of an image

    The color mode and lossy flags describe the first frame for multi-frame
    images, because write() outputs that frame only.

    Args:
        data (bytes): Encoded image content

    Returns:
        tuple[str, int, bool, bool]: Format name, frame count, indexed-color
            flag and lossy flag

    Raises:
        ImageBroken: If the image header structure is malformed
    """
    image_format = _detect_image_format(data)
    if image_format == 'gif':
        frames = _gif_frame_count(data)
        if frames < 1:
            raise ImageBroken('GIF contains no image frame')
        # GIF images are always indexed color / palette based
        return image_format, frames, True, False
    if image_format == 'png':
        return image_format, 1, _png_is_indexed(data), False
    if image_format == 'bmp':
        return image_format, 1, _bmp_is_indexed(data), False
    if image_format == 'tiff':
        return image_format, 1, _tiff_is_indexed(data), False
    if image_format == 'jpeg':
        # JPEG compression is inherently lossy
        return image_format, 1, False, True
    if image_format == 'webp':
        frames, lossy = _webp_info(data)
        return image_format, frames, False, lossy
    return image_format, 1, False, False


def _same_path(path_a, path_b):
    """
    Compare two normalized paths with the case rules of the platform

    Args:
        path_a (str): First path
        path_b (str): Second path

    Returns:
        bool: True when both paths name the same location
    """
    return os.path.normcase(str(path_a)) == os.path.normcase(str(path_b))


class CollectionImage:
    """
    One image file.

    Attributes:
        file (PathStr): Absolute path of the image file
        source_file (PathStr): Absolute path of the source image, same as `file`
            until write() renames a WebP source to the lowercase target name
        webp_file (PathStr): Absolute path of the WebP target, the source path
            with the lowercase `.webp` suffix
        webp_path (PathStr): Absolute path of the WebP target, same as `webp_file`
        image (np.ndarray): Decoded RGB image, None before load() or after release()
        size (int): Byte size of the loaded source file, None before load()
        sha1 (str): Lowercase hex SHA-1 of the loaded source file, None before load()
        webp_size (int): Byte size of the encoded WebP output, None before write()
        webp_sha1 (str): Lowercase hex SHA-1 of the encoded WebP output, None before write()
        image_format (str): Detected source format name, empty before load()
        frames (int): Number of frames in a GIF/WebP, 1 for other formats, 0 before load()
        indexed (bool): True when the first frame is indexed color / palette based
        lossy (bool): True when the first frame uses a lossy encoding (JPEG, lossy WebP)
    """

    def __init__(self, file):
        """
        Args:
            file (PathStr): Absolute path of the image file
        """
        self.file = file
        self.source_file = file
        # The target always carries the lowercase `.webp` suffix the manifest
        # records: a `.WEBP` source is renamed to the target name by write(), so
        # the name on the disk matches the row on a case-sensitive file system
        self.webp_file = file.with_suffix('.webp')
        self.webp_path = self.webp_file

        self.image = None
        self.size = None
        self.sha1 = None
        self.webp_size = None
        self.webp_sha1 = None
        self.image_format = ''
        self.frames = 0
        self.indexed = False
        self.lossy = False

    def __repr__(self):
        return f'{self.__class__.__name__}(file="{self.file}")'

    def load(self, force=False):
        """
        Read the source file once, compute its size and sha1, and decode it

        The source is read once for its size, sha1 digest and metadata, then
        decoded with image_decode(), which uses cv2.imdecode. A GIF on opencv
        4 ~ 4.11, whose cv2.imdecode has no GIF decoder, is loaded with
        gif_load_fframe(), the same path image_load() takes, while animated
        WebP on those versions raises OpencvVersionTooLow. The image keeps RGB
        channel order and drops an alpha channel, the convention of the image
        helpers of the framework. When the content is not any known image
        encoding, `force` deletes the source file instead of raising.

        Args:
            force (bool): True to delete the source file when its content is
                not any known image encoding. Defaults to False.

        Returns:
            np.ndarray | None: Decoded RGB (or grayscale) image, None when
                force=True deleted a file that is not a known image format

        Raises:
            FileNotFoundError: If the source file does not exist
            ImageNotSupported: If the content is not any known image encoding
                and force is False, or if the decoded channel count is unsupported
            ImageBroken: If the file is malformed or cannot be decoded
            OpencvVersionTooLow: If the source is an animated WebP and the
                installed opencv is older than 4.11
            ExtensionMismatchError: If the file suffix does not match the image content format
        """
        self.image = None
        self.size = None
        self.sha1 = None
        self.webp_size = None
        self.webp_sha1 = None
        self.image_format = ''
        self.frames = 0
        self.indexed = False
        self.lossy = False

        data = atomic_read_bytes(self.source_file)
        size = len(data)
        digest = sha1(data).hexdigest()

        try:
            image_format, frames, indexed, lossy = _inspect_image(data)
        except ImageBroken as e:
            raise ImageBroken(f'Invalid image "{self.file}": {e}') from None

        if not image_format:
            if force:
                atomic_remove(self.source_file)
                return None
            raise ImageNotSupported(f'Unknown image format: "{self.file}"')

        expected_format = EXTENSION_FORMATS.get(get_suffix(self.file).lower())
        if expected_format is not None and image_format != expected_format:
            raise ExtensionMismatchError(
                f'Image suffix does not match the content format, expected {expected_format}, '
                f'got {image_format or "unknown"}: "{self.file}"'
            )

        try:
            if image_format == 'gif' and not OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF:
                # opencv 4 ~ 4.11 has no GIF decoder in cv2.imdecode, use cv2.VideoCapture directly
                image = gif_load_fframe(self.source_file)
            else:
                image = image_decode(np.frombuffer(data, dtype=np.uint8))
        except OpencvVersionTooLow as e:
            raise OpencvVersionTooLow(f'Failed to decode "{self.file}": {e}') from None
        except (ImageBroken, ImageNotSupported) as e:
            raise type(e)(f'Failed to decode "{self.file}": {e}') from None

        self.image = image
        self.size = size
        self.sha1 = digest
        self.image_format = image_format
        self.frames = frames
        self.indexed = indexed
        self.lossy = lossy
        return image

    def write(self, skip_same=True, force=False):
        """
        Write the loaded image to the WebP target next to the source file

        The source is always encoded to a lossless WebP, even when the source
        itself is a WebP file, and the encoded bytes are compared with the
        target when `skip_same` is True. The target is read once to know
        whether it exists; the encoded WebP is written to a temporary file and
        moved into place with `atomic_replace_tmp`. A WebP source whose suffix
        is not lowercase is renamed to the target name before the target is
        read, see _rename_webp_source(). Without `force`, a multi-frame
        GIF/WebP, an indexed/palette image and a lossy JPEG/WebP
        are refused. On success the size and sha1 of the encoded WebP are
        recorded in `webp_size` and `webp_sha1`, so the caller does not need to
        read the target file back.

        Args:
            skip_same (bool): True to skip writing when the target already
                equals the encoded bytes. Defaults to True.
            force (bool): True to overwrite an existing target and to forcibly
                convert an animated GIF/WebP to its first frame, an
                indexed/palette image to RGB and a lossy JPEG/WebP to lossless
                WebP. Defaults to False.

        Returns:
            bool: True when the WebP file was written, False when skipped

        Raises:
            ImageNotLoadedError: If load() was not called or release() was called
            FileExistsError: If the target WebP exists, is not the loaded source
                file, and force is False
            AnimatedGifError: If the source is a multi-frame GIF and force is False
            AnimatedWebpError: If the source is an animated WebP and force is False
            IndexedColorError: If the source is indexed/palette and force is False
            LossyImageError: If the source is a lossy JPEG/WebP and force is False
        """
        if self.image is None:
            raise ImageNotLoadedError(f'Call load() before write() on "{self.file}"')

        if not force:
            if self.frames > 1:
                if self.image_format == 'webp':
                    raise AnimatedWebpError(
                        f'Animated WebP has {self.frames} frames, use force=True to write the first frame: "{self.file}"'
                    )
                raise AnimatedGifError(
                    f'Animated GIF has {self.frames} frames, use force=True to write the first frame: "{self.file}"'
                )
            if self.indexed:
                raise IndexedColorError(
                    f'Indexed/palette image is not allowed, use force=True to convert: "{self.file}"'
                )
            if self.lossy:
                raise LossyImageError(
                    f'Lossy {self.image_format} image is not allowed, use force=True to convert: "{self.file}"'
                )

        data = image_encode(self.image, ext='webp').tobytes()
        webp_size = len(data)
        webp_sha1 = sha1(data).hexdigest()
        self._rename_webp_source()

        try:
            existing = atomic_read_bytes(self.webp_path)
        except FileNotFoundError:
            target_exists = False
        else:
            target_exists = True
            if skip_same and existing == data:
                self.webp_size = webp_size
                self.webp_sha1 = webp_sha1
                return False

        same_file = _same_path(self.webp_path, self.source_file)
        if target_exists and not same_file and not force:
            raise FileExistsError(f'WebP target already exists and is not the loaded file: "{self.webp_file}"')

        tmp = to_tmp_file(self.webp_path)
        try:
            file_write(tmp, data)
            atomic_replace_tmp(tmp, self.webp_path)
        except BaseException:
            file_remove(tmp)
            raise
        self.webp_size = webp_size
        self.webp_sha1 = webp_sha1
        return True

    def _rename_webp_source(self):
        """
        Rename a WebP source whose suffix is not lowercase to the target name.

        The manifest records the lowercase `.webp` suffix only, so a source
        named `A.WEBP` is renamed to `A.webp`: on Windows the rename only
        changes the case of the name of the same file, on Linux and Mac it
        renames the file. The loaded image and its metadata stay valid, the
        source path is updated to the target.

        Raises:
            FileExistsError: If the target is another file of the folder, e.g. a
                `A.WEBP` and a `A.webp` next to each other on a case-sensitive
                file system
        """
        if self.source_file == self.webp_file:
            return
        if get_suffix(self.source_file).lower() != '.webp':
            return
        # The target is the same file on a case-insensitive file system, where
        # the folder lists the source name only; a case-sensitive file system
        # lists the target name as well when another file already holds it
        if self.webp_file.name in os.listdir(os.path.dirname(str(self.webp_path))):
            raise FileExistsError(
                f'WebP target already exists and is not the loaded file: "{self.webp_file}"'
            )
        atomic_rename(self.source_file, self.webp_path)
        self.source_file = self.webp_path

    def release(self):
        """
        Release the decoded image to save memory

        The size and sha1 of the source file stay available, so the object can
        still report the metadata of what was loaded without keeping the large
        numpy array.
        """
        self.image = None
