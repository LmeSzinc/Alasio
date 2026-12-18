"""
Tests of origin loading and the macOS application icon mask.
"""
import cv2
import numpy as np
import pytest

from alasio.base.image.imfile import image_encode
from alasio.codegen.icon.const import IconError
from alasio.codegen.icon.render import load_origin, render_mac_app_icon, squircle_mask
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]


def encode_image(image, ext='png'):
    """Encode an image array to bytes through the project image encoder."""
    return image_encode(image, ext=ext).tobytes()


def make_rgba(size=1024, color=(200, 100, 50, 255)):
    """Create a solid RGBA image."""
    image = np.empty((size, size, 4), dtype=np.uint8)
    image[:] = color
    return image


class TestLoadOrigin:
    def test_load_png_rgba(self, fs):
        image = make_rgba()
        image[:512, :, 3] = 128
        fs.create_file('/origin.png', contents=encode_image(image, 'png'))

        loaded = load_origin('/origin.png')

        assert loaded.shape == (1024, 1024, 4)
        assert loaded.dtype == np.uint8
        assert np.array_equal(loaded, image)

    def test_load_webp_rgba(self, fs):
        image = make_rgba()
        image[:512, :, 3] = 128
        fs.create_file('/origin.webp', contents=encode_image(image, 'webp'))

        loaded = load_origin('/origin.webp')

        assert loaded.shape == (1024, 1024, 4)
        assert loaded.dtype == np.uint8
        visible = image[:, :, 3] > 0
        assert np.array_equal(loaded[visible], image[visible])

    def test_load_rgb_adds_opaque_alpha(self, fs):
        image = np.full((1024, 1024, 3), (10, 20, 30), dtype=np.uint8)
        fs.create_file('/origin.png', contents=encode_image(image, 'png'))

        loaded = load_origin('/origin.png')

        assert loaded.shape == (1024, 1024, 4)
        assert np.array_equal(loaded[:, :, :3], image)
        assert np.all(loaded[:, :, 3] == 255)

    def test_load_non_ascii_path(self, fs):
        image = make_rgba()
        path = '/素材/图标.png'
        fs.create_file(path, contents=encode_image(image, 'png'))

        loaded = load_origin(path)

        assert loaded.shape == (1024, 1024, 4)
        assert np.array_equal(loaded, image)

    def test_load_rejects_grayscale(self, fs):
        image = np.full((1024, 1024), 128, dtype=np.uint8)
        fs.create_file('/gray.png', contents=encode_image(image, 'png'))

        with pytest.raises(IconError, match='grayscale'):
            load_origin('/gray.png')

    def test_load_rejects_16_bit(self, fs):
        image = np.full((1024, 1024), 65535, dtype=np.uint16)
        ok, buf = cv2.imencode('.png', image)
        assert ok
        fs.create_file('/depth16.png', contents=buf.tobytes())

        with pytest.raises(IconError, match='8-bit'):
            load_origin('/depth16.png')

    def test_load_rejects_non_square(self, fs):
        image = make_rgba(1024)
        image = np.ascontiguousarray(image[:, :1023])
        fs.create_file('/wide.png', contents=encode_image(image, 'png'))

        with pytest.raises(IconError, match='square'):
            load_origin('/wide.png')

    def test_load_rejects_small_image(self, fs):
        image = make_rgba(512)
        fs.create_file('/small.png', contents=encode_image(image, 'png'))

        with pytest.raises(IconError, match='at least 1024x1024'):
            load_origin('/small.png')

    def test_load_rejects_empty_file(self, fs):
        fs.create_file('/empty.webp', contents=b'')

        with pytest.raises(IconError, match='Failed to load origin image'):
            load_origin('/empty.webp')

    def test_load_rejects_invalid_bytes(self, fs):
        fs.create_file('/broken.webp', contents=b'not an image')

        with pytest.raises(IconError, match='Failed to load origin image'):
            load_origin('/broken.webp')

    def test_load_missing_file(self, fs):
        with pytest.raises(FileNotFoundError):
            load_origin('/missing.webp')


class TestSquircleMask:
    def test_mask_shape_symmetry_and_edges(self):
        size = 64
        mask = squircle_mask(size, size * 0.280, 2.6, 4)

        assert mask.shape == (size, size)
        assert mask.dtype == np.float32
        assert float(mask.min()) == 0.0
        assert float(mask.max()) == 1.0
        assert np.array_equal(mask, mask[::-1, :])
        assert np.array_equal(mask, mask[:, ::-1])
        assert np.array_equal(mask, mask.T)
        assert mask[0, 0] == 0.0
        assert mask[0, -1] == 0.0
        assert mask[-1, 0] == 0.0
        assert mask[-1, -1] == 0.0
        assert mask[size // 2, size // 2] == 1.0
        assert np.any((mask > 0.0) & (mask < 1.0))

    @pytest.mark.parametrize(
        'kwargs, message',
        [
            ({'size': 0, 'radius': 1}, 'size'),
            ({'size': 64, 'radius': 0}, 'radius'),
            ({'size': 64, 'radius': 1, 'exponent': 0}, 'exponent'),
            ({'size': 64, 'radius': 1, 'supersample': 0}, 'Supersample'),
        ],
    )
    def test_rejects_invalid_parameters(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            squircle_mask(**kwargs)


class TestMacAppIcon:
    def test_grid_margins_and_corners(self):
        origin = make_rgba(1024, (120, 60, 30, 255))

        out = render_mac_app_icon(origin)

        assert out.shape == (1024, 1024, 4)
        assert out.dtype == np.uint8
        for threshold in (8, 128):
            ys, xs = np.where(out[:, :, 3] > threshold)
            assert (int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())) == (100, 923, 100, 923)
        assert int(out[100, 100, 3]) == 0
        assert int(out[100, 512, 3]) == 255
        assert int(out[512, 512, 3]) == 255
        assert out[512, 512, :3].tolist() == [120, 60, 30]
        assert not np.any(out[:100, :, 3])
        assert not np.any(out[924:, :, 3])
        assert not np.any(out[:, :100, 3])
        assert not np.any(out[:, 924:, 3])

    def test_rejects_non_rgba_origin(self):
        origin = np.zeros((1024, 1024, 3), dtype=np.uint8)

        with pytest.raises(IconError, match='RGBA'):
            render_mac_app_icon(origin)

    def test_rejects_small_origin(self):
        origin = make_rgba(512)

        with pytest.raises(IconError, match='at least 824x824'):
            render_mac_app_icon(origin)
