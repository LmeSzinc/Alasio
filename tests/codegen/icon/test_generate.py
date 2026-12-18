"""
Tests of output computation, atomic writing, idempotent generation and checks.
"""
import importlib
import struct

import numpy as np
import pytest

from alasio.base.image.imfile import image_encode
from alasio.codegen.icon.const import (
    APP_ICON_ICO_FILE, APP_ICON_PNG_FILE, MAC_APP_ICON_FILE, OUTPUT_FILES, TRAY_ICO_FILE, TRAY_MAC_PNG_2X_FILE,
    TRAY_MAC_PNG_FILE, TRAY_PNG_2X_FILE, TRAY_PNG_FILE, IconError
)
from alasio.codegen.icon.generate import check, compute_outputs, generate, write_if_changed
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]


def make_origin_webp():
    """Create a valid 1024x1024 lossless WebP origin image."""
    image = np.empty((1024, 1024, 4), dtype=np.uint8)
    image[:] = (200, 100, 50, 255)
    return image_encode(image, ext='webp').tobytes()


def png_size(data):
    """Read width and height from a PNG IHDR chunk."""
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    return struct.unpack_from('>II', data, 16)


def ico_widths(data):
    """Read the raw directory widths of an ICO file."""
    reserved, ico_type, count = struct.unpack_from('<HHH', data, 0)
    assert (reserved, ico_type) == (0, 1)
    return [struct.unpack_from('<B', data, 6 + index * 16)[0] for index in range(count)]


class TestWriteIfChanged:
    def test_writes_missing_file(self, fs):
        assert write_if_changed('/out/icon.bin', b'new') is True
        assert atomic_read_bytes('/out/icon.bin') == b'new'

    def test_skips_identical_content(self, fs):
        fs.create_file('/icon.bin', contents=b'same')
        assert write_if_changed('/icon.bin', b'same') is False
        assert atomic_read_bytes('/icon.bin') == b'same'

    def test_overwrites_changed_content(self, fs):
        fs.create_file('/icon.bin', contents=b'old')
        assert write_if_changed('/icon.bin', b'new') is True
        assert atomic_read_bytes('/icon.bin') == b'new'


class TestComputeOutputs:
    def test_all_outputs(self, fs):
        fs.create_file('/origin.webp', contents=make_origin_webp())

        outputs = compute_outputs('/origin.webp')

        assert list(outputs.keys()) == list(OUTPUT_FILES)
        assert set(outputs) == {
            APP_ICON_ICO_FILE, APP_ICON_PNG_FILE, MAC_APP_ICON_FILE, TRAY_ICO_FILE, TRAY_PNG_FILE, TRAY_PNG_2X_FILE,
            TRAY_MAC_PNG_FILE, TRAY_MAC_PNG_2X_FILE,
        }
        assert ico_widths(outputs[APP_ICON_ICO_FILE]) == [16, 20, 24, 32, 40, 48, 64, 128, 0]
        assert ico_widths(outputs[TRAY_ICO_FILE]) == [16, 20, 24, 32, 40, 48, 64]
        assert png_size(outputs[APP_ICON_PNG_FILE]) == (512, 512)
        assert png_size(outputs[MAC_APP_ICON_FILE]) == (1024, 1024)
        assert png_size(outputs[TRAY_PNG_FILE]) == (32, 32)
        assert png_size(outputs[TRAY_PNG_2X_FILE]) == (64, 64)
        assert png_size(outputs[TRAY_MAC_PNG_FILE]) == (18, 18)
        assert png_size(outputs[TRAY_MAC_PNG_2X_FILE]) == (36, 36)
        assert all(outputs.values())


class TestGenerateAndCheck:
    @pytest.fixture
    def fake_outputs(self, monkeypatch):
        gen_module = importlib.import_module('alasio.codegen.icon.generate')
        outputs = {
            'a.png': b'aaa',
            'tray/b.png': b'bbbb',
        }
        calls = []

        def compute_outputs(origin_file):
            calls.append(origin_file)
            return dict(outputs)

        monkeypatch.setattr(gen_module, 'compute_outputs', compute_outputs)
        return outputs, calls

    def test_generate_writes_then_skips(self, fs, fake_outputs):
        outputs, calls = fake_outputs
        origin_file = '/icons/origin.webp'

        first = generate(origin_file)

        assert calls == [origin_file]
        assert first == [
            ('a.png', 3, True),
            ('tray/b.png', 4, True),
        ]
        assert atomic_read_bytes('/icons/a.png') == b'aaa'
        assert atomic_read_bytes('/icons/tray/b.png') == b'bbbb'

        second = generate(origin_file)

        assert second == [
            ('a.png', 3, False),
            ('tray/b.png', 4, False),
        ]
        assert calls == [origin_file, origin_file]

    def test_generate_requires_origin(self, fs, fake_outputs):
        """An empty origin is refused instead of falling back to a default path"""
        with pytest.raises(ValueError, match='required'):
            generate('')
        with pytest.raises(ValueError, match='required'):
            generate(None)

    def test_generate_writes_next_to_origin(self, fs, fake_outputs):
        _, calls = fake_outputs

        results = generate('/alt/icons/origin.webp')

        assert calls == ['/alt/icons/origin.webp']
        assert results == [
            ('a.png', 3, True),
            ('tray/b.png', 4, True),
        ]
        assert atomic_read_bytes('/alt/icons/a.png') == b'aaa'
        assert atomic_read_bytes('/alt/icons/tray/b.png') == b'bbbb'
        with pytest.raises(FileNotFoundError):
            atomic_read_bytes('/webapp/resources/a.png')

    def test_generate_does_not_write_on_compute_error(self, fs, monkeypatch):
        gen_module = importlib.import_module('alasio.codegen.icon.generate')
        target = '/icons/a.png'
        fs.create_file(target, contents=b'old')

        def fail(origin_file):
            raise IconError('bad origin')

        monkeypatch.setattr(gen_module, 'compute_outputs', fail)
        with pytest.raises(IconError, match='bad origin'):
            generate('/icons/origin.webp')
        assert atomic_read_bytes(target) == b'old'

    def test_check_states_without_writing(self, fs, fake_outputs):
        outputs, _ = fake_outputs
        origin_file = '/icons/origin.webp'
        fs.create_file('/icons/a.png', contents=b'aaa')

        results = check(origin_file)

        assert results == [
            ('a.png', 'ok'),
            ('tray/b.png', 'missing'),
        ]
        with pytest.raises(FileNotFoundError):
            atomic_read_bytes('/icons/tray/b.png')

        fs.create_file('/icons/tray/b.png', contents=b'wrong')
        results = check(origin_file)
        assert results == [
            ('a.png', 'ok'),
            ('tray/b.png', 'stale'),
        ]
        assert atomic_read_bytes('/icons/tray/b.png') == b'wrong'
        assert outputs['tray/b.png'] == b'bbbb'

    def test_check_requires_origin(self, fs, fake_outputs):
        with pytest.raises(ValueError, match='required'):
            check('')
