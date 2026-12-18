"""
Tests of Windows ICO container assembly.
"""
import struct

import numpy as np
import pytest

from alasio.codegen.icon.ico import build_ico, encode_bmp_frame

pytestmark = [
    pytest.mark.parallel,
]


def parse_directory(data):
    """Parse the ICO header and directory entries with raw one-byte dimensions."""
    reserved, ico_type, count = struct.unpack_from('<HHH', data, 0)
    entries = []
    for index in range(count):
        width, height, color_count, entry_reserved, planes, bit_count, size, offset = struct.unpack_from(
            '<BBBBHHII', data, 6 + index * 16
        )
        entries.append({
            'width': width,
            'height': height,
            'color_count': color_count,
            'reserved': entry_reserved,
            'planes': planes,
            'bit_count': bit_count,
            'size': size,
            'offset': offset,
        })
    return reserved, ico_type, count, entries


def decode_bmp_frame(frame):
    """Decode a 32-bit BMP DIB ICO frame back to top-down RGBA and AND rows."""
    fields = struct.unpack_from('<IiiHHIIiiII', frame, 0)
    width = fields[1]
    height = fields[2] // 2
    xor_size = width * height * 4
    xor = np.frombuffer(frame, dtype=np.uint8, count=xor_size, offset=40).reshape(height, width, 4)
    bgra = xor[::-1]
    rgba = bgra[:, :, [2, 1, 0, 3]].copy()
    row_bytes = ((width + 31) // 32) * 4
    and_mask = np.frombuffer(frame, dtype=np.uint8, count=row_bytes * height, offset=40 + xor_size)
    and_mask = and_mask.reshape(height, row_bytes)[::-1]
    return rgba, and_mask


def make_pattern(size):
    """Create an RGBA test pattern with opaque, semi-transparent and transparent pixels."""
    image = np.zeros((size, size, 4), dtype=np.uint8)
    image[:, :, 0] = 200
    image[:, :, 1] = 100
    image[:, :, 2] = 50
    image[:, :, 3] = 255
    image[0, 0] = [255, 255, 255, 0]
    image[1, 1] = [10, 20, 30, 127]
    image[2, 2] = [40, 50, 60, 128]
    return image


class TestEncodeBmpFrame:
    def test_header_layout_and_pixels(self):
        image = make_pattern(20)

        data = encode_bmp_frame(image)

        assert len(data) == 40 + 20 * 20 * 4 + 4 * 20
        assert struct.unpack_from('<IiiHHIIiiII', data, 0) == (40, 20, 40, 1, 32, 0, 20 * 20 * 4, 0, 0, 0, 0)
        # bottom-up XOR: the first pixel in the file is source row 19, column 0
        assert data[40:44] == bytes([50, 100, 200, 255])
        # source (2, 2) is row index 17 from the bottom, pixel 2
        offset = 40 + (17 * 20 + 2) * 4
        assert data[offset:offset + 4] == bytes([60, 50, 40, 128])
        # transparent source (0, 0) is the bottom-up row 19, pixel 0, RGB zeroed
        offset = 40 + (19 * 20 + 0) * 4
        assert data[offset:offset + 4] == bytes(4)

        and_offset = 40 + 20 * 20 * 4
        and_rows = [data[and_offset + i * 4:and_offset + (i + 1) * 4] for i in range(20)]
        # source row 0 is the last AND row, pixel 0 alpha 0 sets the MSB
        assert and_rows[19] == bytes([0x80, 0, 0, 0])
        # source row 1 is AND row 18, pixel 1 alpha 127 sets bit 6
        assert and_rows[18] == bytes([0x40, 0, 0, 0])
        # source row 2 pixel 2 alpha 128 does not set an AND bit
        assert and_rows[17] == bytes(4)

    @pytest.mark.parametrize(
        'size, expected',
        [
            (16, 1128),
            (20, 1720),
            (24, 2440),
            (32, 4264),
            (40, 6760),
            (48, 9640),
            (64, 16936),
            (128, 67624),
        ],
    )
    def test_frame_sizes(self, size, expected):
        image = np.zeros((size, size, 4), dtype=np.uint8)
        image[:, :, 3] = 255

        assert len(encode_bmp_frame(image)) == expected

    def test_round_trip(self):
        image = make_pattern(20)

        rgba, and_mask = decode_bmp_frame(encode_bmp_frame(image))

        assert np.array_equal(rgba[:, :, 3], image[:, :, 3])
        visible = image[:, :, 3] > 0
        assert np.array_equal(rgba[:, :, :3][visible], image[:, :, :3][visible])
        assert np.all(rgba[:, :, :3][~visible] == 0)
        expected_and = np.zeros((20, 4 * 8), dtype=np.uint8)
        expected_and[:, :20] = (image[:, :, 3] < 128).astype(np.uint8)
        assert np.array_equal(and_mask, np.packbits(expected_and, axis=1, bitorder='big'))

    @pytest.mark.parametrize('size', [1, 16, 128])
    def test_rejects_invalid_image(self, size):
        with pytest.raises(ValueError, match='RGBA'):
            encode_bmp_frame(np.zeros((size, size, 3), dtype=np.uint8))

    def test_rejects_non_uint8(self):
        with pytest.raises(ValueError, match='8-bit'):
            encode_bmp_frame(np.zeros((16, 16, 4), dtype=np.uint16))

    def test_rejects_non_square(self):
        with pytest.raises(ValueError, match='square'):
            encode_bmp_frame(np.zeros((16, 20, 4), dtype=np.uint8))

    def test_rejects_png_size(self):
        with pytest.raises(ValueError, match='below 256'):
            encode_bmp_frame(np.zeros((256, 256, 4), dtype=np.uint8))


class TestBuildIco:
    def test_header_entries_and_sorted_frames(self):
        data = build_ico([(32, b'B' * 10), (16, b'A' * 5), (256, b'P' * 12)])

        reserved, ico_type, count, entries = parse_directory(data)

        assert (reserved, ico_type, count) == (0, 1, 3)
        assert [entry['width'] for entry in entries] == [16, 32, 0]
        assert [entry['height'] for entry in entries] == [16, 32, 0]
        assert all(entry['color_count'] == 0 and entry['reserved'] == 0 for entry in entries)
        assert all(entry['planes'] == 1 and entry['bit_count'] == 32 for entry in entries)
        assert [entry['size'] for entry in entries] == [5, 10, 12]
        assert entries[0]['offset'] == 6 + 16 * 3
        assert entries[1]['offset'] == entries[0]['offset'] + 5
        assert entries[2]['offset'] == entries[1]['offset'] + 10
        assert data[entries[0]['offset']:entries[0]['offset'] + 5] == b'A' * 5
        assert data[entries[1]['offset']:entries[1]['offset'] + 10] == b'B' * 10
        assert data[entries[2]['offset']:entries[2]['offset'] + 12] == b'P' * 12
        assert len(data) == entries[2]['offset'] + 12

    def test_rejects_empty_frames(self):
        with pytest.raises(ValueError, match='at least one frame'):
            build_ico([])

    @pytest.mark.parametrize('size', [0, 257, -1, True, '16'])
    def test_rejects_invalid_size(self, size):
        with pytest.raises(ValueError, match='Invalid ICO frame size'):
            build_ico([(size, b'data')])

    def test_rejects_duplicate_size(self):
        with pytest.raises(ValueError, match='Duplicate ICO frame size'):
            build_ico([(16, b'a'), (16, b'b')])

    @pytest.mark.parametrize('data', [b'', 'text', None])
    def test_rejects_invalid_frame_data(self, data):
        with pytest.raises(ValueError):
            build_ico([(16, data)])

    def test_accepts_bytearray(self):
        data = build_ico([(16, bytearray(b'abc'))])

        _, _, count, entries = parse_directory(data)
        assert count == 1
        assert data[entries[0]['offset']:] == b'abc'
