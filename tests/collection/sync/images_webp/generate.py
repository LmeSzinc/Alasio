"""
Generate the fixed WebP sample files of the images_webp folder with Pillow.

Every sample is built from the same 20x12 gradient the other collection image
samples use, so the pixels are known to the tests without decoding. The files
are committed to the repository as fixed samples: the tests read them as bytes
and never import Pillow. Run this script to regenerate them whenever the set
of cases changes:

    <python with Pillow> tests/collection/sync/images_webp/generate.py

Samples whose container is malformed on purpose (bad VP8L signature, doubled
bitstream, stray animation flag, trailing byte, truncated chunk, empty
container) cannot be written by an encoder; they are derived from the Pillow
written `lossless.webp` by rewriting its RIFF container.
"""
import struct
from pathlib import Path

import numpy as np
from PIL import Image

WEBP_DIR = Path(__file__).resolve().parent
WIDTH = 20
HEIGHT = 12


def make_image(channel):
    """
    Build the pixel array the collection image samples were generated from

    Args:
        channel (int): 1 for grayscale, 3 for RGB, 4 for RGBA

    Returns:
        np.ndarray: uint8 image
    """
    base = np.arange(HEIGHT * WIDTH, dtype=np.uint8).reshape(HEIGHT, WIDTH)
    if channel == 1:
        return base
    red = base
    green = (base + 37).astype(np.uint8)
    blue = (base + 73).astype(np.uint8)
    if channel == 3:
        return np.stack((red, green, blue), axis=2)
    alpha = np.full_like(base, 128)
    return np.stack((red, green, blue, alpha), axis=2)


def save(image, name, **kwargs):
    """
    Save one Pillow image as WebP into the sample folder

    Args:
        image (PIL.Image.Image): Image to write
        name (str): File name of the sample
        kwargs: Keyword arguments of Image.save()

    Returns:
        bytes: File content of the written sample
    """
    image.save(WEBP_DIR / name, format='WEBP', **kwargs)
    return (WEBP_DIR / name).read_bytes()


def save_animated(name, **kwargs):
    """
    Save a two frame animation of the gradient into the sample folder

    Args:
        name (str): File name of the sample
        kwargs: Keyword arguments of Image.save()

    Returns:
        bytes: File content of the written sample
    """
    first = Image.fromarray(make_image(3), mode='RGB')
    second = Image.fromarray(np.flip(make_image(3), axis=1).copy(), mode='RGB')
    first.save(
        WEBP_DIR / name, format='WEBP', save_all=True, append_images=[second],
        duration=100, loop=0, **kwargs,
    )
    return (WEBP_DIR / name).read_bytes()


def chunks_of(data):
    """
    List the top level chunks of a WebP file

    Args:
        data (bytes): WebP file content

    Returns:
        list[tuple[bytes, bytes]]: FourCC and payload of every chunk
    """
    assert data[:4] == b'RIFF' and data[8:12] == b'WEBP'
    chunks = []
    pos = 12
    while pos + 8 <= len(data):
        fourcc = data[pos:pos + 4]
        size = struct.unpack_from('<I', data, pos + 4)[0]
        chunks.append((fourcc, data[pos + 8:pos + 8 + size]))
        pos += 8 + size + (size & 1)
    return chunks


def build(chunks):
    """
    Build a RIFF WebP container out of chunks

    Args:
        chunks (list[tuple[bytes, bytes]]): FourCC and payload of every chunk

    Returns:
        bytes: WebP file content
    """
    body = b''
    for fourcc, payload in chunks:
        body += fourcc + struct.pack('<I', len(payload)) + payload
        if len(payload) & 1:
            body += b'\x00'
    return b'RIFF' + struct.pack('<I', len(body) + 4) + b'WEBP' + body


def vp8x_payload(flags=0):
    """
    Build the payload of a VP8X chunk of a 20x12 canvas

    Args:
        flags (int): Feature flags byte, 0x02 animation, 0x10 alpha

    Returns:
        bytes: 10 byte VP8X payload
    """
    return (
        bytes([flags, 0, 0, 0])
        + (WIDTH - 1).to_bytes(3, 'little')
        + (HEIGHT - 1).to_bytes(3, 'little')
    )


def vp8l_payload(data):
    """
    Extract the payload of the VP8L chunk of a simple lossless WebP file

    Args:
        data (bytes): WebP file content with one VP8L chunk

    Returns:
        bytes: Payload of the VP8L chunk
    """
    chunks = chunks_of(data)
    assert len(chunks) == 1 and chunks[0][0] == b'VP8L'
    return chunks[0][1]


def main():
    rgb = Image.fromarray(make_image(3), mode='RGB')
    rgba = Image.fromarray(make_image(4), mode='RGBA')

    # Simple lossless WebP files, one VP8L bitstream
    lossless = save(rgb, 'lossless.webp', lossless=True)
    save(rgba, 'lossless_alpha.webp', lossless=True)

    # Lossless WebP with metadata chunks around the VP8L bitstream
    exif = Image.Exif()
    exif[0x010E] = 'alasio'
    save(
        rgb, 'lossless_meta.webp', lossless=True,
        exif=exif, icc_profile=b'alasio-icc', xmp=b'<x:xmpmeta xmlns:x="adobe:ns:meta/"/>',
    )

    # Lossy WebP files, the second one carries an alpha plane in an ALPH chunk
    save(rgb, 'lossy.webp', quality=75)
    save(rgba, 'lossy_alpha.webp', quality=75)

    # Two frame animations, lossless and lossy bitstreams
    save_animated('animated_lossless.webp', lossless=True)
    save_animated('animated_lossy.webp', lossless=False, quality=75)

    # Containers derived from the lossless sample: legal variants first
    payload = vp8l_payload(lossless)
    (WEBP_DIR / 'unknown_chunk.webp').write_bytes(build([(b'VP8L', payload), (b'JUNK', b'junk')]))
    (WEBP_DIR / 'vp8x_plain.webp').write_bytes(build([(b'VP8X', vp8x_payload()), (b'VP8L', payload)]))

    # Containers no legal encoder writes, each violates one rule of
    # validate_webp() while the source inspection still reports a single frame
    (WEBP_DIR / 'vp8x_animation_flag.webp').write_bytes(
        build([(b'VP8X', vp8x_payload(0x02)), (b'VP8L', payload)])
    )
    (WEBP_DIR / 'double_vp8l.webp').write_bytes(build([(b'VP8L', payload), (b'VP8L', payload)]))
    (WEBP_DIR / 'bad_signature.webp').write_bytes(build([(b'VP8L', b'\x00' + payload[1:])]))
    (WEBP_DIR / 'alph_lossless.webp').write_bytes(
        build([(b'VP8X', vp8x_payload(0x10)), (b'ALPH', b'\x00' * 6), (b'VP8L', payload)])
    )

    # Malformed containers: trailing byte, truncated chunk, no image data
    (WEBP_DIR / 'trailing_byte.webp').write_bytes(lossless + b'\x00')
    (WEBP_DIR / 'truncated_chunk.webp').write_bytes(lossless[:-4])
    (WEBP_DIR / 'empty_container.webp').write_bytes(b'RIFF\x04\x00\x00\x00WEBP')

    print(f'wrote {len(list(WEBP_DIR.glob("*.webp")))} samples into {WEBP_DIR}')


if __name__ == '__main__':
    main()
