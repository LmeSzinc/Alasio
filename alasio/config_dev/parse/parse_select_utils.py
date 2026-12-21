"""
Widths of the dt="secondary-select" and dt="secondary-select-compact" popup
columns

The width model is a msgspec Struct, so unknown keys, wrong types and values
outside 0.05~5 are rejected by msgspec instead of manual checks. A width is
relative to one input box width (1 = one input box): a dict names the group and
option columns, a scalar sets the option column width and keeps the group
default. Other datatypes leave "width" untouched, see ArgData.width. The
width dict omits the columns left at their defaults, an unset or all-default
width is not stored in the arg data: the frontend falls back to the default
column widths for the missing ones.
"""

from math import ceil
from typing import Union

import msgspec
from msgspec import Struct
from typing_extensions import Annotated

from alasio.config_dev.parse.base import DefinitionError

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
