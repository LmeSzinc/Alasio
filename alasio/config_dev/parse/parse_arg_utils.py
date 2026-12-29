"""
Validators of the literal items of an arg, of its "option" list and of the range
constraints

Kept next to parse_args.py instead of inside it, so the option semantics (the
scalar literal datatypes vs the ordered subset of dt="filter-order") and the
range semantics stay readable in one place. The filter datatypes have validators
of their own, see parse_filter_utils.py.
"""

from collections import Counter
from typing import Any

from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError

# Define which "dt" is literal type
# Example:
#   {'dt': 'select'} is a literal in python: Literal["option-A", "option-B"]
#   {'dt': 'filter-order'} is a tuple of the literal: Tuple[Literal["option-A", "option-B"], ...]
#     a "dt" in TYPE_ARG_TUPLE wraps the literal into a tuple
# The value of a literal datatype is an item of "option", it is never a number,
# so these datatypes have no range at all.
TYPE_ARG_LITERAL = frozenset((
    'static',
    'select', 'select-compact',
    'radio',
    'secondary-select', 'secondary-select-compact',
    'filter-order', 'filter-order-select', 'filter-order-select-group',
    'filter-order-pair', 'filter-order-group',
))

# Define which "dt" is an optional input: a base input datatype plus an "enable"
# flag. The stored value is {"enable": bool, "value": inner} and the inner value
# keeps the semantics of the base datatype: the range / length / pattern
# constraints of the arg apply to it, and it is validated even while the arg is
# disabled, because it is stored and can be enabled again.
# key: optional dt, value: the base dt whose value it wraps
TYPE_ARG_OPTIONAL = {
    'input-optional': 'input',
    'input-line-optional': 'input-line',
    'input-int-optional': 'input-int',
    'input-float-optional': 'input-float',
}

# Msgspec range constraints of an arg, in the order they are reported
# key: constraint key of ArgData, value: whether the boundary value itself is allowed
RANGE_CONSTRAINT = (
    ('gt', False),
    ('ge', True),
    ('lt', False),
    ('le', True),
)


def validate_literal_item(item: Any) -> None:
    """
    Validate an item of a literal datatype

    The items of "option" are python literal items. Only the types supported by
    msgspec's typing.Literal are accepted: None, bool, int and str. float and
    bytes are rejected, they are not supported by msgspec.

    Args:
        item (Any): Item to validate

    Raises:
        DefinitionError:
    """
    # type() is exact, so bool and int stay distinct even though bool is an int subclass
    if type(item) in (type(None), bool, int, str):
        return
    raise DefinitionError(f'Value of "{item}" must be None/bool/int/str')


def _literal_key(item):
    """
    Build a type aware key of a literal item

    The type is part of the key, because python considers True == 1, which
    would make a bool value match an int option.

    Args:
        item (Any): A validated literal item, hashable

    Returns:
        tuple: (type, value)
    """
    return type(item), item


def validate_option(option: list, value: Any) -> None:
    """
    Validate "option" and the default value of the scalar datatypes

    The option must be a list (a non-iterable one, e.g. `option: 1` written by
    mistake, can not even be traversed), the default value must be one of the
    options and no option may repeat. Items are python literal items, the type
    is part of the identity: `True` is not the int option `1`.

    Args:
        option (list): Option list of the arg
        value (Any): Default value of the arg

    Raises:
        DefinitionError:
    """
    if not isinstance(option, list):
        raise DefinitionError('"option" must be a list')
    if not option:
        raise DefinitionError('"option" is empty')

    counts = Counter()
    option_keys = set()
    for item in option:
        validate_literal_item(item)
        counts[item] += 1
        option_keys.add(_literal_key(item))

    validate_literal_item(value)
    if _literal_key(value) not in option_keys:
        raise DefinitionError(f'Default value "{value}" is not in "option"')
    for item, count in counts.items():
        if count > 1:
            raise DefinitionError(f'"option" has duplicate value "{item}"')


def _iter_range_constraint(arg):
    """
    Iterate over the range constraints set on an arg

    Args:
        arg (ArgData): Arg to inspect

    Yields:
        tuple: (key, bound, inclusive) of each set constraint, in
            RANGE_CONSTRAINT order
    """
    for key, inclusive in RANGE_CONSTRAINT:
        bound = getattr(arg, key)
        if bound is not UNSET:
            yield key, bound, inclusive


def has_range_constraint(arg):
    """
    Check whether an arg sets any range constraint

    Args:
        arg (ArgData): Arg to inspect

    Returns:
        bool: True if gt / ge / lt / le is set
    """
    return any(getattr(arg, key) is not UNSET for key, _ in RANGE_CONSTRAINT)


def validate_range_default(arg):
    """
    Validate the range constraints of an arg and its default value

    The constraints are plain fields of ArgData, msgspec applies them to the
    generated model annotation only, never to the default value, so an out of
    range default would be generated into the model and only fail when a config
    is loaded. A literal datatype has no numeric range at all, its value is an
    item of "option", see validate_option().

    Args:
        arg (ArgData): Arg to validate

    Raises:
        DefinitionError: A literal datatype has range constraints, a constraint
            is set on a non numeric value, the constraints exclude each other,
            or the default value is out of range
    """
    constraints = list(_iter_range_constraint(arg))
    if not constraints:
        return
    if arg.dt in TYPE_ARG_LITERAL:
        key = constraints[0][0]
        raise DefinitionError(
            f'datatype "{arg.dt}" is a literal, it must not have range constraint "{key}"')
    # Range constraints are numeric, a str / bool / tuple / datetime value can
    # not be compared with a bound
    # The range constraints of an optional input bound its inner value, the
    # enable flag is a bool and is never compared with a bound
    value = arg.value['value'] if arg.dt in TYPE_ARG_OPTIONAL else arg.value
    if type(value) not in (int, float):
        key = constraints[0][0]
        raise DefinitionError(
            f'Range constraint "{key}" requires a numeric default value, got {value!r}')

    lower = [item for item in constraints if item[0] in ('gt', 'ge')]
    upper = [item for item in constraints if item[0] in ('lt', 'le')]
    # The largest lower bound and the smallest upper bound are the effective
    # ones, an exclusive bound wins a tie because it excludes the boundary value
    lower = max(lower, key=lambda item: (item[1], item[0] == 'gt')) if lower else None
    upper = min(upper, key=lambda item: (item[1], item[0] == 'le')) if upper else None

    if lower is not None and upper is not None:
        low_key, low, low_inclusive = lower
        high_key, high, high_inclusive = upper
        if low > high or (low == high and not (low_inclusive and high_inclusive)):
            raise DefinitionError(
                f'Range is empty: {low_key}={low!r} and {high_key}={high!r}')

    # The bounds do not exclude each other, so a value out of range violates
    # exactly one side
    violated = None
    if lower is not None:
        key, bound, inclusive = lower
        if value < bound or (value == bound and not inclusive):
            violated = (key, bound)
    if violated is None and upper is not None:
        key, bound, inclusive = upper
        if value > bound or (value == bound and not inclusive):
            violated = (key, bound)
    if violated is not None:
        key, bound = violated
        raise DefinitionError(f'Default value {value!r} violates {key}={bound!r}')
