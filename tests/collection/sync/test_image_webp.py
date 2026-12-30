"""
Tests for the WebP asset checks of alasio.collection.sync.image.

The `images_webp` folder holds the fixed WebP samples, generated once with
Pillow by `images_webp/generate.py`; `images` holds the samples of the other
formats used for the content that is not WebP at all. The tests read the
files from the real disk as bytes and never import Pillow.
"""
import numpy as np
import pytest

import alasio.collection.sync.image as image_module
from alasio.base.image.imfile import ImageBroken, image_decode
from alasio.collection.sync.image import validate_webp
from alasio.ext.path import PathStr

pytestmark = [
    pytest.mark.parallel,
]

# Folders of the Pillow generated image samples
IMAGE_DIR = PathStr.new(__file__).uppath().joinpath('images')
WEBP_DIR = PathStr.new(__file__).uppath().joinpath('images_webp')

IMAGE_W = 20
IMAGE_H = 12

# WebP samples that already are legal assets: one lossless frame in a
# container that covers the file exactly
VALID_SAMPLES = [
    'lossless.webp',
    'lossless_alpha.webp',
    'lossless_meta.webp',
    'unknown_chunk.webp',
    'vp8x_plain.webp',
]
# WebP samples the source inspection reads as a single frame with the given
# lossy flag while the asset check rejects them
INVALID_SINGLE_FRAME_SAMPLES = [
    ('lossy.webp', True),
    ('lossy_alpha.webp', True),
    ('vp8x_animation_flag.webp', False),
    ('double_vp8l.webp', False),
    ('bad_signature.webp', False),
    ('alph_lossless.webp', False),
]
# WebP samples the source inspection reads as a two frame animation
ANIMATED_SAMPLES = [
    ('animated_lossless.webp', False),
    ('animated_lossy.webp', True),
]
# WebP samples of a malformed container: the source inspection raises
# ImageBroken, the asset check reports False
BROKEN_SAMPLES = [
    ('trailing_byte.webp', 'Truncated WebP chunk header'),
    ('truncated_chunk.webp', 'Truncated WebP chunk'),
    ('empty_container.webp', 'WebP contains no image data'),
]
# Samples of the other formats, never a WebP asset
OTHER_FORMAT_SAMPLES = [
    'rgb.png',
    'rgb.jpg',
    'rgb.bmp',
    'rgb.tiff',
    'single.gif',
    'animated.gif',
    'empty.png',
    'not_image.bin',
    'truncated.png',
]


def read_sample(directory, name):
    """
    Read one image sample from a sample folder

    Args:
        directory (PathStr): Folder of the samples
        name (str): File name of the sample

    Returns:
        bytes: File content
    """
    with open(directory.joinpath(name), 'rb') as f:
        return f.read()


def make_image():
    """
    Build the pixel array the WebP samples were generated from

    Returns:
        np.ndarray: uint8 RGB image
    """
    base = np.arange(IMAGE_H * IMAGE_W, dtype=np.uint8).reshape(IMAGE_H, IMAGE_W)
    red = base
    green = (base + 37).astype(np.uint8)
    blue = (base + 73).astype(np.uint8)
    return np.stack((red, green, blue), axis=2)


class TestValidateWebp:
    """Tests for validate_webp() on the fixed samples"""

    @pytest.mark.parametrize('name', VALID_SAMPLES)
    def test_legal_asset(self, name):
        """A single lossless frame in a consistent container is a legal asset"""
        assert validate_webp(read_sample(WEBP_DIR, name)) is True

    @pytest.mark.parametrize(
        'name',
        [name for name, _ in INVALID_SINGLE_FRAME_SAMPLES],
        ids=[name for name, _ in INVALID_SINGLE_FRAME_SAMPLES],
    )
    def test_illegal_single_frame(self, name):
        """Lossy, alpha plane, doubled bitstream, bad signature and animation flag are illegal"""
        assert validate_webp(read_sample(WEBP_DIR, name)) is False

    @pytest.mark.parametrize('name', [name for name, _ in ANIMATED_SAMPLES])
    def test_animated(self, name):
        """An animated WebP is not a legal asset"""
        assert validate_webp(read_sample(WEBP_DIR, name)) is False

    @pytest.mark.parametrize('name, message', BROKEN_SAMPLES, ids=[name for name, _ in BROKEN_SAMPLES])
    def test_malformed_container(self, name, message):
        """A trailing byte, a truncated chunk and an empty container are illegal"""
        assert validate_webp(read_sample(WEBP_DIR, name)) is False

    @pytest.mark.parametrize('name', OTHER_FORMAT_SAMPLES)
    def test_other_format(self, name):
        """A PNG, JPEG, GIF, BMP or TIFF file is not a WebP asset"""
        assert validate_webp(read_sample(IMAGE_DIR, name)) is False


