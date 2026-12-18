import cv2
import numpy as np
import pytest

from alasio.base.image.draw import image_resize, image_resize_maxpx
from alasio.base.image.imfile import ImageNotSupported

pytestmark = [
    pytest.mark.parallel,
]

CHANNELS = [
    pytest.param(1, id='grayscale'),
    pytest.param(3, id='rgb'),
    pytest.param(4, id='rgba'),
]


def make_image(height, width, channel, color=0):
    """
    Create a solid uint8 test image.

    Args:
        height (int): Image height
        width (int): Image width
        channel (int): 1 for grayscale, otherwise the channel count
        color (int | tuple): Fill color, a scalar or a tuple of channel values

    Returns:
        np.ndarray: Solid uint8 image
    """
    shape = (height, width) if channel == 1 else (height, width, channel)
    return np.full(shape, color, dtype=np.uint8)


def make_block_image(height, width, block=2):
    """
    Create an image where every block x block square has a single value.

    Nearest-neighbor downscaling by `block` samples one pixel of every square,
    no matter which pixel the opencv backend picks, so the result is stable
    across platforms while still differing from bilinear averaging.

    Args:
        height (int): Image height
        width (int): Image width
        block (int): Side length of the constant squares

    Returns:
        np.ndarray: uint8 image
    """
    cells_y = (height + block - 1) // block
    cells_x = (width + block - 1) // block
    cells = (np.arange(cells_y * cells_x) % 256).astype(np.uint8)
    cells = cells.reshape(cells_y, cells_x)
    image = np.repeat(np.repeat(cells, block, axis=0), block, axis=1)
    return image[:height, :width]


