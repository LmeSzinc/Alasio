"""
Tests for alasio.collection.sync.image.

The image samples live in the `images` folder next to this module, generated
once with Pillow and read here as bytes. The tests never import Pillow: they
copy the sample bytes into the in-memory filesystem and exercise CollectionImage
on them.
"""
import hashlib
import os
import struct

import numpy as np
import pytest

import alasio.collection.sync.image as image_module
from alasio.base.image.imfile import ImageBroken, ImageNotSupported, OpencvVersionTooLow, image_decode
from alasio.base.image.version import OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP
from alasio.collection.sync.error import (
    AnimatedImageError, AnimatedWebpError, ExtensionMismatchError, ImageNotLoadedError, IndexedColorError,
    LossyImageError
)
from alasio.collection.sync.image import CollectionImage
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, is_tmp_file
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

IMAGE_W = 20
IMAGE_H = 12

# Folder of the Pillow generated image samples
IMAGE_DIR = PathStr.new(__file__).uppath().joinpath('images')

FIXTURE_NAMES = (
    'rgb.png',
    'rgba.png',
    'gray.png',
    'rgb.jpg',
    'rgb.bmp',
    'rgb.tiff',
    'rgb.webp',
    'lossy.webp',
    'colors.png',
    'palette.png',
    'palette.bmp',
    'palette.tiff',
    'single.gif',
    'animated.gif',
    'animated_lossless.webp',
    'animated_lossy.webp',
    'animated_mixed_first_lossless.webp',
    'animated_mixed_first_lossy.webp',
    'webp_with_junk.webp',
    'mismatch_png_as_jpg.jpg',
    'mismatch_jpg_as_png.png',
    'mismatch_webp_as_png.png',
    'mismatch_gif_as_png.png',
    'mismatch_bmp_as_png.png',
    'empty.png',
    'not_image.bin',
    'truncated.gif',
    'truncated.png',
    'truncated.bmp',
    'truncated.tiff',
    'webp_empty.webp',
    'webp_truncated_chunk_header.webp',
    'webp_truncated_chunk.webp',
    'webp_truncated_frame.webp',
    'webp_frame_without_data.webp',
)


# Read the samples while the real disk is still the active filesystem
def read_fixture(name):
    """
    Read one sample image from the images folder at import time

    Args:
        name (str): File name of the sample

    Returns:
        bytes: File content
    """
    with open(IMAGE_DIR.joinpath(name), 'rb') as f:
        return f.read()


FIXTURES = {name: read_fixture(name) for name in FIXTURE_NAMES}

# 2x2 RGB image of the colors.png sample: red, green, blue, white
COLORS = np.array(
    [
        [[255, 0, 0], [0, 255, 0]],
        [[0, 0, 255], [255, 255, 255]],
    ],
    dtype=np.uint8,
)

ANIMATED_WEBP_FIXTURES = [
    ('animated_lossless.webp', False),
    ('animated_lossy.webp', True),
    ('animated_mixed_first_lossless.webp', False),
    ('animated_mixed_first_lossy.webp', True),
]
# Animated WebP fixtures need cv2.imdecode support, added in opencv 4.11
requires_animated_webp = pytest.mark.skipif(
    not OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP,
    reason='cv2.imdecode decodes animated WebP since opencv 4.11',
)
PALETTE_FIXTURES = [
    ('palette.png', 'png'),
    ('palette.bmp', 'bmp'),
    ('palette.tiff', 'tiff'),
]
MISMATCH_FIXTURES = [
    ('mismatch_png_as_jpg.jpg', 'expected jpeg, got png'),
    ('mismatch_jpg_as_png.png', 'expected png, got jpeg'),
    ('mismatch_webp_as_png.png', 'expected png, got webp'),
    ('mismatch_gif_as_png.png', 'expected png, got gif'),
    ('mismatch_bmp_as_png.png', 'expected png, got bmp'),
]
BROKEN_FIXTURES = [
    'truncated.gif',
    'truncated.png',
    'truncated.bmp',
    'truncated.tiff',
    'webp_empty.webp',
    'webp_truncated_chunk_header.webp',
    'webp_truncated_chunk.webp',
    'webp_truncated_frame.webp',
    'webp_frame_without_data.webp',
]


@pytest.fixture
def root(fs):
    """
    The collection folder of a test on the in-memory filesystem

    Returns:
        PathStr: Absolute path of the collection root
    """
    path = PathStr.new(fs.root_dir.path).joinpath('collection')
    fs.create_dir(path)
    return path


def make_image(channel=3):
    """
    Build the pixel array the gradient samples were generated from

    Args:
        channel (int): 1 for grayscale, 3 for RGB, 4 for RGBA

    Returns:
        np.ndarray: uint8 image
    """
    base = np.arange(IMAGE_H * IMAGE_W, dtype=np.uint8).reshape(IMAGE_H, IMAGE_W)
    if channel == 1:
        return base
    red = base
    green = (base + 37).astype(np.uint8)
    blue = (base + 73).astype(np.uint8)
    if channel == 3:
        return np.stack((red, green, blue), axis=2)
    elif channel == 4:
        alpha = np.full_like(base, 128)
        return np.stack((red, green, blue, alpha), axis=2)
    else:
        raise ValueError(f'Unsupported channel count: {channel}')


def webp_chunks(data):
    """
    List the top-level chunk fourcc values of a WebP file

    Args:
        data (bytes): WebP file content

    Returns:
        list[bytes]: FourCC of each chunk in file order
    """
    assert data[:4] == b'RIFF' and data[8:12] == b'WEBP'
    chunks = []
    pos = 12
    while pos < len(data):
        fourcc = data[pos:pos + 4]
        size = struct.unpack_from('<I', data, pos + 4)[0]
        assert pos + 8 + size <= len(data)
        chunks.append(fourcc)
        pos += 8 + size
        if size & 1 and pos < len(data):
            pos += 1
    assert pos == len(data)
    return chunks


