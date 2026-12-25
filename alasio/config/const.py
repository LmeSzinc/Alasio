class DataInconsistent(Exception):
    """
    Raised when config definition does not match the known format.

    Example:
        - task.index.json indicates to read a class, but class is missing
        - Validation model cannot be default constructed
    """
    pass


class Const:
    """
    Define const of project
    DEV tools may match these values
    """
    # note that dict.fromkeys([...]) is the thing both ordered, unique and fast lookup

    # filepath to the assets folder
    ASSETS_PATH = 'assets'
    ASSETS_MODULE = 'tasks'
    # valid file extension of assets
    # we usually use png because jpg is a lossy compression
    ASSETS_EXT = dict.fromkeys(['.png', '.gif'])
    # valid asset attributes, usually to be static
    # ASSETS_ATTR must not in ASSETS_EXT
    ASSETS_ATTR = dict.fromkeys(['area', 'color', 'button', 'search'])
    # valid lang (or server) of assets
    # ASSETS_LANG must not in ASSETS_EXT, must not in ASSETS_ATTR, nust not be a digit
    ASSETS_LANG = dict.fromkeys(['cn', 'en', 'jp', 'tw'])
    # valid resolution of assets
    ASSETS_RESOLUTION = (1280, 720)
    # Whether to have assets with TEMPLATE_ prefix
    # resolution check will be skipped on templates
    ASSETS_TEMPLATE_PREFIX = True
    # default pad to calculate assets.search
    # negative value to search a larger area
    ASSETS_SEARCH_OUTSET = 20

    GUI_LANGUAGE = ['zh-CN', 'zh-TW', 'en-US', 'ja-JP', 'es-ES']
    # Language a mod's content falls back to when it does not carry the one the
    # user asked for, see ModBase.resolve_gui_lang().
    # The frontend uses the same tag as the default of its own language list.
    GUI_LANGUAGE_DEFAULT = 'en-US'


# Levels of the "advanced" attribute of an arg (ArgData.advanced): how a
# setting of a card gets behind the advanced settings of that card. The
# frontend reads the same numbers, see getAdvancedLevel() of
# $lib/components/arg/utils.svelte. A group of {nav}.args.yaml may declare the
# same levels as a shorthand, it is assigned to every arg of the group that
# declares none of its own, an arg level overrides it.
# 0: a plain setting, always on screen
ADVANCED_NONE = 0
# 1: an advanced setting, also on screen while its value differs from the
#    default, so a change the user made never hides behind the toggle
ADVANCED_MODIFIED = 1
# 2: an advanced setting, on screen only after the advanced settings are opened
ADVANCED_TOGGLE = 2
