"""
Tests for the hand written image parsers of alasio.collection.sync.image.

The image files in the `images` folder next to this module are generated once
with Pillow and read directly from the real disk here, without the in-memory
filesystem and without importing Pillow.
"""
import pytest

import alasio.collection.sync.image as image_module
from alasio.base.image.imfile import ImageBroken
from alasio.ext.path import PathStr

pytestmark = [
    pytest.mark.parallel,
]

# Folder of the Pillow generated image samples
IMAGE_DIR = PathStr.new(__file__).uppath().joinpath('images')


def image_bytes(name):
    """
    Read one image sample from the images folder

    Args:
        name (str): File name of the sample

    Returns:
        bytes: File content
    """
    with open(IMAGE_DIR.joinpath(name), 'rb') as f:
        return f.read()


class TestDetectImageFormat:
    """Tests for _detect_image_format()"""

    @pytest.mark.parametrize(
        'fixture, expected',
        [
            ('rgb.png', 'png'),
            ('rgb.jpg', 'jpeg'),
            ('rgb.bmp', 'bmp'),
            ('rgb.tiff', 'tiff'),
            ('rgb.webp', 'webp'),
            ('single.gif', 'gif'),
            ('not_image.bin', ''),
            ('truncated.png', 'png'),
            ('truncated.gif', 'gif'),
            ('mismatch_png_as_jpg.jpg', 'png'),
            ('mismatch_jpg_as_png.png', 'jpeg'),
            ('mismatch_webp_as_png.png', 'webp'),
            ('mismatch_gif_as_png.png', 'gif'),
            ('mismatch_bmp_as_png.png', 'bmp'),
        ],
        ids=[
            'png', 'jpeg', 'bmp', 'tiff', 'webp', 'gif', 'unknown', 'truncated_png', 'truncated_gif',
            'png_as_jpg', 'jpeg_as_png', 'webp_as_png', 'gif_as_png', 'bmp_as_png',
        ],
    )
    def test_detect_image_format(self, fixture, expected):
        """The format comes from the magic bytes, not from the file suffix"""
        assert image_module._detect_image_format(image_bytes(fixture)) == expected


class TestPngIsIndexed:
    """Tests for _png_is_indexed()"""

    @pytest.mark.parametrize(
        'fixture, expected',
        [
            ('rgb.png', False),
            ('rgba.png', False),
            ('gray.png', False),
            ('palette.png', True),
        ],
        ids=['rgb', 'rgba', 'gray', 'palette'],
    )
    def test_png_is_indexed(self, fixture, expected):
        """A PNG is indexed when the IHDR color type is 3"""
        assert image_module._png_is_indexed(image_bytes(fixture)) is expected

    def test_truncated_png(self):
        """A truncated PNG raises ImageBroken"""
        with pytest.raises(ImageBroken, match='Invalid PNG IHDR chunk'):
            image_module._png_is_indexed(image_bytes('truncated.png'))


class TestGifFrameCount:
    """Tests for _gif_frame_count()"""

    @pytest.mark.parametrize(
        'fixture, expected',
        [
            ('single.gif', 1),
            ('animated.gif', 2),
        ],
    )
    def test_gif_frame_count(self, fixture, expected):
        """The GIF block structure gives the number of image frames"""
        assert image_module._gif_frame_count(image_bytes(fixture)) == expected

    def test_truncated_gif(self):
        """A truncated GIF header raises ImageBroken"""
        with pytest.raises(ImageBroken, match='Truncated GIF header'):
            image_module._gif_frame_count(image_bytes('truncated.gif'))


class TestBmpIsIndexed:
    """Tests for _bmp_is_indexed()"""

    @pytest.mark.parametrize(
        'fixture, expected',
        [
            ('rgb.bmp', False),
            ('palette.bmp', True),
        ],
        ids=['rgb', 'palette'],
    )
    def test_bmp_is_indexed(self, fixture, expected):
        """A BMP is indexed when its bit depth is not above 8"""
        assert image_module._bmp_is_indexed(image_bytes(fixture)) is expected

    def test_truncated_bmp(self):
        """A truncated BMP header raises ImageBroken"""
        with pytest.raises(ImageBroken, match='Truncated BMP header'):
            image_module._bmp_is_indexed(image_bytes('truncated.bmp'))


class TestTiffIsIndexed:
    """Tests for _tiff_is_indexed()"""

    @pytest.mark.parametrize(
        'fixture, expected',
        [
            ('rgb.tiff', False),
            ('palette.tiff', True),
        ],
        ids=['rgb', 'palette'],
    )
    def test_tiff_is_indexed(self, fixture, expected):
        """A TIFF is indexed when PhotometricInterpretation is Palette (3)"""
        assert image_module._tiff_is_indexed(image_bytes(fixture)) is expected

    def test_truncated_tiff(self):
        """A truncated TIFF IFD raises ImageBroken"""
        with pytest.raises(ImageBroken, match='Truncated TIFF IFD entry'):
            image_module._tiff_is_indexed(image_bytes('truncated.tiff'))


