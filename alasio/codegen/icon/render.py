"""
Origin loading and the macOS application icon mask.
"""
import cv2
import numpy as np

from alasio.base.image.draw import image_resize
from alasio.base.image.imfile import ImageBroken, ImageNotSupported, image_channel, image_load, image_size
from alasio.codegen.icon.const import (
    MAC_BODY, MAC_CANVAS, MAC_EXPONENT, MAC_OFFSET, MAC_RADIUS_RATIO, MAC_SUPERSAMPLE, ORIGIN_MIN_SIZE, IconError
)


def resize_icon(image, size):
    """
    Resize an RGBA icon with area interpolation and premultiplied alpha.

    Args:
        image (np.ndarray): RGBA image, uint8
        size (tuple[int, int]): Target size (width, height)

    Returns:
        np.ndarray: Resized RGBA image
    """
    return image_resize(image, size, interpolation=cv2.INTER_AREA, pretty_rgba=True)


def load_origin(file):
    """
    Load the origin image as an RGBA array.

    Uses ``image_load(keep_alpha=True)`` so a 4 channel origin keeps its
    transparency. An RGB origin is loaded with an opaque alpha channel.

    Args:
        file (str): Path of the origin image (PNG or WebP)

    Returns:
        np.ndarray: RGBA image of shape (height, width, 4), dtype uint8

    Raises:
        IconError: If the image is empty, undecodable, has an unsupported
            channel layout or bit depth, is not square, or is smaller than
            ORIGIN_MIN_SIZE
        FileNotFoundError: If the file does not exist
        OSError: If the file cannot be read
    """
    try:
        image = image_load(file, keep_alpha=True)
    except (ImageBroken, ImageNotSupported) as e:
        raise IconError(f'Failed to load origin image: {file}: {e}') from e

    if image.dtype != np.uint8:
        raise IconError(f'Origin image must be 8-bit per channel, got {image.dtype}: {file}')

    channel = image_channel(image)
    if channel == 1:
        raise IconError(f'Origin image must have RGB or RGBA channels, got grayscale: {file}')
    if channel == 3:
        # Add an opaque alpha channel to an RGB origin
        alpha = np.full(image.shape[:2] + (1,), 255, dtype=np.uint8)
        image = np.concatenate([image, alpha], axis=2)

    width, height = image_size(image)
    if width != height:
        raise IconError(f'Origin image must be square, got {width}x{height}: {file}')
    if width < ORIGIN_MIN_SIZE:
        raise IconError(f'Origin image must be at least {ORIGIN_MIN_SIZE}x{ORIGIN_MIN_SIZE}, got {width}x{height}: {file}')

    return image


def squircle_mask(size, radius, exponent=MAC_EXPONENT, supersample=MAC_SUPERSAMPLE):
    """
    Build an antialiased continuous-curvature corner mask.

    The mask is rendered at ``size * supersample`` and downsampled to get clean
    antialiased edges. A pixel belongs to the rounded body when
    ``|(u - r) / r| ** n + |(v - r) / r| ** n <= 1`` (or when it is not inside
    a corner zone at all), where ``u`` and ``v`` are the distances to the
    nearest two edges and ``n`` is the superellipse exponent.

    Args:
        size (int): Output mask size in pixels
        radius (float): Corner radius in output pixels
        exponent (float): Superellipse exponent, 2.0 is a circular corner
        supersample (int): Supersampling factor for the antialiased edge

    Returns:
        np.ndarray: Float32 mask of shape (size, size) with values in [0, 1]

    Raises:
        ValueError: If size, radius, exponent or supersample is invalid
    """
    if size < 1:
        raise ValueError(f'Mask size must be positive, got {size}')
    if radius <= 0:
        raise ValueError(f'Mask radius must be positive, got {radius}')
    if exponent <= 0:
        raise ValueError(f'Mask exponent must be positive, got {exponent}')
    if supersample < 1:
        raise ValueError(f'Supersample must be positive, got {supersample}')

    big = size * supersample
    r = radius * supersample
    coords = np.arange(big, dtype=np.float32) + np.float32(0.5)
    near = np.minimum(coords, np.float32(big) - coords)
    near_u = np.broadcast_to(near[None, :], (big, big))
    near_v = np.broadcast_to(near[:, None], (big, big))

    mask = np.ones((big, big), dtype=np.float32)
    inner = (near_u < r) & (near_v < r)
    if inner.any():
        du = np.abs((near_u[inner] - r) / r)
        dv = np.abs((near_v[inner] - r) / r)
        mask[inner] = np.where(du ** exponent + dv ** exponent <= 1.0, 1.0, 0.0)

    return image_resize(mask, (size, size), interpolation=cv2.INTER_AREA)


def render_mac_app_icon(origin):
    """
    Render the macOS application icon on the system grid.

    The artwork is scaled to the macOS body size (824 of 1024), placed in the
    center of a transparent canvas and clipped by the rounded square mask. The
    canvas margins make the icon match the visual footprint of system icons in
    the Dock.

    Args:
        origin (np.ndarray): RGBA origin image, at least MAC_BODY pixels wide
            and tall

    Returns:
        np.ndarray: RGBA image of shape (MAC_CANVAS, MAC_CANVAS, 4), dtype uint8

    Raises:
        IconError: If the origin is not an RGBA image or is too small
    """
    if image_channel(origin) != 4:
        raise IconError(f'Origin image must be RGBA, got shape={origin.shape}')
    width, height = image_size(origin)
    if width < MAC_BODY or height < MAC_BODY:
        raise IconError(f'Origin image must be at least {MAC_BODY}x{MAC_BODY}, got {width}x{height}')

    body = resize_icon(origin, (MAC_BODY, MAC_BODY))
    mask = squircle_mask(MAC_BODY, MAC_BODY * MAC_RADIUS_RATIO, MAC_EXPONENT, MAC_SUPERSAMPLE)

    out = np.zeros((MAC_CANVAS, MAC_CANVAS, 4), dtype=np.uint8)
    region = out[MAC_OFFSET:MAC_OFFSET + MAC_BODY, MAC_OFFSET:MAC_OFFSET + MAC_BODY]
    region[:, :, :3] = body[:, :, :3]
    src_alpha = body[:, :, 3].astype(np.float32) / 255.0
    region[:, :, 3] = np.clip(src_alpha * mask * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return out