class TestSourceInspectionVersusAssetCheck:
    """The source inspection reads every WebP, the asset check is stricter"""

    @pytest.mark.parametrize('name', VALID_SAMPLES)
    def test_legal_asset_is_single_lossless_frame(self, name):
        """A legal asset is one lossless frame of the source inspection and decodes to the pixels"""
        data = read_sample(WEBP_DIR, name)
        assert image_module._inspect_image(data) == ('webp', 1, False, False)
        assert image_module._webp_info(data) == (1, False)
        image = image_decode(np.frombuffer(data, dtype=np.uint8))
        np.testing.assert_array_equal(image, make_image())

    @pytest.mark.parametrize(
        'name, lossy',
        INVALID_SINGLE_FRAME_SAMPLES,
        ids=[name for name, _ in INVALID_SINGLE_FRAME_SAMPLES],
    )
    def test_invalid_single_frame_is_read_as_one_frame(self, name, lossy):
        """The source inspection reads a single frame the asset check rejects"""
        data = read_sample(WEBP_DIR, name)
        assert image_module._inspect_image(data) == ('webp', 1, False, lossy)
        assert validate_webp(data) is False

    @pytest.mark.parametrize('name, lossy', ANIMATED_SAMPLES, ids=[name for name, _ in ANIMATED_SAMPLES])
    def test_animated_is_read_as_two_frames(self, name, lossy):
        """An animation is two frames for the source inspection and illegal for the asset check"""
        data = read_sample(WEBP_DIR, name)
        assert image_module._inspect_image(data) == ('webp', 2, False, lossy)
        assert validate_webp(data) is False

    @pytest.mark.parametrize('name, message', BROKEN_SAMPLES, ids=[name for name, _ in BROKEN_SAMPLES])
    def test_malformed_raises_for_the_source(self, name, message):
        """A malformed container raises ImageBroken for the source and is no asset"""
        data = read_sample(WEBP_DIR, name)
        with pytest.raises(ImageBroken, match=message):
            image_module._inspect_image(data)
        assert validate_webp(data) is False

    @pytest.mark.parametrize('name', [name for name, _ in ANIMATED_SAMPLES + INVALID_SINGLE_FRAME_SAMPLES])
    def test_asset_check_is_stricter_than_the_source(self, name):
        """Every WebP sample the source inspection reads is checked as an asset"""
        data = read_sample(WEBP_DIR, name)
        assert validate_webp(data) is False


# Samples whose asset problem carries a reason other than the container header
PROBLEM_SAMPLES = [
    ('lossy.webp', 'lossy VP8 bitstream'),
    ('lossy_alpha.webp', 'alpha plane of a lossy bitstream'),
    ('alph_lossless.webp', 'alpha plane of a lossy bitstream'),
    ('animated_lossless.webp', 'animation flag is set'),
    ('animated_lossy.webp', 'animation flag is set'),
    ('vp8x_animation_flag.webp', 'animation flag is set'),
    ('double_vp8l.webp', 'more than one image chunk'),
    ('bad_signature.webp', 'invalid VP8L bitstream signature'),
    ('trailing_byte.webp', 'the declared RIFF size does not cover the file'),
    ('truncated_chunk.webp', 'the declared RIFF size does not cover the file'),
    ('empty_container.webp', 'no VP8L bitstream'),
]


class TestWebpAssetProblem:
    """Tests for _webp_asset_problem(), the reason behind validate_webp() and the warning"""

    @pytest.mark.parametrize('name', VALID_SAMPLES)
    def test_legal_asset_has_no_problem(self, name):
        """A legal asset has no problem to report"""
        assert image_module._webp_asset_problem(read_sample(WEBP_DIR, name)) is None

    @pytest.mark.parametrize('name, reason', PROBLEM_SAMPLES, ids=[name for name, _ in PROBLEM_SAMPLES])
    def test_problem_reason(self, name, reason):
        """Every illegal sample reports the rule it violates"""
        assert image_module._webp_asset_problem(read_sample(WEBP_DIR, name)) == reason

    @pytest.mark.parametrize('name', OTHER_FORMAT_SAMPLES)
    def test_not_a_webp_container(self, name):
        """Content of another format is not a WebP container at all"""
        assert image_module._webp_asset_problem(read_sample(IMAGE_DIR, name)) == 'not a WebP container'