def create_source(fs, root, rel_path, data):
    """
    Create a source image under the collection root

    Args:
        fs (FakeFilesystem): Fake filesystem fixture
        root (PathStr): Collection root
        rel_path (str): Relative path of the source image
        data (bytes): Encoded image content

    Returns:
        PathStr: Absolute path of the created file
    """
    path = root.joinpath(rel_path)
    fs.create_file(path, contents=data)
    return path


def decode_file(path):
    """
    Decode an image file from the in-memory filesystem

    Args:
        path (str): Absolute image path

    Returns:
        np.ndarray: RGB image
    """
    return image_decode(np.frombuffer(atomic_read_bytes(path), dtype=np.uint8))


def load_collection_image(fs, root, fixture, rel_path=None):
    """
    Copy a sample image under the collection root and load it

    Args:
        fs (FakeFilesystem): Fake filesystem fixture
        root (PathStr): Collection root
        fixture (str): Name of the sample in the images folder
        rel_path (str): Relative path to use, the sample name when None

    Returns:
        CollectionImage: The loaded image object
    """
    rel_path = PathStr(rel_path or fixture)
    source = create_source(fs, root, rel_path, FIXTURES[fixture])
    ci = CollectionImage(source)
    ci.load()
    return ci


class TestConstructor:
    """Tests for CollectionImage path resolution and initial state"""

    def test_default_state(self, root):
        """A new object exposes the source and WebP paths and has no loaded data"""
        file = root.joinpath('map/fleet_bar/a.png')
        ci = CollectionImage(file)
        assert ci.file is file
        assert ci.source_file == file
        assert ci.webp_file == root.joinpath('map/fleet_bar/a.webp')
        assert ci.webp_path == root.joinpath('map/fleet_bar/a.webp')
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.webp_size is None
        assert ci.webp_sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False

    @pytest.mark.parametrize(
        'rel_path, webp_rel_path',
        [
            ('a.png', 'a.webp'),
            ('dir/a.PNG', 'dir/a.webp'),
            ('dir/a.webp', 'dir/a.webp'),
            ('dir/a.WEBP', 'dir/a.webp'),
            ('dir/a.Webp', 'dir/a.webp'),
            ('dir/a', 'dir/a.webp'),
        ],
    )
    def test_webp_target_suffix(self, root, rel_path, webp_rel_path):
        """The WebP target always carries the lowercase suffix the manifest records"""
        file = root.joinpath(rel_path)
        ci = CollectionImage(file)
        assert ci.webp_file == root.joinpath(webp_rel_path)
        assert ci.webp_path == root.joinpath(webp_rel_path)
        assert ci.source_file == file
        if rel_path.endswith('.webp'):
            assert ci.webp_path == ci.source_file

    def test_repr(self, root):
        """The repr names the absolute file"""
        file = root.joinpath('a.png')
        ci = CollectionImage(file)
        assert repr(ci) == f'CollectionImage(file="{file}")'


