"""
Output planning, atomic idempotent writing and read-only verification.
"""
from alasio.base.image.imfile import image_encode
from alasio.codegen.icon.const import (
    APP_ICON_ICO_FILE, APP_ICON_PNG_FILE, ICO_PNG_SIZE, LINUX_APP_SIZE, LINUX_TRAY_SIZES, MAC_APP_ICON_FILE,
    MAC_TRAY_SIZES, TRAY_ICO_FILE, TRAY_MAC_PNG_2X_FILE, TRAY_MAC_PNG_FILE, TRAY_PNG_2X_FILE, TRAY_PNG_FILE,
    WINDOWS_ICON_SIZES, WINDOWS_TRAY_SIZES
)
from alasio.codegen.icon.ico import build_ico, encode_bmp_frame
from alasio.codegen.icon.render import load_origin, render_mac_app_icon, resize_icon
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.ext.path.calc import joinpath

CHECK_OK = 'ok'
CHECK_STALE = 'stale'
CHECK_MISSING = 'missing'


def _png_bytes(image):
    """
    Encode an image as PNG bytes.

    Args:
        image (np.ndarray): RGBA image

    Returns:
        bytes: PNG file content
    """
    return image_encode(image, ext='png').tobytes()


def _ico_bytes(origin, sizes):
    """
    Build an ICO file from an origin image.

    Frames smaller than 256 are encoded as 32-bit BMP DIB frames, the 256 frame
    is encoded as PNG.

    Args:
        origin (np.ndarray): RGBA origin image
        sizes (Iterable): Frame sizes in pixels

    Returns:
        bytes: ICO file content
    """
    frames = []
    for size in sizes:
        rgba = resize_icon(origin, (size, size))
        if size == ICO_PNG_SIZE:
            data = _png_bytes(rgba)
        else:
            data = encode_bmp_frame(rgba)
        frames.append((size, data))
    return build_ico(frames)


def compute_outputs(origin_file):
    """
    Compute the bytes of every generated icon in memory.

    Args:
        origin_file (str): Path of the origin image

    Returns:
        dict[str, bytes]: Output path relative to the origin image directory to
            file content

    Raises:
        IconError: If the origin image is invalid
    """
    origin = load_origin(origin_file)
    outputs = {
        APP_ICON_ICO_FILE: _ico_bytes(origin, WINDOWS_ICON_SIZES),
        APP_ICON_PNG_FILE: _png_bytes(resize_icon(origin, (LINUX_APP_SIZE, LINUX_APP_SIZE))),
        MAC_APP_ICON_FILE: _png_bytes(render_mac_app_icon(origin)),
        TRAY_ICO_FILE: _ico_bytes(origin, WINDOWS_TRAY_SIZES),
        TRAY_PNG_FILE: _png_bytes(resize_icon(origin, (LINUX_TRAY_SIZES[0], LINUX_TRAY_SIZES[0]))),
        TRAY_PNG_2X_FILE: _png_bytes(resize_icon(origin, (LINUX_TRAY_SIZES[1], LINUX_TRAY_SIZES[1]))),
        TRAY_MAC_PNG_FILE: _png_bytes(resize_icon(origin, (MAC_TRAY_SIZES[0], MAC_TRAY_SIZES[0]))),
        TRAY_MAC_PNG_2X_FILE: _png_bytes(resize_icon(origin, (MAC_TRAY_SIZES[1], MAC_TRAY_SIZES[1]))),
    }
    return outputs


def write_if_changed(file, data):
    """
    Write bytes atomically only when the file content differs.

    Args:
        file (str): Target file path
        data (bytes): Content to write

    Returns:
        bool: True if the file was written, False if it already had the same bytes
    """
    try:
        current = atomic_read_bytes(file)
    except FileNotFoundError:
        pass
    else:
        if current == data:
            return False
    atomic_write(file, data)
    return True


def _resolve_origin(origin_file):
    """
    Normalize the origin image path and find the directory its outputs go to.

    Args:
        origin_file (str): Origin image path, required: there is no default
            origin path, so a caller that forgot the source can never write
            outputs into the repository by accident

    Returns:
        tuple[PathStr, PathStr]: Normalized origin path and its directory

    Raises:
        ValueError: If origin_file is empty
    """
    if not origin_file:
        raise ValueError('origin_file is required')
    origin_file = PathStr.new(origin_file)
    # Outputs are written next to the origin image, never to a hardcoded path
    origin_dir = origin_file.uppath(1)
    return origin_file, origin_dir


def generate(origin_file):
    """
    Generate and write every icon next to the origin image.

    All outputs are computed before the first write, so an invalid origin
    leaves the existing files untouched. Files whose bytes did not change are
    skipped to keep their modification time.

    Args:
        origin_file (str): Origin image path, required. Outputs are written
            to the directory containing this file.

    Returns:
        list[tuple[str, int, bool]]: For every output in generation order, the
            path relative to the origin image directory, byte length and
            whether it was written

    Raises:
        ValueError: If origin_file is empty
        IconError: If the origin image is invalid
        OSError: If the origin image cannot be read or an output cannot be written
    """
    origin_file, origin_dir = _resolve_origin(origin_file)
    outputs = compute_outputs(origin_file)
    results = []
    for relpath, data in outputs.items():
        path = joinpath(origin_dir, relpath)
        written = write_if_changed(path, data)
        results.append((relpath, len(data), written))
    return results


def check(origin_file):
    """
    Compare the generated bytes with the files on disk without writing.

    Args:
        origin_file (str): Origin image path, required. Outputs are looked up
            in the directory containing this file.

    Returns:
        list[tuple[str, str]]: For every output in generation order, the path
            relative to the origin image directory and one of CHECK_OK,
            CHECK_STALE or CHECK_MISSING

    Raises:
        ValueError: If origin_file is empty
        IconError: If the origin image is invalid
        OSError: If the origin image cannot be read
    """
    origin_file, origin_dir = _resolve_origin(origin_file)
    outputs = compute_outputs(origin_file)
    results = []
    for relpath, data in outputs.items():
        path = joinpath(origin_dir, relpath)
        try:
            current = atomic_read_bytes(path)
        except FileNotFoundError:
            state = CHECK_MISSING
        else:
            state = CHECK_OK if current == data else CHECK_STALE
        results.append((relpath, state))
    return results
