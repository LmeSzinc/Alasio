"""
Output planning, atomic idempotent writing and read-only verification.
"""
from alasio.base.image.imfile import image_encode
from alasio.codegen.icon.const import (
    FAVICON_FILE, FAVICON_SIZE, ICO_PNG_SIZE, ICON_ICO_FILE, ICON_PNG_FILE, LINUX_APP_SIZE, LINUX_TRAY_SIZES,
    MAC_APP_ICON_FILE, MAC_TRAY_SIZES, ORIGIN_FILE, TRAY_ICO_FILE, TRAY_MAC_PNG_2X_FILE, TRAY_MAC_PNG_FILE,
    TRAY_PNG_2X_FILE, TRAY_PNG_FILE, WINDOWS_ICON_SIZES, WINDOWS_TRAY_SIZES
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
        dict[str, bytes]: Repository-relative output path to file content

    Raises:
        IconError: If the origin image is invalid
    """
    origin = load_origin(origin_file)
    outputs = {
        ICON_ICO_FILE: _ico_bytes(origin, WINDOWS_ICON_SIZES),
        ICON_PNG_FILE: _png_bytes(resize_icon(origin, (LINUX_APP_SIZE, LINUX_APP_SIZE))),
        MAC_APP_ICON_FILE: _png_bytes(render_mac_app_icon(origin)),
        TRAY_ICO_FILE: _ico_bytes(origin, WINDOWS_TRAY_SIZES),
        TRAY_PNG_FILE: _png_bytes(resize_icon(origin, (LINUX_TRAY_SIZES[0], LINUX_TRAY_SIZES[0]))),
        TRAY_PNG_2X_FILE: _png_bytes(resize_icon(origin, (LINUX_TRAY_SIZES[1], LINUX_TRAY_SIZES[1]))),
        TRAY_MAC_PNG_FILE: _png_bytes(resize_icon(origin, (MAC_TRAY_SIZES[0], MAC_TRAY_SIZES[0]))),
        TRAY_MAC_PNG_2X_FILE: _png_bytes(resize_icon(origin, (MAC_TRAY_SIZES[1], MAC_TRAY_SIZES[1]))),
        FAVICON_FILE: _png_bytes(resize_icon(origin, (FAVICON_SIZE, FAVICON_SIZE))),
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


def _resolve_origin(root, origin_file):
    """
    Resolve the origin image path and normalize the repository root.

    Args:
        root (str): Repository root
        origin_file (str): Explicit origin path or None for the repository origin

    Returns:
        tuple[PathStr, str]: Normalized root and origin path
    """
    root = PathStr.new(root) if root else PathStr.new('')
    if origin_file is None:
        origin_file = joinpath(root, ORIGIN_FILE)
    return root, origin_file


def generate(root='', origin_file=None):
    """
    Generate and write every icon under ``root``.

    All outputs are computed before the first write, so an invalid origin
    leaves the existing files untouched. Files whose bytes did not change are
    skipped to keep their modification time.

    Args:
        root (str): Repository root. Defaults to the current directory.
        origin_file (str): Origin image path. Defaults to
            ``{root}/webapp/resources/icon-origin.webp``.

    Returns:
        list[tuple[str, int, bool]]: For every output in generation order, the
            repository-relative path, byte length and whether it was written

    Raises:
        IconError: If the origin image is invalid
        OSError: If the origin image cannot be read or an output cannot be written
    """
    root, origin_file = _resolve_origin(root, origin_file)
    outputs = compute_outputs(origin_file)
    results = []
    for relpath, data in outputs.items():
        path = joinpath(root, relpath)
        written = write_if_changed(path, data)
        results.append((relpath, len(data), written))
    return results


def check(root='', origin_file=None):
    """
    Compare the generated bytes with the files on disk without writing.

    Args:
        root (str): Repository root. Defaults to the current directory.
        origin_file (str): Origin image path. Defaults to
            ``{root}/webapp/resources/icon-origin.webp``.

    Returns:
        list[tuple[str, str]]: For every output in generation order, the
            repository-relative path and one of CHECK_OK, CHECK_STALE or
            CHECK_MISSING

    Raises:
        IconError: If the origin image is invalid
        OSError: If the origin image cannot be read
    """
    root, origin_file = _resolve_origin(root, origin_file)
    outputs = compute_outputs(origin_file)
    results = []
    for relpath, data in outputs.items():
        path = joinpath(root, relpath)
        try:
            current = atomic_read_bytes(path)
        except FileNotFoundError:
            state = CHECK_MISSING
        else:
            state = CHECK_OK if current == data else CHECK_STALE
        results.append((relpath, state))
    return results