class TestLoad:
    """Tests for CollectionImage.load()"""

    @pytest.mark.parametrize(
        'fixture, expected_format, expected_lossy, exact',
        [
            ('rgb.png', 'png', False, True),
            ('rgb.jpg', 'jpeg', True, False),
            ('rgb.bmp', 'bmp', False, True),
            ('rgb.tiff', 'tiff', False, True),
            ('rgb.webp', 'webp', False, True),
            ('lossy.webp', 'webp', True, False),
        ],
        ids=['png', 'jpeg', 'bmp', 'tiff', 'lossless_webp', 'lossy_webp'],
    )
    def test_load_supported_formats(self, fs, root, fixture, expected_format, expected_lossy, exact):
        """CollectionImage loads the image formats opencv supports"""
        image = make_image(3)
        data = FIXTURES[fixture]
        rel_path = f'map/fleet_bar/{fixture}'
        source_file = create_source(fs, root, rel_path, data)

        ci = CollectionImage(source_file)
        loaded = ci.load()

        assert isinstance(loaded, np.ndarray)
        assert loaded is ci.image
        assert loaded.shape == image.shape
        assert loaded.dtype == np.uint8
        assert ci.size == len(data)
        assert ci.sha1 == hashlib.sha1(data).hexdigest()
        assert ci.image_format == expected_format
        assert ci.frames == 1
        assert ci.indexed is False
        assert ci.lossy is expected_lossy
        assert ci.source_file == source_file
        if exact:
            np.testing.assert_array_equal(loaded, image)

    def test_load_returns_rgb_channel_order(self, fs, root):
        """A BGR encoded image is returned in RGB channel order"""
        create_source(fs, root, 'colors.png', FIXTURES['colors.png'])
        ci = CollectionImage(root.joinpath('colors.png'))
        np.testing.assert_array_equal(ci.load(), COLORS)

    def test_load_uppercase_extension(self, fs, root):
        """An uppercase file extension does not prevent loading"""
        source = create_source(fs, root, 'A.PNG', FIXTURES['rgb.png'])
        ci = CollectionImage(source)
        np.testing.assert_array_equal(ci.load(), make_image(3))
        assert ci.webp_file == source.with_suffix('.webp')

    @pytest.mark.parametrize(
        'rel_path, fixture, expected_format',
        [
            ('photo.jpeg', 'rgb.jpg', 'jpeg'),
            ('PHOTO.JPG', 'rgb.jpg', 'jpeg'),
            ('photo.tif', 'rgb.tiff', 'tiff'),
        ],
        ids=['jpeg', 'uppercase_jpg', 'tif'],
    )
    def test_load_extension_aliases(self, fs, root, rel_path, fixture, expected_format):
        """Known suffix aliases and uppercase suffixes match their content format"""
        source = create_source(fs, root, rel_path, FIXTURES[fixture])
        ci = CollectionImage(source)
        loaded = ci.load()
        assert loaded.shape == make_image(3).shape
        assert ci.image_format == expected_format
        assert ci.webp_file == source.with_suffix('.webp')

    def test_load_non_ascii_path(self, fs, root):
        """A non-ascii relative path is read from the filesystem, not passed to cv2"""
        data = FIXTURES['rgb.png']
        create_source(fs, root, '素材/图标.png', data)
        ci = CollectionImage(root.joinpath('素材/图标.png'))
        np.testing.assert_array_equal(ci.load(), make_image(3))
        assert ci.sha1 == hashlib.sha1(data).hexdigest()

    def test_load_grayscale_image(self, fs, root):
        """A grayscale image stays a two dimensional array and is not indexed"""
        image = make_image(1)
        create_source(fs, root, 'gray.png', FIXTURES['gray.png'])
        ci = CollectionImage(root.joinpath('gray.png'))
        loaded = ci.load()
        assert loaded.shape == image.shape
        np.testing.assert_array_equal(loaded, image)
        assert ci.indexed is False
        assert ci.image_format == 'png'
        assert ci.lossy is False

    def test_load_rgba_drops_alpha(self, fs, root):
        """A four channel source keeps its RGB channels and drops alpha"""
        image = make_image(4)
        create_source(fs, root, 'rgba.png', FIXTURES['rgba.png'])
        ci = CollectionImage(root.joinpath('rgba.png'))
        loaded = ci.load()
        assert loaded.shape == image[:, :, :3].shape
        np.testing.assert_array_equal(loaded, image[:, :, :3])
        assert ci.indexed is False

    @requires_animated_webp
    @pytest.mark.parametrize(
        'fixture, expected_lossy',
        ANIMATED_WEBP_FIXTURES,
        ids=['lossless', 'lossy', 'first_lossless', 'first_lossy'],
    )
    def test_load_animated_webp_metadata(self, fs, root, fixture, expected_lossy):
        """An animated WebP records its frame count and the lossy flag of its first frame"""
        ci = load_collection_image(fs, root, fixture)
        assert ci.image.shape == (10, 8, 3)
        assert ci.image_format == 'webp'
        assert ci.frames == 2
        assert ci.indexed is False
        assert ci.lossy is expected_lossy

    def test_load_gif_tries_imdecode_first(self, fs, root, monkeypatch):
        """A GIF is decoded with image_decode first when cv2.imdecode supports GIF"""
        expected = COLORS
        calls = []

        def fake_decode(data):
            calls.append('image_decode')
            return expected

        def fail_gif_load(path):
            raise AssertionError('gif_load_fframe must not be called when image_decode succeeds')

        monkeypatch.setattr(image_module, 'OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF', True)
        monkeypatch.setattr(image_module, 'image_decode', fake_decode)
        monkeypatch.setattr(image_module, 'gif_load_fframe', fail_gif_load)
        source = create_source(fs, root, 'single.gif', FIXTURES['single.gif'])
        ci = CollectionImage(source)
        loaded = ci.load()
        assert loaded is expected
        assert calls == ['image_decode']
        assert ci.frames == 1
        assert ci.indexed is True

    def test_load_gif_direct_load_on_old_opencv(self, fs, root, monkeypatch):
        """On opencv 4 ~ 4.11 a GIF uses gif_load_fframe directly without trying image_decode"""
        expected = COLORS

        def fail_decode(*args, **kwargs):
            raise AssertionError('image_decode must not be called for a GIF on old opencv')

        calls = []

        def fake_gif_load(path):
            calls.append(path)
            return expected

        monkeypatch.setattr(image_module, 'OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF', False)
        monkeypatch.setattr(image_module, 'image_decode', fail_decode)
        monkeypatch.setattr(image_module, 'gif_load_fframe', fake_gif_load)
        source = create_source(fs, root, 'single.gif', FIXTURES['single.gif'])
        ci = CollectionImage(source)
        loaded = ci.load()
        assert loaded is expected
        assert calls == [source]
        assert ci.image is expected
        assert ci.image_format == 'gif'
        assert ci.frames == 1
        assert ci.indexed is True
        assert ci.lossy is False

    def test_load_animated_webp_opencv_version_too_low(self, fs, root, monkeypatch):
        """An animated WebP whose cv2.imdecode fails on an old opencv is not treated as GIF"""

        def fail_decode(data):
            raise OpencvVersionTooLow('Animated WebP decoding requires opencv >= 4.11')

        monkeypatch.setattr(image_module, 'image_decode', fail_decode)
        create_source(fs, root, 'anim.webp', FIXTURES['animated_lossless.webp'])
        ci = CollectionImage(root.joinpath('anim.webp'))
        with pytest.raises(OpencvVersionTooLow, match='Failed to decode'):
            ci.load()
        assert ci.image is None
        assert ci.size is None

    @pytest.mark.skipif(
        OPENCV_IMDECODE_SUPPORT_ANIMATED_WEBP,
        reason='opencv supports animated WebP decoding with cv2.imdecode',
    )
    def test_load_animated_webp_requires_newer_opencv(self, fs, root):
        """On opencv < 4.11 loading an animated WebP raises OpencvVersionTooLow"""
        create_source(fs, root, 'anim.webp', FIXTURES['animated_lossless.webp'])
        ci = CollectionImage(root.joinpath('anim.webp'))
        with pytest.raises(OpencvVersionTooLow, match='Animated WebP'):
            ci.load()
        assert ci.image is None

    @pytest.mark.parametrize('fixture, expected_format', PALETTE_FIXTURES, ids=[ext for _, ext in PALETTE_FIXTURES])
    def test_load_palette_metadata(self, fs, root, fixture, expected_format):
        """PNG, BMP and TIFF palette images are marked as indexed color"""
        ci = load_collection_image(fs, root, fixture)
        assert ci.image.shape == (2, 2, 3)
        assert ci.image_format == expected_format
        assert ci.frames == 1
        assert ci.indexed is True
        assert ci.lossy is False

    @pytest.mark.parametrize('fixture, message', MISMATCH_FIXTURES, ids=[name for name, _ in MISMATCH_FIXTURES])
    def test_load_extension_mismatch(self, fs, root, fixture, message):
        """The suffix must match the content format of the image"""
        source = create_source(fs, root, fixture, FIXTURES[fixture])
        ci = CollectionImage(source)
        with pytest.raises(ExtensionMismatchError, match=message):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False

    def test_load_extension_mismatch_clears_stale_state(self, fs, root):
        """A mismatch on reload clears the previously loaded image and metadata"""
        source = create_source(fs, root, 'photo.jpg', FIXTURES['rgb.jpg'])
        ci = CollectionImage(source)
        ci.load()
        assert ci.lossy is True
        fs.remove(source)
        fs.create_file(source, contents=FIXTURES['rgb.png'])
        with pytest.raises(ExtensionMismatchError, match='expected jpeg, got png'):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False

    @pytest.mark.parametrize(
        'rel_path, fixture',
        [
            ('raw_image', 'rgb.png'),
            ('raw_image.dat', 'rgb.png'),
        ],
        ids=['no_extension', 'unknown_extension'],
    )
    def test_load_without_known_extension(self, fs, root, rel_path, fixture):
        """An image without a known image suffix is not rejected by the mismatch check"""
        source = create_source(fs, root, rel_path, FIXTURES[fixture])
        ci = CollectionImage(source)
        np.testing.assert_array_equal(ci.load(), make_image(3))
        assert ci.image_format == 'png'

    def test_load_reads_source_once(self, fs, root, monkeypatch):
        """The content, size and sha1 come from one atomic read of the source"""
        data = FIXTURES['rgb.png']
        source_file = create_source(fs, root, 'a.png', data)
        original = image_module.atomic_read_bytes
        calls = []

        def counting_read(path):
            calls.append(path)
            return original(path)

        monkeypatch.setattr(image_module, 'atomic_read_bytes', counting_read)
        ci = CollectionImage(root.joinpath('a.png'))
        ci.load()
        assert calls == [source_file]
        assert ci.size == len(data)
        assert ci.sha1 == hashlib.sha1(data).hexdigest()

    def test_load_missing_file(self, fs, root):
        """A missing source file raises FileNotFoundError"""
        ci = CollectionImage(root.joinpath('missing.png'))
        with pytest.raises(FileNotFoundError):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None

    @pytest.mark.parametrize('fixture', ['empty.png', 'not_image.bin'], ids=['empty', 'not_image'])
    def test_load_unknown_format(self, fs, root, fixture):
        """Content that is not any known image encoding raises ImageNotSupported"""
        source = create_source(fs, root, fixture, FIXTURES[fixture])
        ci = CollectionImage(source)
        with pytest.raises(ImageNotSupported, match='Unknown image format'):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False
        assert os.path.exists(ci.source_file)

    def test_load_unknown_format_with_image_suffix(self, fs, root):
        """Unknown content raises ImageNotSupported before the suffix check"""
        create_source(fs, root, 'fake.png', FIXTURES['not_image.bin'])
        ci = CollectionImage(root.joinpath('fake.png'))
        with pytest.raises(ImageNotSupported, match='Unknown image format'):
            ci.load()
        assert os.path.exists(ci.source_file)

    @pytest.mark.parametrize('fixture', ['empty.png', 'not_image.bin'], ids=['empty', 'not_image'])
    def test_load_unknown_format_force_deletes(self, fs, root, fixture):
        """force=True deletes a file whose content is not any known image encoding"""
        source = create_source(fs, root, fixture, FIXTURES[fixture])
        ci = CollectionImage(source)
        assert ci.load(force=True) is None
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False
        assert not os.path.exists(ci.source_file)
        assert os.listdir(root) == []

    def test_load_unknown_format_with_image_suffix_force_deletes(self, fs, root):
        """force=True deletes unknown content even with a known image suffix"""
        create_source(fs, root, 'fake.png', FIXTURES['not_image.bin'])
        ci = CollectionImage(root.joinpath('fake.png'))
        assert ci.load(force=True) is None
        assert not os.path.exists(ci.source_file)

    def test_load_unknown_format_force_keeps_other_files(self, fs, root):
        """Deleting an unknown file with force leaves the other files of the folder"""
        create_source(fs, root, 'rgb.png', FIXTURES['rgb.png'])
        create_source(fs, root, 'not_image.bin', FIXTURES['not_image.bin'])
        ci = CollectionImage(root.joinpath('not_image.bin'))
        assert ci.load(force=True) is None
        assert sorted(os.listdir(root)) == ['rgb.png']
        sibling = CollectionImage(root.joinpath('rgb.png'))
        np.testing.assert_array_equal(sibling.load(), make_image(3))

    def test_load_known_format_force_keeps_file(self, fs, root):
        """force=True leaves a known image file untouched"""
        create_source(fs, root, 'rgb.png', FIXTURES['rgb.png'])
        ci = CollectionImage(root.joinpath('rgb.png'))
        loaded = ci.load(force=True)
        np.testing.assert_array_equal(loaded, make_image(3))
        assert os.path.exists(ci.source_file)
        assert ci.size == len(FIXTURES['rgb.png'])
        assert ci.sha1 == hashlib.sha1(FIXTURES['rgb.png']).hexdigest()

    def test_load_extension_mismatch_force_still_raises(self, fs, root):
        """force=True does not delete a valid image whose suffix is wrong"""
        create_source(fs, root, 'photo.jpg', FIXTURES['rgb.png'])
        ci = CollectionImage(root.joinpath('photo.jpg'))
        with pytest.raises(ExtensionMismatchError, match='expected jpeg, got png'):
            ci.load(force=True)
        assert os.path.exists(ci.source_file)
        assert ci.image is None

    @pytest.mark.parametrize('fixture', BROKEN_FIXTURES, ids=[name.rpartition('.')[0] for name in BROKEN_FIXTURES])
    def test_load_broken_file(self, fs, root, fixture):
        """Malformed image content raises ImageBroken"""
        source = create_source(fs, root, fixture, FIXTURES[fixture])
        ci = CollectionImage(source)
        with pytest.raises(ImageBroken):
            ci.load()
        assert ci.image is None
        assert ci.size is None

    def test_load_broken_file_force_still_raises(self, fs, root):
        """force=True does not delete a known image with malformed content"""
        create_source(fs, root, 'truncated.png', FIXTURES['truncated.png'])
        ci = CollectionImage(root.joinpath('truncated.png'))
        with pytest.raises(ImageBroken):
            ci.load(force=True)
        assert os.path.exists(ci.source_file)
        assert ci.image is None

    def test_load_clears_stale_state_on_failure(self, fs, root):
        """A failed reload clears the previously loaded image and metadata"""
        source = create_source(fs, root, 'photo.jpg', FIXTURES['rgb.jpg'])
        ci = CollectionImage(source)
        ci.load()
        assert ci.image is not None
        assert ci.lossy is True
        fs.remove(source)
        fs.create_file(source, contents=FIXTURES['truncated.png'])
        with pytest.raises(ImageBroken):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False

    def test_load_unknown_format_clears_stale_state(self, fs, root):
        """An unknown format on reload clears the previously loaded image and metadata"""
        source = create_source(fs, root, 'photo.jpg', FIXTURES['rgb.jpg'])
        ci = CollectionImage(source)
        ci.load()
        assert ci.lossy is True
        fs.remove(source)
        fs.create_file(source, contents=FIXTURES['not_image.bin'])
        with pytest.raises(ImageNotSupported, match='Unknown image format'):
            ci.load()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None
        assert ci.image_format == ''
        assert ci.frames == 0
        assert ci.indexed is False
        assert ci.lossy is False