def make_rgba_pattern(height, width):
    """
    Make a deterministic RGBA image with opaque, semi-transparent and
    transparent regions and non-zero hidden RGB in the transparent pixels.

    Args:
        height (int): Image height
        width (int): Image width

    Returns:
        np.ndarray: RGBA image of shape (height, width, 4), dtype uint8
    """
    rng = np.random.default_rng(seed=height * 10007 + width)
    image = rng.integers(0, 256, (height, width, 4), dtype=np.uint8)
    alpha = np.empty((height, width), dtype=np.uint8)
    # Opaque block in the center, transparent border, alpha ramps between them
    alpha[:] = 0
    top, bottom = height // 4, height - height // 4
    left, right = width // 4, width - width // 4
    alpha[top:bottom, left:right] = 255
    alpha[height // 4, :] = 127
    alpha[:, width // 4] = np.linspace(0, 255, height, dtype=np.uint8)
    image[:, :, 3] = alpha
    return image


def resize_rgba_reference(image, size):
    """
    Resize an RGBA image with the original numpy implementation.

    This is the accuracy baseline of image_resize(pretty_rgba=True):
    premultiply with float32 numpy arithmetic, resize color and alpha with
    INTER_AREA, divide back and round to uint8.

    Args:
        image (np.ndarray): RGBA image of shape (height, width, 4), dtype uint8
        size (tuple[int, int]): Target size (width, height)

    Returns:
        np.ndarray: Resized RGBA image of shape (height, width, 4), dtype uint8
    """
    width, height = size
    alpha = image[:, :, 3].astype(np.float32) * np.float32(1.0 / 255.0)
    color = image[:, :, :3].astype(np.float32) * alpha[:, :, None]
    color = cv2.resize(color, (width, height), interpolation=cv2.INTER_AREA)
    alpha = cv2.resize(alpha, (width, height), interpolation=cv2.INTER_AREA)
    rgb = np.zeros((height, width, 3), dtype=np.float32)
    np.divide(color, alpha[:, :, None], out=rgb, where=alpha[:, :, None] > 0)
    out = np.empty((height, width, 4), dtype=np.uint8)
    out[:, :, :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(np.rint(alpha * np.float32(255.0)), 0, 255).astype(np.uint8)
    return out


# The reference is a float32 pipeline: premultiply, resize, divide and round.
# Two float32 pipelines computing the same quantity may round an intermediate
# differently (numpy against the OpenCV kernels, and the kernels of one machine
# build against another), which moves the final byte by one level for a value
# next to a rounding boundary. The comparison bounds the worst value and the
# average drift: a difference in the algorithm moves the mean far above the
# bound, a last-bit difference stays far below it.
MAX_DEVIATION = 1
MAX_MEAN_DEVIATION = 0.01


def assert_rgba_close(resized, reference):
    """
    Assert a resized RGBA image stays within the bounds of the reference.

    The difference is taken in a signed type: a uint8 subtraction wraps a
    negative difference to 255 and reports a one level drift as a full range
    error.

    Args:
        resized (np.ndarray): uint8 image returned by image_resize()
        reference (np.ndarray): uint8 image returned by resize_rgba_reference()

    Raises:
        AssertionError: If the shape or dtype differs, or the worst deviation
            or mean deviation exceeds its bound
    """
    assert resized.shape == reference.shape
    assert resized.dtype == np.uint8
    diff = np.abs(resized.astype(np.int16) - reference.astype(np.int16))
    worst = int(diff.max())
    assert worst <= MAX_DEVIATION, f'max deviation {worst} > {MAX_DEVIATION}'
    mean = float(diff.mean())
    assert mean <= MAX_MEAN_DEVIATION, f'mean deviation {mean} > {MAX_MEAN_DEVIATION}'


class TestImageResize:
    """Tests for image_resize()"""

    @pytest.mark.parametrize("channel", CHANNELS)
    def test_resize_upscale_nearest(self, channel):
        """Upscaling by 2 should repeat every pixel as a 2x2 block"""
        image = make_image(2, 2, channel)
        for value, (y, x) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1)), start=1):
            image[y, x] = value if channel == 1 else (value,) * channel
        result = image_resize(image, (4, 4))
        expected = np.repeat(np.repeat(image, 2, axis=0), 2, axis=1)
        assert result.shape == expected.shape
        assert result.dtype == np.uint8
        np.testing.assert_array_equal(result, expected)

    def test_resize_downscale_nearest(self):
        """Downscaling should pick the nearest pixel instead of averaging"""
        image = make_block_image(4, 4)
        result = image_resize(image, (2, 2))
        np.testing.assert_array_equal(result, image[::2, ::2])

    def test_resize_size_is_width_height(self):
        """The size argument is (width, height), like PIL.Image.resize()"""
        image = make_image(2, 4, 1)
        result = image_resize(image, (8, 4))
        assert result.shape == (4, 8)

    @pytest.mark.parametrize(
        "interpolation",
        [cv2.INTER_NEAREST, cv2.INTER_LINEAR, cv2.INTER_AREA, cv2.INTER_CUBIC],
        ids=["nearest", "linear", "area", "cubic"],
    )
    @pytest.mark.parametrize("channel", CHANNELS)
    def test_interpolation_argument(self, channel, interpolation):
        """Without pretty_rgba the call is a plain cv2.resize with the given interpolation"""
        pattern = make_rgba_pattern(32, 32)
        if channel == 4:
            image = pattern
        elif channel == 3:
            image = np.ascontiguousarray(pattern[:, :, :3])
        else:
            image = np.ascontiguousarray(pattern[:, :, 3])
        result = image_resize(image, (8, 12), interpolation=interpolation)
        expected = cv2.resize(image, (8, 12), interpolation=interpolation)
        np.testing.assert_array_equal(result, expected)

    def test_plain_rgba_does_not_premultiply(self):
        """With pretty_rgba=False an RGBA image is a plain cv2.resize, hidden RGB bleeds in"""
        image = np.array(
            [
                [[255, 0, 0, 255], [0, 255, 0, 0]],
                [[0, 0, 255, 0], [255, 255, 0, 0]],
            ],
            dtype=np.uint8,
        )
        result = image_resize(image, (1, 1), interpolation=cv2.INTER_AREA)
        expected = cv2.resize(image, (1, 1), interpolation=cv2.INTER_AREA)
        np.testing.assert_array_equal(result, expected)
        assert result[0, 0, 3] == 64
        # Plain INTER_AREA mixes the hidden green/blue into the color
        assert result[0, 0].tolist() != [255, 0, 0, 64]

    @pytest.mark.parametrize("channel", [1, 3], ids=["grayscale", "rgb"])
    def test_pretty_rgba_ignores_non_rgba(self, channel):
        """pretty_rgba=True on a non-RGBA image is still a plain cv2.resize"""
        image = make_image(16, 16, channel, color=100)
        result = image_resize(image, (8, 8), interpolation=cv2.INTER_AREA, pretty_rgba=True)
        np.testing.assert_array_equal(result, cv2.resize(image, (8, 8), interpolation=cv2.INTER_AREA))

    def test_pretty_rgba_premultiplies_alpha(self):
        """Transparent pixels do not bleed their hidden RGB into the edge color"""
        image = np.array(
            [
                [[255, 0, 0, 255], [0, 255, 0, 0]],
                [[0, 0, 255, 0], [255, 255, 0, 0]],
            ],
            dtype=np.uint8,
        )
        resized = image_resize(image, (1, 1), interpolation=cv2.INTER_AREA, pretty_rgba=True)
        assert resized.shape == (1, 1, 4)
        assert resized[0, 0].tolist() == [255, 0, 0, 64]

    def test_pretty_rgba_transparent_stays_transparent(self):
        """A fully transparent region stays zero after resizing"""
        image = np.zeros((4, 4, 4), dtype=np.uint8)
        image[:, :2, :3] = [255, 0, 0]
        image[:, :2, 3] = 255
        image[:, 2:, :3] = [0, 255, 0]
        resized = image_resize(image, (2, 2), interpolation=cv2.INTER_AREA, pretty_rgba=True)
        np.testing.assert_array_equal(resized[:, 0], [[255, 0, 0, 255], [255, 0, 0, 255]])
        assert np.all(resized[:, 1] == 0)

    @pytest.mark.parametrize(
        "size",
        [(1, 1), (1, 4), (4, 1), (2, 2)],
        ids=["single_pixel", "single_column", "single_row", "small"],
    )
    def test_pretty_rgba_all_transparent_no_inf(self, size):
        """An all transparent image stays zero without inf from the divide"""
        resized = image_resize(
            np.zeros((4, 4, 4), dtype=np.uint8), size, interpolation=cv2.INTER_AREA, pretty_rgba=True
        )
        width, height = size
        np.testing.assert_array_equal(resized, np.zeros((height, width, 4), dtype=np.uint8))

    def test_pretty_rgba_does_not_modify_input(self):
        """The input image is left untouched"""
        image = make_rgba_pattern(8, 8)
        original = image.copy()
        image_resize(image, (6, 5), interpolation=cv2.INTER_AREA, pretty_rgba=True)
        np.testing.assert_array_equal(image, original)

    def test_pretty_rgba_non_uint8_refused(self):
        """An RGBA image that is not uint8 is refused when pretty_rgba is enabled"""
        with pytest.raises(ImageNotSupported):
            image_resize(np.zeros((2, 2, 4), dtype=np.uint16), (1, 1), pretty_rgba=True)

    def test_plain_resize_accepts_non_uint8_rgba(self):
        """Without pretty_rgba any dtype goes straight to cv2.resize"""
        image = np.arange(2 * 2 * 4, dtype=np.uint16).reshape(2, 2, 4)
        result = image_resize(image, (1, 1))
        np.testing.assert_array_equal(result, cv2.resize(image, (1, 1), interpolation=cv2.INTER_NEAREST))

    @pytest.mark.parametrize(
        "size",
        [(16, 16), (18, 18), (20, 20), (24, 24), (32, 32), (36, 36), (40, 40), (48, 48), (64, 64), (128, 128)],
        ids=lambda size: f"{size[0]}x{size[1]}",
    )
    def test_pretty_rgba_matches_numpy_reference_pattern(self, size):
        """pretty_rgba stays within the bounds of the original numpy implementation"""
        image = make_rgba_pattern(128, 128)
        resized = image_resize(image, size, interpolation=cv2.INTER_AREA, pretty_rgba=True)
        assert_rgba_close(resized, resize_rgba_reference(image, size))

    @pytest.mark.parametrize(
        "shape, size",
        [
            ((64, 64, 4), (16, 16)),
            ((64, 48, 4), (13, 9)),
            ((33, 33, 4), (1, 1)),
            ((17, 23, 4), (5, 4)),
            ((32, 32, 4), (32, 32)),
        ],
        ids=["square", "rectangular", "single_pixel", "odd_sizes", "same_size"],
    )
    def test_pretty_rgba_matches_numpy_reference_random(self, shape, size):
        """Random RGBA images stay within the bounds of the original numpy implementation"""
        rng = np.random.default_rng(seed=sum(shape) + size[0])
        image = rng.integers(0, 256, shape, dtype=np.uint8)
        resized = image_resize(image, size, interpolation=cv2.INTER_AREA, pretty_rgba=True)
        assert_rgba_close(resized, resize_rgba_reference(image, size))

    @pytest.mark.parametrize(
        "size",
        [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256), (512, 512), (824, 824)],
        ids=lambda size: f"{size[0]}x{size[1]}",
    )
    def test_pretty_rgba_matches_numpy_reference_large(self, size):
        """A 1024x1024 origin stays within the bounds of the original numpy implementation at every icon size"""
        image = make_rgba_pattern(1024, 1024)
        resized = image_resize(image, size, interpolation=cv2.INTER_AREA, pretty_rgba=True)
        assert_rgba_close(resized, resize_rgba_reference(image, size))


