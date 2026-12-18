"""
Constants, output paths and errors of the icon generator.

Output paths are repository-relative with forward slashes, so they work on
every platform through ``joinpath``.
"""

ORIGIN_FILE = 'webapp/resources/icon-origin.webp'

ICON_ICO_FILE = 'webapp/resources/icon.ico'
ICON_PNG_FILE = 'webapp/resources/icon.png'
MAC_APP_ICON_FILE = 'webapp/resources/app-icon-mac.png'
TRAY_ICO_FILE = 'webapp/resources/tray/icon.ico'
TRAY_PNG_FILE = 'webapp/resources/tray/icon.png'
TRAY_PNG_2X_FILE = 'webapp/resources/tray/icon@2x.png'
TRAY_MAC_PNG_FILE = 'webapp/resources/tray/icon-mac.png'
TRAY_MAC_PNG_2X_FILE = 'webapp/resources/tray/icon-mac@2x.png'
FAVICON_FILE = 'frontend/static/favicon.png'

# Every generated file in generation order
OUTPUT_FILES = (
    ICON_ICO_FILE,
    ICON_PNG_FILE,
    MAC_APP_ICON_FILE,
    TRAY_ICO_FILE,
    TRAY_PNG_FILE,
    TRAY_PNG_2X_FILE,
    TRAY_MAC_PNG_FILE,
    TRAY_MAC_PNG_2X_FILE,
    FAVICON_FILE,
)

ORIGIN_MIN_SIZE = 1024
LINUX_APP_SIZE = 512
FAVICON_SIZE = 128

WINDOWS_ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
WINDOWS_TRAY_SIZES = (16, 20, 24, 32, 40, 48, 64)
LINUX_TRAY_SIZES = (32, 64)
MAC_TRAY_SIZES = (18, 36)

# The largest ICO frame uses a PNG frame because the directory stores the
# width and height in one byte each, with 0 meaning 256
ICO_PNG_SIZE = 256

# macOS application icon grid: artwork is a rounded square inset in the canvas
MAC_CANVAS = 1024
MAC_BODY = 824
MAC_OFFSET = 100
MAC_RADIUS_RATIO = 0.280
MAC_EXPONENT = 2.6
MAC_SUPERSAMPLE = 4


class IconError(Exception):
    """
    The origin image or a generation input is invalid.
    """