class TestRelease:
    """Tests for CollectionImage.release()"""

    def test_release_keeps_size_and_sha1(self, fs, root):
        """release() drops the numpy array and keeps the file metadata"""
        ci = load_collection_image(fs, root, 'rgb.png')
        size = ci.size
        digest = ci.sha1
        assert ci.image is not None

        ci.release()
        assert ci.image is None
        assert ci.size == size
        assert ci.sha1 == digest
        assert ci.image_format == 'png'

    def test_release_before_load_is_noop(self, root):
        """release() on a fresh object keeps it unloaded"""
        ci = CollectionImage(root.joinpath('a.png'))
        ci.release()
        assert ci.image is None
        assert ci.size is None
        assert ci.sha1 is None

    def test_reload_after_release(self, fs, root):
        """load() after release() decodes the source again"""
        data = FIXTURES['rgb.png']
        ci = load_collection_image(fs, root, 'rgb.png')
        ci.release()
        loaded = ci.load()
        assert loaded is ci.image
        np.testing.assert_array_equal(loaded, make_image(3))
        assert ci.size == len(data)
        assert ci.sha1 == hashlib.sha1(data).hexdigest()

    def test_write_before_load_raises(self, root):
        """write() without load() raises ImageNotLoadedError"""
        ci = CollectionImage(root.joinpath('a.png'))
        with pytest.raises(ImageNotLoadedError, match='Call load'):
            ci.write()

    def test_write_after_release_raises(self, fs, root):
        """write() after release() raises ImageNotLoadedError"""
        ci = load_collection_image(fs, root, 'rgb.png')
        ci.release()
        with pytest.raises(ImageNotLoadedError, match='Call load'):
            ci.write()
        assert not os.path.exists(ci.webp_path)