class TestImageResizeMaxpx:
    """Tests for image_resize_maxpx()"""

    @pytest.mark.parametrize("channel", CHANNELS)
    def test_no_resize_returns_same_image(self, channel):
        """An image within the limit is returned unchanged, not copied"""
        image = make_image(10, 20, channel)
        assert image_resize_maxpx(image, 20) is image

    @pytest.mark.parametrize("shape, expected_shape", [
        ((10, 20), (5, 10)),
        ((20, 10), (10, 5)),
        ((20, 20), (10, 10)),
    ], ids=['width', 'height', 'square'])
    def test_resize_longer_edge(self, shape, expected_shape):
        """The longer edge should become maxpx and the shorter edge scaled"""
        image = make_block_image(*shape)
        result = image_resize_maxpx(image, 10)
        assert result.shape == expected_shape
        assert result.dtype == image.dtype
        # Every backend's nearest neighbor samples inside the same 2x2 block
        np.testing.assert_array_equal(result, image[::2, ::2])

    @pytest.mark.parametrize("shape, expected_shape", [
        ((1, 1000), (1, 100)),
        ((1000, 1), (100, 1)),
    ], ids=['wide', 'tall'])
    def test_extreme_aspect_ratio_keeps_one_pixel(self, shape, expected_shape):
        """Rounding the short edge must not produce a zero-sized image"""
        image = make_image(shape[0], shape[1], 1)
        result = image_resize_maxpx(image, 100)
        assert result.shape == expected_shape

    @pytest.mark.parametrize(
        "interpolation",
        [cv2.INTER_NEAREST, cv2.INTER_LINEAR, cv2.INTER_AREA, cv2.INTER_CUBIC],
        ids=["nearest", "linear", "area", "cubic"],
    )
    def test_interpolation_argument(self, interpolation):
        """The interpolation flag is passed through to image_resize"""
        image = make_rgba_pattern(20, 40)
        result = image_resize_maxpx(image, 10, interpolation=interpolation)
        expected = image_resize(image, (10, 5), interpolation=interpolation)
        np.testing.assert_array_equal(result, expected)
