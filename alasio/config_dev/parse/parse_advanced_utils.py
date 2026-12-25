"""
Constants and parsing helpers of the "advanced" attribute of an arg and a group

An arg (ArgData.advanced) puts a setting behind the advanced settings of the
card, in levels that used to be a bool: `advanced: true` put it behind the
advanced settings and `false` was plain. A group of {nav}.args.yaml may declare
the same key as a shorthand: parse_groups.py assigns the level to every arg of
the group that declares none of its own, an arg level overrides it, so only an
arg carries a level beyond the parse. The numbers themselves are the runtime
constants of alasio/config/const.py, this module re-exports them and holds the
parsing side shared by parse_args.py and parse_groups.py.

See doc/2026-12-25_group-advanced-settings.md.
"""

from alasio.config.const import ADVANCED_MODIFIED, ADVANCED_NONE, ADVANCED_TOGGLE
from alasio.config_dev.parse.base import DefinitionError

# Every level, from a plain setting to one shown only after the toggle is open.
# Keep in sync with getAdvancedLevel() of the frontend
# $lib/components/arg/utils.svelte.ts.
ADVANCED_LEVELS = (ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE)


def convert_advanced(advanced):
    """
    Convert the legacy bool syntax of "advanced" to its level numbers

    "advanced" used to be a bool, where True put the row behind the advanced
    settings (level 1 now) and False was a plain row. Keep the old definitions
    working, so a config author does not have to rewrite every row. A value that
    is already a level, or an invalid one, is returned as it is: the caller
    validates it, with validate_group_advanced() for a group or msgspec for an
    arg.

    Args:
        advanced (Any): Raw value of the yaml attribute

    Returns:
        Any: The level number of a bool, the value itself otherwise
    """
    if advanced is True:
        return ADVANCED_MODIFIED
    if advanced is False:
        return ADVANCED_NONE
    return advanced


def validate_group_advanced(advanced, group=''):
    """
    Validate the level of the advanced settings of a group

    The level is checked on the raw yaml value, like validate_dashboard_color():
    msgspec rejects a value outside Literal[0, 1, 2] with an error on the whole
    group, which points one level too high. A bool is the legacy syntax of level
    1 (True) and level 0 (False), convert_advanced() normalizes it before this
    check.

    Args:
        advanced (int): Level to validate, see ADVANCED_LEVELS
        group (str): Group name for error context, empty to omit it

    Raises:
        DefinitionError: If the level is not 0, 1 or 2
    """
    keys = [group, 'advanced'] if group else ['advanced']
    if type(advanced) is int and advanced in ADVANCED_LEVELS:
        return
    raise DefinitionError(
        f'Invalid group advanced: "{advanced}", expected 0, 1, 2 or a bool',
        keys=keys, value=advanced
    )