class TestWritePng:
    """Tests for writing a regular RGB PNG as WebP"""

    def test_write_png_to_webp(self, fs, root):
        """An RGB PNG is written as a lossless WebP next to the source"""
        data = FIXTURES['rgb.png']
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='map/a.png')

        assert ci.write() is True

        assert os.path.exists(ci.webp_path)
        assert atomic_read_bytes(ci.source_file) == data
        webp_data = atomic_read_bytes(ci.webp_path)
        assert ci.webp_size == len(webp_data)
        assert ci.webp_sha1 == hashlib.sha1(webp_data).hexdigest()
        assert webp_data[:4] == b'RIFF'
        assert atomic_read_bytes(ci.webp_path)[8:12] == b'WEBP'
        assert webp_chunks(atomic_read_bytes(ci.webp_path)) == [b'VP8L']
        np.testing.assert_array_equal(decode_file(ci.webp_path), make_image(3))
        assert ci.image is not None
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['a.png', 'a.webp']
        assert not any(is_tmp_file(name) for name in os.listdir(os.path.dirname(ci.webp_path)))

    def test_write_uses_atomic_replace_tmp(self, fs, root, monkeypatch):
        """A new WebP target is moved into place with atomic_replace_tmp"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        original = image_module.atomic_replace_tmp
        calls = []

        def tracking_replace(tmp, target):
            calls.append((str(tmp), str(target)))
            return original(tmp, target)

        monkeypatch.setattr(image_module, 'atomic_replace_tmp', tracking_replace)
        assert ci.write() is True
        assert len(calls) == 1
        assert calls[0][0].endswith('.tmp')
        assert calls[0][1] == ci.webp_path
        assert atomic_read_bytes(ci.webp_path)

    def test_write_skip_same_missing_target(self, fs, root):
        """skip_same=True still writes when the WebP target is missing"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        assert ci.write(skip_same=True) is True
        assert os.path.exists(ci.webp_path)

    def test_write_skip_same_identical_target(self, fs, root, monkeypatch):
        """skip_same=True skips the write when the target already has the bytes"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        assert ci.write() is True
        target_before = atomic_read_bytes(ci.webp_path)

        def fail(*args, **kwargs):
            raise AssertionError('the file should not be written')

        monkeypatch.setattr(image_module, 'file_write', fail)
        assert ci.write() is False
        assert atomic_read_bytes(ci.webp_path) == target_before
        assert ci.webp_size == len(target_before)
        assert ci.webp_sha1 == hashlib.sha1(target_before).hexdigest()

    def test_write_existing_different_target_conflict(self, fs, root):
        """An existing WebP of another image raises FileExistsError by default"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        other = FIXTURES['lossy.webp']
        create_source(fs, root, 'a.webp', other)

        with pytest.raises(FileExistsError, match='a.webp') as excinfo:
            ci.write()
        assert isinstance(excinfo.value, OSError)
        assert atomic_read_bytes(ci.webp_path) == other
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['a.png', 'a.webp']

    def test_write_keeps_valid_target_with_skip_same_false(self, fs, root):
        """A legal WebP target is kept even when skip_same is False"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        assert ci.write() is True
        target_before = atomic_read_bytes(ci.webp_path)
        assert image_module.validate_webp(target_before) is True

        ci2 = CollectionImage(root.joinpath('a.png'))
        ci2.load()
        assert ci2.write(skip_same=False) is False
        assert atomic_read_bytes(ci.webp_path) == target_before
        assert ci2.webp_size == len(target_before)
        assert ci2.webp_sha1 == hashlib.sha1(target_before).hexdigest()
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['a.png', 'a.webp']

    def test_write_keeps_legal_target_without_encoding(self, fs, root, monkeypatch):
        """A legal WebP target is neither overwritten nor encoded again"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        other = FIXTURES['rgb.webp']
        create_source(fs, root, 'a.webp', other)

        def fail_encode(*args, **kwargs):
            raise AssertionError('a legal WebP target must not be encoded again')

        monkeypatch.setattr(image_module, 'image_encode', fail_encode)
        assert ci.write(force=True) is False
        assert atomic_read_bytes(ci.webp_path) == other
        assert ci.webp_size == len(other)
        assert ci.webp_sha1 == hashlib.sha1(other).hexdigest()

    def test_write_force_overwrites_existing_target(self, fs, root):
        """force=True overwrites an existing WebP which is not a legal asset"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        other = FIXTURES['lossy.webp']
        create_source(fs, root, 'a.webp', other)

        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')
        target_after = atomic_read_bytes(ci.webp_path)
        assert target_after != other
        np.testing.assert_array_equal(decode_file(ci.webp_path), make_image(3))
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['a.png', 'a.webp']

    def test_write_existing_target_uses_atomic_replace_tmp(self, fs, root, monkeypatch):
        """Writing over an existing illegal target uses atomic_replace_tmp"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        create_source(fs, root, 'a.webp', FIXTURES['lossy.webp'])
        original_replace = image_module.atomic_replace_tmp
        replace_calls = []

        def tracking_replace(tmp, target):
            replace_calls.append((str(tmp), str(target)))
            return original_replace(tmp, target)

        monkeypatch.setattr(image_module, 'atomic_replace_tmp', tracking_replace)
        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')
        assert len(replace_calls) == 1
        assert replace_calls[0][1] == ci.webp_path

    def test_write_cleans_tmp_on_replace_failure(self, fs, root, monkeypatch):
        """A failed atomic_replace_tmp leaves no temporary file behind"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')

        def fail_replace(tmp, target):
            raise OSError('disk full')

        monkeypatch.setattr(image_module, 'atomic_replace_tmp', fail_replace)
        with pytest.raises(OSError, match='disk full'):
            ci.write()
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['a.png']
        assert not os.path.exists(ci.webp_path)

    def test_write_legal_webp_source_is_kept(self, fs, root, monkeypatch):
        """A WebP source that already is a legal asset keeps its bytes as they are"""
        # The unknown chunk does not make the file illegal
        data = FIXTURES['webp_with_junk.webp']
        ci = load_collection_image(fs, root, 'webp_with_junk.webp', rel_path='a.webp')
        assert ci.lossy is False
        assert ci.frames == 1
        assert ci.image is not None
        assert image_module.validate_webp(data) is True

        def fail_encode(*args, **kwargs):
            raise AssertionError('a legal WebP asset must not be encoded again')

        monkeypatch.setattr(image_module, 'image_encode', fail_encode)
        assert ci.write() is False
        assert ci.write(skip_same=False) is False
        assert ci.write(force=True) is False
        assert atomic_read_bytes(ci.source_file) == data
        assert ci.webp_size == len(data)
        assert ci.webp_sha1 == hashlib.sha1(data).hexdigest()
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['a.webp']

    def test_write_illegal_webp_source_is_rewritten(self, fs, root):
        """A WebP source which is not a legal asset is rewritten into a lossless WebP"""
        data = FIXTURES['lossy.webp']
        ci = load_collection_image(fs, root, 'lossy.webp', rel_path='a.webp')
        expected = ci.image.copy()
        assert image_module.validate_webp(data) is False

        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')

        rewritten = atomic_read_bytes(ci.source_file)
        assert rewritten != data
        assert webp_chunks(rewritten) == [b'VP8L']
        assert image_module.validate_webp(rewritten) is True
        np.testing.assert_array_equal(decode_file(ci.source_file), expected)
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['a.webp']

    def test_write_webp_with_extra_chunk_is_kept(self, fs, root):
        """A lossless WebP with an unknown chunk is a legal asset and is kept"""
        data = FIXTURES['webp_with_junk.webp']
        ci = load_collection_image(fs, root, 'webp_with_junk.webp', rel_path='junk.webp')
        assert image_module.validate_webp(data) is True

        assert ci.write() is False
        assert atomic_read_bytes(ci.source_file) == data
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['junk.webp']

    def test_write_grayscale_is_allowed(self, fs, root):
        """A grayscale PNG is not indexed color and writes without force"""
        ci = load_collection_image(fs, root, 'gray.png')
        assert ci.indexed is False
        assert ci.write() is True
        assert os.path.exists(ci.webp_path)
        assert decode_file(ci.webp_path).shape[:2] == (IMAGE_H, IMAGE_W)

    def test_write_rgba_drops_alpha(self, fs, root):
        """An RGBA PNG writes its RGB channels as a lossless WebP"""
        ci = load_collection_image(fs, root, 'rgba.png')
        assert ci.write() is True
        np.testing.assert_array_equal(decode_file(ci.webp_path), make_image(3))


class TestRenameWebpSource:
    """Tests for renaming a WebP source to the lowercase target name"""

    def test_write_renames_uppercase_legal_source(self, fs, root):
        """A `.WEBP` legal asset is renamed to the lowercase name, its bytes stay"""
        data = FIXTURES['rgb.webp']
        source = create_source(fs, root, 'map/A.WEBP', data)
        ci = CollectionImage(source)
        ci.load()

        assert ci.write() is False

        target = root.joinpath('map/A.webp')
        assert ci.webp_file == target
        assert ci.source_file == target
        assert sorted(os.listdir(os.path.dirname(str(target)))) == ['A.webp']
        assert atomic_read_bytes(target) == data
        assert ci.webp_size == len(data)
        assert ci.webp_sha1 == hashlib.sha1(data).hexdigest()

    def test_write_renames_uppercase_illegal_source_and_rewrites(self, fs, root):
        """A `.WEBP` source of illegal content is renamed, then written as lossless"""
        ci = load_collection_image(fs, root, 'lossy.webp', rel_path='map/A.WEBP')
        expected = ci.image.copy()

        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        target = root.joinpath('map/A.webp')
        assert capture.concat() == overwrite_warning(target, 'lossy VP8 bitstream')

        assert ci.source_file == target
        assert sorted(os.listdir(os.path.dirname(str(target)))) == ['A.webp']
        rewritten = atomic_read_bytes(target)
        assert webp_chunks(rewritten) == [b'VP8L']
        np.testing.assert_array_equal(decode_file(target), expected)

    def test_write_renames_when_bytes_are_equal(self, fs, root):
        """The source is renamed even when the write is skipped for equal bytes"""
        first = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        assert first.write() is True
        encoded = atomic_read_bytes(first.webp_path)
        source = create_source(fs, root, 'B.WEBP', encoded)
        ci = CollectionImage(source)
        ci.load()

        assert ci.write() is False

        assert ci.source_file == root.joinpath('B.webp')
        assert sorted(os.listdir(os.path.dirname(str(source)))) == ['B.webp', 'a.png', 'a.webp']
        assert atomic_read_bytes(root.joinpath('B.webp')) == encoded

    def test_write_uppercase_source_with_lowercase_target_conflict(self, fs, root):
        """A `.WEBP` source next to a `.webp` of another image raises FileExistsError"""
        data = FIXTURES['rgb.webp']
        source = create_source(fs, root, 'A.WEBP', data)
        other = FIXTURES['lossy.webp']
        create_source(fs, root, 'A.webp', other)
        ci = CollectionImage(source)
        ci.load()

        with pytest.raises(FileExistsError, match='A.webp'):
            ci.write()

        assert atomic_read_bytes(source) == data
        assert atomic_read_bytes(root.joinpath('A.webp')) == other
        assert sorted(os.listdir(os.path.dirname(str(source)))) == ['A.WEBP', 'A.webp']


class TestWriteLossy:
    """Tests for lossy JPEG and lossy WebP sources"""

    def test_write_jpeg_requires_force(self, fs, root):
        """A JPEG source raises LossyImageError without force"""
        data = FIXTURES['rgb.jpg']
        ci = load_collection_image(fs, root, 'rgb.jpg', rel_path='photo.jpg')
        assert ci.lossy is True
        with pytest.raises(LossyImageError, match='photo.jpg'):
            ci.write()
        assert not os.path.exists(ci.webp_path)
        assert atomic_read_bytes(ci.source_file) == data
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['photo.jpg']

    def test_write_jpeg_force_converts(self, fs, root):
        """force=True converts a JPEG to a lossless WebP"""
        ci = load_collection_image(fs, root, 'rgb.jpg', rel_path='photo.jpg')
        expected = ci.image.copy()
        assert ci.write(force=True) is True
        content = atomic_read_bytes(ci.webp_path)
        assert webp_chunks(content) == [b'VP8L']
        np.testing.assert_array_equal(decode_file(ci.webp_path), expected)
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == ['photo.jpg', 'photo.webp']

    def test_write_lossy_webp_requires_force(self, fs, root):
        """A lossy WebP source raises LossyImageError without force"""
        data = FIXTURES['lossy.webp']
        ci = load_collection_image(fs, root, 'lossy.webp', rel_path='photo.webp')
        assert ci.lossy is True
        assert webp_chunks(data) == [b'VP8 ']
        with pytest.raises(LossyImageError, match='photo.webp'):
            ci.write()
        assert atomic_read_bytes(ci.source_file) == data
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['photo.webp']

    def test_write_lossy_webp_force_converts_to_lossless(self, fs, root):
        """force=True re-encodes a lossy WebP into a lossless WebP in place"""
        data = FIXTURES['lossy.webp']
        ci = load_collection_image(fs, root, 'lossy.webp', rel_path='photo.webp')
        expected = ci.image.copy()
        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')
        content = atomic_read_bytes(ci.source_file)
        assert content != data
        assert webp_chunks(content) == [b'VP8L']
        np.testing.assert_array_equal(decode_file(ci.source_file), expected)
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['photo.webp']


@requires_animated_webp
class TestWriteWebpAnimated:
    """Tests for animated WebP frame extraction"""

    @pytest.mark.parametrize(
        'fixture, expected_lossy',
        ANIMATED_WEBP_FIXTURES,
        ids=['lossless', 'lossy', 'first_lossless', 'first_lossy'],
    )
    def test_animated_webp_requires_force(self, fs, root, fixture, expected_lossy):
        """An animated WebP raises AnimatedWebpError without force"""
        data = FIXTURES[fixture]
        ci = load_collection_image(fs, root, fixture, rel_path='anim.webp')
        assert ci.frames == 2
        assert ci.lossy is expected_lossy
        with pytest.raises(AnimatedWebpError, match='2 frames') as excinfo:
            ci.write()
        assert isinstance(excinfo.value, AnimatedImageError)
        assert atomic_read_bytes(ci.source_file) == data
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['anim.webp']

    @pytest.mark.parametrize(
        'fixture, expected_lossy',
        ANIMATED_WEBP_FIXTURES,
        ids=['lossless', 'lossy', 'first_lossless', 'first_lossy'],
    )
    def test_animated_webp_force_writes_first_frame(self, fs, root, fixture, expected_lossy):
        """force=True flattens an animated WebP to its first frame"""
        ci = load_collection_image(fs, root, fixture, rel_path='anim.webp')
        assert ci.lossy is expected_lossy
        expected = ci.image.copy()
        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True
        assert capture.concat() == overwrite_warning(ci.webp_path, 'animation flag is set')
        content = atomic_read_bytes(ci.source_file)
        assert webp_chunks(content) == [b'VP8L']
        np.testing.assert_array_equal(decode_file(ci.source_file), expected)
        assert sorted(os.listdir(os.path.dirname(ci.source_file))) == ['anim.webp']


class TestWriteIndexed:
    """Tests for palette images of the common formats"""

    @pytest.mark.parametrize('fixture, expected_format', PALETTE_FIXTURES, ids=[ext for _, ext in PALETTE_FIXTURES])
    def test_palette_image_requires_force(self, fs, root, fixture, expected_format):
        """PNG, BMP and TIFF palette images raise IndexedColorError without force"""
        ci = load_collection_image(fs, root, fixture, rel_path=f'palette.{expected_format}')
        with pytest.raises(IndexedColorError, match=f'palette.{expected_format}'):
            ci.write()
        assert not os.path.exists(ci.webp_path)

    @pytest.mark.parametrize('fixture, expected_format', PALETTE_FIXTURES, ids=[ext for _, ext in PALETTE_FIXTURES])
    def test_palette_image_force_converts(self, fs, root, fixture, expected_format):
        """force=True converts an indexed image to RGB and writes a lossless WebP"""
        rel_path = f'palette.{expected_format}'
        ci = load_collection_image(fs, root, fixture, rel_path=rel_path)
        expected = ci.image.copy()
        assert ci.write(force=True) is True
        np.testing.assert_array_equal(decode_file(ci.webp_path), expected)
        assert sorted(os.listdir(os.path.dirname(ci.webp_path))) == [rel_path, 'palette.webp']


def overwrite_warning(path, reason):
    """
    Build the log line of overwriting a target which is not a legal WebP asset

    Args:
        path (PathStr): Absolute path of the WebP target
        reason (str): Reason reported by the asset check

    Returns:
        str: Complete captured log line
    """
    return f'WARNING | WebP target "{path}" is not a legal WebP asset ({reason}), overwritten\n'


class TestWriteWarning:
    """Tests for the warning logged when an illegal WebP target is overwritten"""

    def test_overwriting_illegal_target_warns(self, fs, root):
        """Overwriting a target which is not a legal WebP asset logs its reason"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        create_source(fs, root, 'a.webp', FIXTURES['lossy.webp'])

        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True

        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')

    def test_rewriting_illegal_webp_source_warns(self, fs, root):
        """Re-encoding an illegal WebP source into itself logs the same warning"""
        ci = load_collection_image(fs, root, 'lossy.webp', rel_path='photo.webp')

        with logger.mock_capture_writer() as capture:
            assert ci.write(force=True) is True

        assert capture.concat() == overwrite_warning(ci.webp_path, 'lossy VP8 bitstream')

    def test_keeping_legal_target_does_not_warn(self, fs, root):
        """A legal WebP target is kept without a warning"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')
        assert ci.write() is True

        ci2 = CollectionImage(root.joinpath('a.png'))
        ci2.load()
        with logger.mock_capture_writer() as capture:
            assert ci2.write(skip_same=False) is False

        assert capture.concat() == ''

    def test_writing_missing_target_does_not_warn(self, fs, root):
        """Converting a source to a missing WebP target does not warn"""
        ci = load_collection_image(fs, root, 'rgb.png', rel_path='a.png')

        with logger.mock_capture_writer() as capture:
            assert ci.write() is True

        assert capture.concat() == ''