class TestWebpInfo:
    """Tests for _webp_info()"""

    @pytest.mark.parametrize(
        'fixture, expected_frames, expected_lossy',
        [
            ('rgb.webp', 1, False),
            ('lossy.webp', 1, True),
            ('animated_lossless.webp', 2, False),
            ('animated_lossy.webp', 2, True),
            ('animated_mixed_first_lossless.webp', 2, False),
            ('animated_mixed_first_lossy.webp', 2, True),
            ('webp_with_junk.webp', 1, False),
        ],
        ids=[
            'lossless', 'lossy', 'animated_lossless', 'animated_lossy',
            'animated_first_lossless', 'animated_first_lossy', 'extra_chunk',
        ],
    )
    def test_webp_info(self, fixture, expected_frames, expected_lossy):
        """Only the first frame decides the lossy flag of a WebP"""
        frames, lossy = image_module._webp_info(image_bytes(fixture))
        assert frames == expected_frames
        assert lossy is expected_lossy

    @pytest.mark.parametrize(
        'fixture, message',
        [
            ('not_image.bin', 'Invalid WebP header'),
            ('truncated.gif', 'Invalid WebP header'),
            ('webp_empty.webp', 'WebP contains no image data'),
            ('webp_truncated_chunk_header.webp', 'Truncated WebP chunk header'),
            ('webp_truncated_chunk.webp', 'Truncated WebP chunk'),
            ('webp_truncated_frame.webp', 'Truncated WebP animation frame'),
            ('webp_frame_without_data.webp', 'WebP animation frame contains no image data'),
        ],
        ids=[
            'unknown', 'gif', 'empty', 'truncated_chunk_header', 'truncated_chunk',
            'truncated_frame', 'frame_without_image_data',
        ],
    )
    def test_webp_info_broken(self, fixture, message):
        """Malformed WebP containers raise ImageBroken"""
        with pytest.raises(ImageBroken, match=message):
            image_module._webp_info(image_bytes(fixture))


class TestInspectImage:
    """Tests for _inspect_image()"""

    @pytest.mark.parametrize(
        'fixture, expected_format, expected_frames, expected_indexed, expected_lossy',
        [
            ('rgb.png', 'png', 1, False, False),
            ('rgba.png', 'png', 1, False, False),
            ('gray.png', 'png', 1, False, False),
            ('palette.png', 'png', 1, True, False),
            ('rgb.jpg', 'jpeg', 1, False, True),
            ('rgb.bmp', 'bmp', 1, False, False),
            ('palette.bmp', 'bmp', 1, True, False),
            ('rgb.tiff', 'tiff', 1, False, False),
            ('palette.tiff', 'tiff', 1, True, False),
            ('rgb.webp', 'webp', 1, False, False),
            ('lossy.webp', 'webp', 1, False, True),
            ('animated_lossless.webp', 'webp', 2, False, False),
            ('animated_lossy.webp', 'webp', 2, False, True),
            ('animated_mixed_first_lossless.webp', 'webp', 2, False, False),
            ('animated_mixed_first_lossy.webp', 'webp', 2, False, True),
            ('single.gif', 'gif', 1, True, False),
            ('animated.gif', 'gif', 2, True, False),
            ('not_image.bin', '', 1, False, False),
            ('mismatch_png_as_jpg.jpg', 'png', 1, False, False),
            ('mismatch_jpg_as_png.png', 'jpeg', 1, False, True),
            ('mismatch_webp_as_png.png', 'webp', 1, False, False),
            ('mismatch_gif_as_png.png', 'gif', 1, True, False),
            ('mismatch_bmp_as_png.png', 'bmp', 1, False, False),
        ],
        ids=[
            'rgb_png', 'rgba_png', 'gray_png', 'palette_png', 'jpeg', 'rgb_bmp', 'palette_bmp',
            'rgb_tiff', 'palette_tiff', 'lossless_webp', 'lossy_webp', 'animated_lossless_webp',
            'animated_lossy_webp', 'animated_first_lossless_webp', 'animated_first_lossy_webp',
            'single_gif', 'animated_gif', 'unknown', 'png_as_jpg', 'jpeg_as_png', 'webp_as_png',
            'gif_as_png', 'bmp_as_png',
        ],
    )
    def test_inspect_image(
            self, fixture, expected_format, expected_frames, expected_indexed, expected_lossy
    ):
        """The inspector reports the actual content metadata, whatever the suffix says"""
        result = image_module._inspect_image(image_bytes(fixture))
        assert result == (expected_format, expected_frames, expected_indexed, expected_lossy)

    @pytest.mark.parametrize(
        'fixture',
        [
            'truncated.png',
            'truncated.gif',
            'truncated.bmp',
            'truncated.tiff',
            'webp_empty.webp',
            'webp_truncated_chunk_header.webp',
            'webp_truncated_chunk.webp',
            'webp_truncated_frame.webp',
            'webp_frame_without_data.webp',
        ],
    )
    def test_inspect_broken(self, fixture):
        """A malformed container raises ImageBroken"""
        with pytest.raises(ImageBroken):
            image_module._inspect_image(image_bytes(fixture))
