"""
Tests of CollectionImage on the real disk, run on CI.

GIF files are decoded with cv2.imdecode when the installed opencv supports
it, and fall back to the opencv video reader on opencv 4 ~ 4.11. cv2.VideoCapture
reads the disk itself and the in-memory filesystem cannot serve it, so the
GIF cases of CollectionImage live here; the rest of the suite keeps running
on the fake filesystem.

The file is skipped outside CI on purpose: which codec backend a wheel
carries is a property of the platform, so the answer is only meaningful on
the runner.
"""
import hashlib
import os
import shutil
import tempfile

import numpy as np
import pytest

import alasio.collection.sync.image as image_module
from alasio.base.image.imfile import image_decode
from alasio.collection.sync.error import AnimatedGifError, IndexedColorError
from alasio.collection.sync.image import CollectionImage
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write

pytestmark = [
    pytest.mark.skipif(
        not env.CI, reason='the real disk is covered by the CI matrix, the local runs use the fake filesystem'),
    pytest.mark.parallel,
]

# Folder of the Pillow generated image samples
IMAGE_DIR = PathStr.new(__file__).uppath().joinpath('images')

# 2x2 RGB image of the single.gif sample: red, green, blue, white
COLORS = np.array(
    [
        [[255, 0, 0], [0, 255, 0]],
        [[0, 0, 255], [255, 255, 255]],
    ],
    dtype=np.uint8,
)
ANIMATED_GIF = np.full((10, 8, 3), [255, 0, 0], dtype=np.uint8)


@pytest.fixture
def folder():
    """
    A folder of the real disk, removed after the test.

    Yields:
        PathStr: Absolute path of an empty folder, '/'-separated
    """
    path = tempfile.mkdtemp(prefix='alasio_collection_image_').replace(os.sep, '/')
    try:
        yield PathStr.new(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def read_fixture(name):
    """
    Read one sample image from the images folder

    Args:
        name (str): File name of the sample

    Returns:
        bytes: File content
    """
    with open(IMAGE_DIR.joinpath(name), 'rb') as f:
        return f.read()


def create_source(folder, rel_path, data):
    """
    Create a source image under the test folder

    Args:
        folder (PathStr): Absolute path of the test folder
        rel_path (str): Relative path of the source image
        data (bytes): Encoded image content

    Returns:
        PathStr: Absolute path of the created file
    """
    path = folder.joinpath(rel_path)
    atomic_write(path, data)
    return path


def decode_file(path):
    """
    Decode an image file from the real disk

    Args:
        path (str): Absolute image path

    Returns:
        np.ndarray: RGB image
    """
    return image_decode(np.frombuffer(atomic_read_bytes(path), dtype=np.uint8))


class TestLoadGif:
    """Tests for CollectionImage.load() on GIF files"""

    @pytest.mark.parametrize(
        'fixture, frames, expected',
        [
            ('single.gif', 1, COLORS),
            ('animated.gif', 2, ANIMATED_GIF),
        ],
        ids=['single', 'animated'],
    )
    def test_load_gif_metadata(self, folder, fixture, frames, expected):
        """A GIF records its frame count and is marked as indexed color"""
        data = read_fixture(fixture)
        source = create_source(folder, fixture, data)
        ci = CollectionImage(folder, PathStr(fixture))
        loaded = ci.load()
        assert loaded is ci.image
        np.testing.assert_array_equal(loaded, expected)
        assert ci.image_format == 'gif'
        assert ci.frames == frames
        assert ci.indexed is True
        assert ci.lossy is False
        assert ci.size == len(data)
        assert ci.sha1 == hashlib.sha1(data).hexdigest()
        assert ci.source_file == source

    @pytest.mark.parametrize(
        'fixture, frames, expected',
        [
            ('single.gif', 1, COLORS),
            ('animated.gif', 2, ANIMATED_GIF),
        ],
        ids=['single', 'animated'],
    )
    def test_load_gif_direct_load_on_old_opencv(self, folder, monkeypatch, fixture, frames, expected):
        """On opencv 4 ~ 4.11 a GIF is read by cv2.VideoCapture without trying image_decode"""
        data = read_fixture(fixture)
        create_source(folder, fixture, data)

        def fail_decode(*args, **kwargs):
            raise AssertionError('image_decode must not be called for a GIF on old opencv')

        monkeypatch.setattr(image_module, 'OPENCV_IMDECODE_SUPPORT_ANIMATED_GIF', False)
        monkeypatch.setattr(image_module, 'image_decode', fail_decode)
        ci = CollectionImage(folder, PathStr(fixture))
        loaded = ci.load()
        assert loaded is ci.image
        np.testing.assert_array_equal(loaded, expected)
        assert ci.image_format == 'gif'
        assert ci.frames == frames
        assert ci.indexed is True
        assert ci.lossy is False
        assert ci.size == len(data)
        assert ci.sha1 == hashlib.sha1(data).hexdigest()


class TestWriteGif:
    """Tests for GIF frame extraction and indexed color refusal"""

    def test_animated_gif_requires_force(self, folder):
        """A multi-frame GIF raises AnimatedGifError without force"""
        data = read_fixture('animated.gif')
        source = create_source(folder, 'anim.gif', data)
        ci = CollectionImage(folder, PathStr('anim.gif'))
        ci.load()
        assert ci.frames == 2
        assert ci.lossy is False
        with pytest.raises(AnimatedGifError, match='2 frames'):
            ci.write()
        assert not os.path.exists(ci.webp_path)
        assert sorted(os.listdir(folder)) == ['anim.gif']
        assert atomic_read_bytes(source) == data

    def test_animated_gif_force_writes_first_frame(self, folder):
        """force=True flattens an animated GIF to its first frame"""
        create_source(folder, 'anim.gif', read_fixture('animated.gif'))
        ci = CollectionImage(folder, PathStr('anim.gif'))
        ci.load()
        expected = ci.image.copy()
        assert ci.write(force=True) is True
        np.testing.assert_array_equal(decode_file(ci.webp_path), expected)
        assert sorted(os.listdir(folder)) == ['anim.gif', 'anim.webp']

    def test_single_frame_gif_requires_force(self, folder):
        """A single frame GIF is still indexed color and needs force"""
        create_source(folder, 'one.gif', read_fixture('single.gif'))
        ci = CollectionImage(folder, PathStr('one.gif'))
        ci.load()
        with pytest.raises(IndexedColorError, match='one.gif'):
            ci.write()
        expected = ci.image.copy()
        assert ci.write(force=True) is True
        np.testing.assert_array_equal(decode_file(ci.webp_path), expected)
