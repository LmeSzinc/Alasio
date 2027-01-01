"""
Option groups, popup column widths and popup widths of the dt="secondary-select",
dt="secondary-select-compact", dt="select" and dt="select-compact" datatypes

The two secondary select datatypes are a group - item select: "option_group"
maps a display group name to the items of the group, the group names only order
and label the left column of the popup and never enter the value, the items are
the options of the arg.

The width model of a secondary select is a msgspec Struct, so unknown keys,
wrong types and values outside 0.05~5 are rejected by msgspec instead of manual
checks. A width is relative to one input box width (1 = one input box): a dict
names the group and option columns, a scalar sets the option column width and
keeps the group default. The width dict omits the columns left at their
defaults, an unset or all-default width is not stored in the arg data: the
frontend falls back to the default column widths for the missing ones.

A dt="select" or dt="select-compact" popup is one column wide, so its width is
a single number in the same unit, relative to the trigger width: a popup can
not be narrower than its trigger, so the values start at 1, which is the trigger
width and also the default, and is not stored either.

Other datatypes leave "width" untouched, see ArgData.width.
"""

from math import ceil
from typing import Union

import msgspec
from msgspec import Struct
from typing_extensions import Annotated

from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_arg_utils import _literal_key, validate_literal_item


def validate_secondary_select(option_group, value):
    """
    Validate "option_group" and the default value of a secondary select

    "option_group" maps a display group name to the items of the group, the two
    levels of the popup. The group names only order and label the left column
    and never enter the value, the items are the options of the arg. A group
    without an item stays as a group of the popup, the arg itself needs at
    least one item. The group names and the items share the flat
    "option_i18n" table of the arg, so a group name may not repeat an item.

    Args:
        option_group (Any): The "option_group" as written in the yaml,
            {group: [item, ...]}
        value (Any): Default value of the arg

    Returns:
        list: The items of every group, in group order and then item order

    Raises:
        DefinitionError:
    """
    if not isinstance(option_group, dict):
        raise DefinitionError('"option_group" must be a dict')
    if not option_group:
        raise DefinitionError('"option_group" is empty')
    items = []
    for group, options in option_group.items():
        if type(group) is not str or not group:
            raise DefinitionError(f'"option_group" key "{group}" is not a non-empty str')
        if not isinstance(options, list):
            raise DefinitionError(f'"option_group" value of "{group}" must be a list')
        items.extend(options)
    if not items:
        raise DefinitionError('"option_group" has no item')
    seen = {}
    for item in items:
        validate_literal_item(item)
        key = _literal_key(item)
        if key in seen:
            raise DefinitionError(f'"option_group" has duplicate item "{item}"')
        seen[key] = item
    validate_literal_item(value)
    if _literal_key(value) not in seen:
        raise DefinitionError(f'Default value "{value}" is not in "option_group"')
    for group in option_group:
        if _literal_key(group) in seen:
            raise DefinitionError(f'"option_group" group name "{group}" is also an item')
    return items


# Width range in input box widths, 0 is not allowed
MIN_WIDTH = 0.05
MAX_WIDTH = 5
_WIDTH_NUMBER = Union[
    # msgspec truncates a float lower bound of an int constraint, so the int
    # lower bound is the smallest integer not below MIN_WIDTH
    Annotated[int, msgspec.Meta(ge=ceil(MIN_WIDTH), le=MAX_WIDTH)],
    Annotated[float, msgspec.Meta(ge=MIN_WIDTH, le=MAX_WIDTH)],
]


class SecondarySelectWidth(Struct, omit_defaults=True, forbid_unknown_fields=True):
    """
    Column widths of a dt="secondary-select" or dt="secondary-select-compact"
    popup, in input box widths

    The option column is one input box wide, the group column gets 0.65 of it
    as compensation for CJK labels. A column left at its default is omitted
    by omit_defaults, so only the configured columns are written to the
    frontend.
    """
    group: _WIDTH_NUMBER = 0.65
    option: _WIDTH_NUMBER = 1


def validate_secondary_select_width(width):
    """
    Validate and normalize the "width" of a dt="secondary-select" or
    dt="secondary-select-compact"

    A dict is converted to SecondarySelectWidth and encoded through msgpack,
    where omit_defaults drops the columns left at their defaults, so only the
    configured columns remain. An all-default width decodes back to an empty
    dict. A scalar is validated as a single width and kept as is: the frontend
    reads it as the option column width and keeps the default group column. A
    scalar equal to the default option width also returns an empty dict.

    Args:
        width (Any): Width as written in yaml

    Returns:
        dict | int | float: Normalized width for the frontend, a dict only
            carries the configured columns and is empty when all are default

    Raises:
        DefinitionError: The width does not match SecondarySelectWidth, has an
            unknown column, a non numeric value, or a value outside 0.05~5
    """
    try:
        converted = msgspec.convert(width, Union[SecondarySelectWidth, _WIDTH_NUMBER])
    except msgspec.ValidationError as e:
        raise DefinitionError(f'"width" is invalid, {e}')
    if isinstance(converted, SecondarySelectWidth):
        # Encode with omit_defaults and decode back to plain builtins
        return msgspec.msgpack.decode(msgspec.msgpack.encode(converted))
    # A scalar sets only the option column, check it through the model so the
    # default option width is omitted in the same way as a dict
    if not msgspec.msgpack.decode(msgspec.msgpack.encode(SecondarySelectWidth(option=converted))):
        return {}
    return converted


# Width range of a dt="select" or dt="select-compact" popup, relative to its
# trigger width: the popup can only grow, so 1 is both the minimum and the
# default
SELECT_MIN_WIDTH = 1
SELECT_MAX_WIDTH = 5
_SELECT_WIDTH_NUMBER = Union[
    Annotated[int, msgspec.Meta(ge=SELECT_MIN_WIDTH, le=SELECT_MAX_WIDTH)],
    Annotated[float, msgspec.Meta(ge=SELECT_MIN_WIDTH, le=SELECT_MAX_WIDTH)],
]


def validate_select_width(width):
    """
    Validate and normalize the "width" of a dt="select" or dt="select-compact"

    The popup is one column wide, so the width is a single number in input box
    widths relative to the trigger width. A popup can not be narrower than its
    trigger, so a width below 1 is rejected instead of shrinking the popup.

    Args:
        width (Any): Width as written in yaml

    Returns:
        int | float: Normalized width for the frontend, 1 when it is the
            default trigger width

    Raises:
        DefinitionError: The width is not a number, or outside 1~5
    """
    try:
        return msgspec.convert(width, _SELECT_WIDTH_NUMBER)
    except msgspec.ValidationError as e:
        raise DefinitionError(f'"width" is invalid, {e}')
