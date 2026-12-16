"""
Widths of the dt="secondary-select" popup columns

The width model is a msgspec Struct, so unknown keys, wrong types and values
outside 0~5 are rejected by msgspec instead of manual checks. A width is
relative to one input box width (1 = one input box): a dict names the group and
option columns, a scalar sets the option column width and keeps the group
default. Other datatypes leave "width" untouched, see ArgData.width.
"""

from typing import Union

import msgspec
from msgspec import Struct
from typing_extensions import Annotated

from alasio.config_dev.parse.base import DefinitionError

# Width range in input box widths
MIN_WIDTH = 0
MAX_WIDTH = 5
_WIDTH_NUMBER = Union[
    Annotated[int, msgspec.Meta(ge=MIN_WIDTH, le=MAX_WIDTH)],
    Annotated[float, msgspec.Meta(ge=MIN_WIDTH, le=MAX_WIDTH)],
]


class SecondarySelectWidth(Struct, forbid_unknown_fields=True):
    """
    Column widths of a dt="secondary-select" popup, in input box widths

    The option column is one input box wide, the group column gets 0.65 of it
    as compensation for CJK labels.
    """
    group: _WIDTH_NUMBER = 0.65
    option: _WIDTH_NUMBER = 1


SECONDARY_SELECT_DEFAULT_WIDTH = msgspec.to_builtins(SecondarySelectWidth())


def validate_secondary_select_width(width):
    """
    Validate and normalize the "width" of a dt="secondary-select"

    A dict is converted to SecondarySelectWidth, filling missing columns with
    the defaults. A scalar is validated as a single width and kept as is: the
    frontend reads it as the option column width and keeps the default group
    column.

    Args:
        width (Any): Width as written in yaml

    Returns:
        dict | int | float: Normalized width for the frontend

    Raises:
        DefinitionError: The width does not match SecondarySelectWidth, has an
            unknown column, a non numeric value, or a value outside 0~5
    """
    try:
        converted = msgspec.convert(width, Union[SecondarySelectWidth, _WIDTH_NUMBER])
    except msgspec.ValidationError as e:
        raise DefinitionError(f'"width" is invalid, {e}')
    if isinstance(converted, SecondarySelectWidth):
        return msgspec.to_builtins(converted)
    return converted
