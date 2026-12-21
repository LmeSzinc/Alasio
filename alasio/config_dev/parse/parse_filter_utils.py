"""
Validators of the dt="filter-order" and dt="filter-regex" families

Kept apart from parse_arg_utils.py, which holds the literal items, the "option"
list and the range constraints of an arg: the four ordered filter datatypes and
the pattern decoded one share the separators, the item characters and the level
tables below, and nothing of that is used by the other datatypes.
"""

import re
from collections import Counter
from typing import Any, Dict, List, Union

import msgspec
from msgspec import UNSET, Struct, UnsetType
from typing_extensions import Annotated

from alasio.base.filter import FILTER_ORDER_SEPARATOR
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_arg_utils import _literal_key, validate_literal_item

# Define which "dt" is an ordered list of items, see validate_filter_order()
TYPE_ARG_FILTER_ORDER = frozenset((
    'filter-order', 'filter-order-select', 'filter-order-select-group',
    'filter-order-pair', 'filter-order-group',
))

# Define which "dt" decodes its items with a "pattern", see validate_filter_regex()
TYPE_ARG_FILTER_REGEX = frozenset((
    'filter-regex',
))

# Separators of a dt="filter-order" value. An item is written
# "{item}-{option}", the items of a value are separated by ">" (`item-A > item-B`).
# FILTER_ORDER_SEPARATOR is defined in alasio.base.filter, it is shared with the
# runtime splitter of the item. A primary item of an arg with secondary options
# can not hold either of them, a secondary option can hold the level separator
# (the item is split on its first one, so "PlateT4-gun-x" is the item "PlateT4"
# with the option "gun-x") but never the list one.
FILTER_ORDER_LIST_SEPARATOR = '>'


def _validate_filter_order_item_chars(item, where, check_separator=True):
    """
    Validate the characters of a dt="filter-order" item

    ">" separates the items of a value, "-" separates the levels of an item, so
    neither may appear where the parser would read it as a separator. A
    secondary option may contain the level separator (the split takes the first
    one only), a primary item may not. An arg without secondary options is never
    split, so its items may contain the level separator.

    Args:
        item (str): Primary item or secondary option to check
        where (str): Location of the item, for the error message
        check_separator (bool): True for a primary item of an arg that declares
            secondary options, it must not hold the level separator

    Raises:
        DefinitionError:
    """
    if FILTER_ORDER_LIST_SEPARATOR in item:
        raise DefinitionError(
            f'{where} "{item}" must not contain "{FILTER_ORDER_LIST_SEPARATOR}", '
            'it separates the items of the value')
    if check_separator and FILTER_ORDER_SEPARATOR in item:
        raise DefinitionError(
            f'{where} "{item}" must not contain "{FILTER_ORDER_SEPARATOR}", '
            'it separates the secondary option')


def expand_filter_order_items(option, option_dict=None):
    """
    Expand "option" and "option_dict" into the legal items of a two level
    dt="filter-order-select", dt="filter-order-select-group" or
    dt="filter-order-pair"

    An item without a secondary option stays itself, an item with one becomes
    every "{item}-{option}" combination. The expanded items are the literal of
    the generated model, so msgspec checks that a stored value holds a primary
    item with one of its own secondary options, not just two legal parts.

    Args:
        option (list): Primary items of the arg
        option_dict (dict): Secondary options of each primary item, None or an
            empty dict means no item has a secondary option

    Returns:
        list[str]: Legal items, in "option" order, the secondary options of an
            item following it
    """
    option_dict = option_dict or {}
    items = []
    for item in option:
        options = option_dict.get(item, None)
        if options:
            items.extend(f'{item}{FILTER_ORDER_SEPARATOR}{o}' for o in options)
        else:
            items.append(item)
    return items


def expand_filter_order_group_items(option_group):
    """
    Expand "option_group" into the flat items it groups

    The "option_group" of dt="filter-order-group" maps a display group to the
    options themselves, the "option_group" of dt="filter-order-select-group"
    maps a display group to the primary items. Either way the flat list is the
    item universe of the arg, in group order and then the order inside a group.
    The group names are labels of the editor and never enter the value.

    Args:
        option_group (dict): Display groups, {group: [item, ...]}

    Returns:
        list[str]: The items of every group, flattened
    """
    items = []
    for options in option_group.values():
        items.extend(options)
    return items


def _validate_filter_order_option_group(option_group):
    """
    Validate "option_group" of a grouped filter-order datatype

    "option_group" maps a display group name to the items of the group. The
    group name labels the group in the editor and never enters the value; the
    members are the items of the arg, each one belonging to exactly one group.
    The flat member list is what the other validators read as the items of the
    arg.

    Args:
        option_group (Any): The "option_group" as written in the yaml

    Returns:
        list[str]: The members of every group, in group order and member order

    Raises:
        DefinitionError:
    """
    if not isinstance(option_group, dict):
        raise DefinitionError('"option_group" must be a dict')
    if not option_group:
        raise DefinitionError('"option_group" is empty')
    items = []
    seen = {}
    for group, options in option_group.items():
        if type(group) is not str or not group:
            raise DefinitionError(f'"option_group" key "{group}" is not a non-empty str')
        if not isinstance(options, list):
            raise DefinitionError(f'"option_group" value of "{group}" must be a list')
        if not options:
            raise DefinitionError(f'"option_group" value of "{group}" is empty')
        for item in options:
            if type(item) is not str:
                raise DefinitionError(f'"option_group" item "{item}" must be a str')
            if item in seen:
                raise DefinitionError(f'"option_group" has duplicate item "{item}"')
            seen[item] = group
            items.append(item)
    return items


def _validate_filter_order_item_option_collision(option, option_dict):
    """
    Validate that no primary item shares its name with a secondary option

    "option_i18n" is one flat table by name, so a primary item and a secondary
    option of the same arg may not share a name. A secondary option may still
    repeat under different primary items ("red" of BookT3 and BookT2), it is
    the same role and the same label.

    Args:
        option (list): Primary items of the arg, already validated
        option_dict (dict): Secondary options of each primary item, already
            validated

    Raises:
        DefinitionError:
    """
    secondary_items = {item for options in option_dict.values() for item in options}
    for item in option:
        if item in secondary_items:
            raise DefinitionError(
                f'"option" item "{item}" is also an option in "option_dict"')


def _validate_filter_order_option_group_collisions(option_group, option_dict=None, dt=None):
    """
    Validate that the display group names do not collide with item names

    The group names, the primary items and the secondary options share the flat
    "option_i18n" table of the arg, so the three roles may not share a name.

    Args:
        option_group (dict): Display groups, already validated
        option_dict (dict): Secondary options of each primary item, already
            validated, None for dt="filter-order-group"
        dt (str): Datatype, for the error message of the item collision

    Raises:
        DefinitionError:
    """
    members = set(expand_filter_order_group_items(option_group))
    secondary_items = (
        {item for options in option_dict.values() for item in options}
        if option_dict else set()
    )
    for group in option_group:
        if group in members:
            if dt == 'filter-order-group':
                raise DefinitionError(
                    f'"option_group" group name "{group}" is also an option')
            raise DefinitionError(
                f'"option_group" group name "{group}" is also an item in "option"')
        if group in secondary_items:
            raise DefinitionError(
                f'"option_group" group name "{group}" is also an option in "option_dict"')


def _validate_filter_order_option_dict(option, option_dict):
    """
    Validate "option_dict" of the two level filter-order datatypes

    "option_dict" maps a primary item to the secondary options it offers. A
    primary item with an entry must be used with one of them, an item without
    an entry has no secondary option at all. Both sides become part of a
    composite item, so they must be str; the character rules are checked here
    for the options and by _validate_filter_order_option() for the items.

    Args:
        option (list): Primary items of the arg, already validated
        option_dict (Any): The "option_dict" as written in the yaml

    Raises:
        DefinitionError:
    """
    if not isinstance(option_dict, dict):
        raise DefinitionError('"option_dict" must be a dict')
    primary_items = set()
    for item in option:
        if type(item) is not str:
            raise DefinitionError(
                f'"option" item "{item}" must be a str if "option_dict" is defined')
        primary_items.add(item)

    for primary, options in option_dict.items():
        if type(primary) is not str:
            raise DefinitionError(f'"option_dict" key "{primary}" must be a str')
        if primary not in primary_items:
            raise DefinitionError(f'"option_dict" key "{primary}" is not in "option"')
        if not isinstance(options, list):
            raise DefinitionError(f'"option_dict" value of "{primary}" must be a list')
        if not options:
            raise DefinitionError(f'"option_dict" value of "{primary}" is empty')
        counts = Counter()
        for option_item in options:
            if type(option_item) is not str:
                raise DefinitionError(f'"option_dict" item "{option_item}" must be a str')
            _validate_filter_order_item_chars(
                option_item, f'"option_dict" item of "{primary}"', check_separator=False)
            counts[option_item] += 1
        for option_item, count in counts.items():
            if count > 1:
                raise DefinitionError(
                    f'"option_dict" value of "{primary}" has duplicate item "{option_item}"')


def _validate_filter_order_option(option, secondary):
    """
    Validate the "option" list of a filter-order datatype

    The list separator is rejected for every filter-order: the value is split on
    it either way and a stray one would be read as a separator at runtime. The
    level separator is only a problem when the arg declares secondary options:
    an arg without them never splits an item, and "Fleet-1" is a legal item
    name there.

    Args:
        option (list): Option list of the arg
        secondary (bool): True when the arg declares "option_dict"

    Returns:
        set: Type aware keys of the items, see _literal_key()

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
        if type(item) is str:
            _validate_filter_order_item_chars(item, '"option" item', check_separator=secondary)
        counts[item] += 1
        option_keys.add(_literal_key(item))
    for item, count in counts.items():
        if count > 1:
            raise DefinitionError(f'"option" has duplicate value "{item}"')
    return option_keys


def _normalize_filter_order_value(value, dt='filter-order'):
    """
    Check the type of a filter-order default value

    Args:
        value (Any): Default value of the arg
        dt (str): Datatype, for the error message

    Returns:
        tuple: The value as a tuple

    Raises:
        DefinitionError:
    """
    if type(value) not in (list, tuple):
        raise DefinitionError(f'Value of "{dt}" datatype must be a list, got "{value}"')
    return tuple(value)


def _validate_filter_order_option_command(option_command, option):
    """
    Validate "option_command" of a filter-order datatype

    A command is an entry of the value that carries no item at all, like the
    "shortest" of a commission filter. It is written as itself, so it can not
    hold a separator, and it must not be an item of "option" either, otherwise
    a stored value would be ambiguous.

    Args:
        option_command (Any): The "option_command" as written in the yaml, None for none
        option (list): Primary items of the arg, already validated

    Returns:
        tuple[str]: The validated commands

    Raises:
        DefinitionError:
    """
    if option_command is None:
        return ()
    if not isinstance(option_command, list):
        raise DefinitionError('"option_command" must be a list')
    option_items = set(option)
    counts = Counter()
    for command in option_command:
        if type(command) is not str:
            raise DefinitionError(f'"option_command" item "{command}" must be a str')
        if not command:
            raise DefinitionError('"option_command" item must not be empty')
        if FILTER_ORDER_SEPARATOR in command or FILTER_ORDER_LIST_SEPARATOR in command:
            raise DefinitionError(
                f'"option_command" item "{command}" must not contain "{FILTER_ORDER_SEPARATOR}" '
                f'or "{FILTER_ORDER_LIST_SEPARATOR}"')
        if command in option_items:
            raise DefinitionError(f'"option_command" item "{command}" is in "option"')
        counts[command] += 1
    for command, count in counts.items():
        if count > 1:
            raise DefinitionError(f'"option_command" has duplicate item "{command}"')
    return tuple(option_command)


def _validate_filter_order_levels(value, option, option_dict, dt, unique, option_command=()):
    """
    Validate the default value of a two level filter-order datatype

    Args:
        value (Any): Default value of the arg
        option (list): Primary items of the arg, already validated
        option_dict (dict): Secondary options of each primary item, already
            validated
        dt (str): Datatype, for the error message
        unique (str): "item" when a primary item may be used once, "pair" when
            the whole "{item}-{option}" is the identity
        option_command (tuple): Entries that carry no item, see
            _validate_filter_order_option_command()

    Raises:
        DefinitionError:
    """
    value = _normalize_filter_order_value(value, dt)
    command_items = set(option_command)
    primary_items = set(option)
    used = Counter()
    for item in value:
        if type(item) is not str:
            raise DefinitionError(
                f'Value of "{dt}" datatype must be a str if "option_dict" is defined, '
                f'got "{item}"')
        if item in command_items:
            used[item] += 1
            continue
        primary, sep, secondary = item.partition(FILTER_ORDER_SEPARATOR)
        if not primary or (sep and not secondary):
            raise DefinitionError(
                f'Default value "{item}" is not a valid item, expected "item" or '
                f'"item{FILTER_ORDER_SEPARATOR}option"')
        if primary not in primary_items:
            raise DefinitionError(f'Default value "{item}" is not in "option"')
        options = option_dict.get(primary, None)
        if options:
            if not sep:
                raise DefinitionError(
                    f'Default value "{primary}" must specify its secondary option')
            if secondary not in options:
                raise DefinitionError(
                    f'Default value "{item}" is not a valid item of "{primary}"')
        elif sep:
            raise DefinitionError(
                f'Default value "{item}" is not a valid item of "{primary}"')
        used[primary if unique == 'item' else item] += 1
    for key, count in used.items():
        if count > 1:
            if unique == 'item':
                raise DefinitionError(f'Default value has duplicate item "{key}"')
            raise DefinitionError(f'Default value has duplicate value "{key}"')


def validate_filter_order(option: list, value: Any) -> None:
    """
    Validate "option" and the default value of dt="filter-order"

    "option" is the universe of items the frontend editor can add, the value
    is an ordered subset of it: every item of the value must be defined in
    "option", and neither "option" nor the value may repeat an item.
    The items are python literal items, like the options of the other datatypes,
    the type is part of the identity: `True` is not the int option `1`.

    Args:
        option (list): Option list of the arg
        value (Any): Default value of the arg, a tuple of items

    Raises:
        DefinitionError:
    """
    option_keys = _validate_filter_order_option(option, secondary=False)
    value = _normalize_filter_order_value(value)

    value_counts = Counter()
    for item in value:
        validate_literal_item(item)
        if _literal_key(item) not in option_keys:
            raise DefinitionError(f'Default value "{item}" is not in "option"')
        value_counts[item] += 1
    for item, count in value_counts.items():
        if count > 1:
            raise DefinitionError(f'Default value has duplicate value "{item}"')


def validate_filter_order_select(option: list, value: Any, option_dict: Any) -> None:
    """
    Validate dt="filter-order-select", a two level filter-order

    The primary item is the identity: it is used once, carrying one of its own
    secondary options as "{item}-{option}", or without one when it declares
    none. Two rows can not hold the same primary item, see
    validate_filter_order_pair() for the datatype that allows it.

    Args:
        option (list): Primary items of the arg
        value (Any): Default value of the arg
        option_dict (Any): Secondary options of each primary item

    Raises:
        DefinitionError:
    """
    _validate_filter_order_option(option, secondary=True)
    _validate_filter_order_option_dict(option, option_dict)
    _validate_filter_order_item_option_collision(option, option_dict)
    _validate_filter_order_levels(
        value, option, option_dict, dt='filter-order-select', unique='item')


def validate_filter_order_select_group(option_group: Any, value: Any, option_dict: Any) -> None:
    """
    Validate dt="filter-order-select-group", a grouped two level filter-order

    "option_group" maps a display group to the primary items of the arg, the
    group names only order and label the unused column of the editor and never
    enter the value. "option_dict" maps a primary item to its secondary options
    and the value is the same "item-option" as dt="filter-order-select", a
    primary item being the identity and used once.

    Args:
        option_group (Any): Display groups, {group: [primary item, ...]}
        value (Any): Default value of the arg
        option_dict (Any): Secondary options of each primary item

    Raises:
        DefinitionError:
    """
    option = _validate_filter_order_option_group(option_group)
    _validate_filter_order_option(option, secondary=True)
    _validate_filter_order_option_dict(option, option_dict)
    _validate_filter_order_option_group_collisions(option_group, option_dict)
    _validate_filter_order_item_option_collision(option, option_dict)
    _validate_filter_order_levels(
        value, option, option_dict, dt='filter-order-select-group', unique='item')


def _validate_filter_order_group_levels(value, option, dt, option_command=()):
    """
    Validate the default value of dt="filter-order-group"

    Every entry of the value is an option itself, without its group, or one
    of "option_command". An option appears at most once.

    Args:
        value (Any): Default value of the arg
        option (list): Options of the arg, already validated through
            "option_group"
        dt (str): Datatype, for the error message
        option_command (tuple): Entries that carry no option, see
            _validate_filter_order_option_command()

    Raises:
        DefinitionError:
    """
    value = _normalize_filter_order_value(value, dt)
    legal_items = set(option)
    command_items = set(option_command)
    used = Counter()
    for item in value:
        if type(item) is not str:
            raise DefinitionError(
                f'Value of "{dt}" datatype must be a str, got "{item}"')
        if item in command_items:
            used[item] += 1
            continue
        if item not in legal_items:
            raise DefinitionError(f'Default value "{item}" is not a valid option')
        used[item] += 1
    for key, count in used.items():
        if count > 1:
            raise DefinitionError(f'Default value has duplicate value "{key}"')


def validate_filter_order_pair(option: list, value: Any, option_dict: Any, option_command: Any = None) -> None:
    """
    Validate dt="filter-order-pair", a two level filter-order

    The whole "{item}-{option}" is the identity: several options of one primary
    item may coexist ("UrgentCube-1:30" and "UrgentCube-3" of the same shop
    family), each one appears once. Entries of "option_command" are written as
    themselves and take part in the uniqueness check.

    Args:
        option (list): Primary items of the arg
        value (Any): Default value of the arg
        option_dict (Any): Secondary options of each primary item
        option_command (Any): Entries that carry no item, None for none

    Raises:
        DefinitionError:
    """
    _validate_filter_order_option(option, secondary=True)
    _validate_filter_order_option_dict(option, option_dict)
    _validate_filter_order_item_option_collision(option, option_dict)
    option_command = _validate_filter_order_option_command(option_command, option)
    _validate_filter_order_levels(
        value, option, option_dict, dt='filter-order-pair', unique='pair', option_command=option_command)


def validate_filter_order_group(option_group: Any, value: Any, option_command: Any = None) -> None:
    """
    Validate dt="filter-order-group", an option order grouped for display

    "option_group" maps a display group to the options themselves. Group names
    only order and label the unused column of the editor and never enter the
    value; the value holds the option itself instead of the composite
    "{item}-{option}": "red" rather than "BookT3-red". Options must be unique
    across groups, so a stored option maps back to one group; see
    validate_filter_order_pair() for the composite datatype that allows the
    same option in several groups. Entries of "option_command" are written as
    themselves and take part in the uniqueness check.

    Args:
        option_group (Any): Display groups, {group: [option, ...]}
        value (Any): Default value of the arg
        option_command (Any): Entries that carry no option, None for none

    Raises:
        DefinitionError:
    """
    option = _validate_filter_order_option_group(option_group)
    _validate_filter_order_option(option, secondary=False)
    _validate_filter_order_option_group_collisions(option_group, dt='filter-order-group')
    option_command = _validate_filter_order_option_command(option_command, option)
    for command in option_command:
        if command in option_group:
            raise DefinitionError(f'"option_command" item "{command}" is in "option_group"')
    _validate_filter_order_group_levels(
        value, option, dt='filter-order-group', option_command=option_command)


# A javascript named group "(?<name>" is "(?P<name>" in python. A lookbehind
# starts with "(?<=" or "(?<!", so the group name is what tells them apart
FILTER_REGEX_JS_GROUP = re.compile(r'\(\?<(?=[A-Za-z_])')


def to_python_pattern(pattern):
    """
    Convert the javascript named groups of a pattern back to python

    The pattern of a dt="filter-regex" is stored in the javascript syntax, so
    the frontend can decode the items with it; python spells a named group
    "(?P<name>...)". The two dialects are the same for the patterns a filter
    uses, so only the group syntax is converted.

    Args:
        pattern (str): Pattern in javascript syntax

    Returns:
        str: The same pattern in python syntax
    """
    return FILTER_REGEX_JS_GROUP.sub('(?P<', pattern)


def filter_item_pattern(pattern, option_command=()):
    """
    The regex every item of a dt="filter-regex" value has to match

    A stored item is a level predicate decoded by "pattern", or one of the
    commands of the arg, which carry no level. The generated model constrains
    every item with this regex, so a value the pattern can not read is reported
    when a config is loaded, instead of silently never matching.

    The regex is anchored: msgspec applies a pattern anywhere in the value, an
    unanchored one would accept "S9-XX-1" because its head "S9" matches.

    Args:
        pattern (str): "pattern" of the arg, in javascript syntax
        option_command (iterable[str]): Commands of the arg, they are literals

    Returns:
        str: The anchored python regex
    """
    alternatives = [to_python_pattern(pattern)]
    alternatives.extend(re.escape(command) for command in option_command or ())
    if len(alternatives) == 1:
        return f'^(?:{alternatives[0]})$'
    body = '|'.join(f'(?:{alternative})' for alternative in alternatives)
    return f'^(?:{body})$'


# A level name becomes the name of a regex group, so it is a plain identifier
FILTER_REGEX_LEVEL_NAME = r'^[A-Za-z_][A-Za-z0-9_]*$'


class FilterRegexEntry(Struct, omit_defaults=True, forbid_unknown_fields=True):
    """
    One entry of the candidate table of a dt="filter-regex" level

    The table of a level is a dict when its candidates depend on the levels
    before it: the key is the prefix written as a value of this arg, and the
    entry may declare its own "match" (a key of a different level count, e.g.
    "S9-E" next to "E"). The shape is checked by msgspec, the semantics by
    _validate_filter_regex_entries().
    """
    # Levels the entry is keyed by, absent for the match of the level
    option: List[str]
    match: Union[str, List[str], None, UnsetType] = UNSET


class FilterRegexLevel(Struct, omit_defaults=True, forbid_unknown_fields=True):
    """
    One level of a dt="filter-regex"

    "option" is a list when the candidates do not depend on the levels before
    this one (the whole level is one dropdown), and a dict of entries keyed by
    the prefix when they do. The shape is checked by msgspec, the semantics by
    _normalize_filter_regex_levels().
    """
    # The name is the name of a group of "pattern", so it has to be an identifier
    name: Annotated[str, msgspec.Meta(pattern=FILTER_REGEX_LEVEL_NAME)]
    option: Union[List[str], Dict[str, Union[List[str], FilterRegexEntry]]]
    # Levels the table is keyed by, absent for every level before this one
    match: Union[str, List[str], None, UnsetType] = UNSET


def _compile_filter_regex_pattern(pattern):
    """
    Compile "pattern" of a dt="filter-regex" and convert it for javascript

    The pattern is the decoder of a stored item: one named group per level, the
    whole item matched. The frontend decodes with the same pattern, and
    javascript spells a named group "(?<name>...)", so the python form is
    converted once here and the stored pattern is the javascript one.

    Args:
        pattern (Any): The "pattern" as written in the yaml

    Returns:
        tuple: (compiled python pattern, the same pattern for javascript)

    Raises:
        DefinitionError:
    """
    if type(pattern) is not str:
        raise DefinitionError('"pattern" must be a str')
    try:
        compiled = re.compile(pattern)
    except re.error as e:
        raise DefinitionError(f'"pattern" is not a valid regex, {e}')
    if not compiled.groupindex:
        raise DefinitionError('"pattern" must have named groups, one per level')
    js_pattern = pattern.replace('(?P<', '(?<')
    if '(?P' in js_pattern:
        raise DefinitionError(
            '"pattern" must decode by its named groups only, "(?P=name)" is not supported')
    # The generated model constrains the items with the python form of the
    # pattern, so the conversion has to be reversible
    if to_python_pattern(js_pattern) != pattern:
        raise DefinitionError('"pattern" contains a "(?<" that is not a named group')
    return compiled, js_pattern


def _decode_filter_regex(pattern, text):
    """
    Decode one item of a dt="filter-regex" into its level values

    Args:
        pattern (re.Pattern): Compiled "pattern"
        text (str): Item of the value

    Returns:
        dict[str, str]: {level name: value} of every group of the pattern, an
            unset group is an empty str; None when the pattern does not read
            the whole item
    """
    match = pattern.fullmatch(text)
    if match is None:
        return None
    return {name: value or '' for name, value in match.groupdict().items()}


def _build_filter_regex_items(levels, pattern):
    """
    Every item the level tables let the editor build

    An item is the value of every level, in the declared order, an unset level
    ("any") being the empty string: ("S9", "E", "315") is "S9-E-315". The
    levels are walked in order and an item the level before built stays as it
    is, because a level may always be left unset. The returned dict records the
    value of every level of every item, read by the item itself, and is what the
    default value of the arg is checked against.

    "prefix" groups the items built so far by the key of every table of the
    levels after them: a key is the values of its match joined by the separator,
    so the group of a key is one lookup, whichever levels the key names. The
    tables of a level are normalized from the most specific match to the
    fallback, so an item is extended by the first key its values are written
    with, and a key no item is written with is a definition error, which is the
    reachability check the level tables need.

    A level groups the items it builds once its tables have run: no table of a
    level reads what the level itself builds, so the grouping is one pass over
    the items of the level, never a pass per entry.

    Args:
        levels (list[dict]): Normalized levels, at least two of them
        pattern (re.Pattern): Compiled "pattern"

    Returns:
        dict: The value of every level of every built item, read by the item
            itself

    Raises:
        DefinitionError:
    """
    names = [level['name'] for level in levels]
    separator = FILTER_ORDER_SEPARATOR
    # The matches of the tables of every later level, read by the name of the
    # level they extend: the shapes an item is grouped by, so a later table is
    # one lookup whichever levels its key names. The fallback table of a level is
    # the empty shape and holds every item.
    shapes = {
        level['name']: tuple(dict.fromkeys(
            tuple(table['match'])
            for later in levels[index + 1:]
            for table in later['option']
        ))
        for index, level in enumerate(levels)
    }
    # The value of every level of every item built so far, read by the item
    # itself. Every item holds every name, an unset level holding the empty
    # string, so the values of the dict come out in the declared order. The item
    # of no level only starts the walk, a level may always be left unset.
    collection = {'': dict.fromkeys(names, '')}
    # The items built so far, read by the match of a table and the key it is
    # written with. A level groups every item it builds here, the levels after
    # it only look a group up; the item of no level starts the walk, the
    # fallback of the first level reads it as the empty key.
    prefix = {((), ''): {''}}

    for level in levels:
        name = level['name']
        # The shapes the levels after this one read their keys with: every item
        # of this level is grouped under each of them, so those levels look a
        # group up without knowing which level built the item
        later = shapes[name]
        # The parents are extended by one key only: a level is set at most once,
        # and the tables are walked from the most specific match to the fallback
        taken = set()
        # The items this level builds, grouped into prefix once its tables ran
        built = {}
        # The tables of the level in their normalized order: the most specific
        # match first, the fallback of the level last, and one candidate list
        # per key
        entries = [
            (tuple(table['match']), key, candidates)
            for table in level['option']
            for key, candidates in table['option'].items()
        ]
        for match, key, candidates in entries:
            # The parents the entry holds: the group of its key, or none when no
            # prefix is written with it. The fallback of a level reads the group
            # of the empty key, which is seeded before the walk starts, so a
            # missing group is a key the earlier levels never build
            group = prefix.get((match, key), None)
            held = group - taken if group is not None else ()
            if match and not held:
                written = ', '.join(
                    f'{level_name}={value}'
                    for level_name, value in zip(match, key.split(separator)))
                raise DefinitionError(
                    f'Level "{name}" key "{written}" matches no prefix '
                    'the levels before it build')
            taken.update(held)
            for suboption in candidates:
                # The item of every parent the entry holds, with this level set
                # to the candidate, and the value of every level of it
                built.update({
                    f'{parent}{separator}{suboption}' if parent else suboption:
                    {**collection[parent], name: suboption}
                    for parent in held
                })
        collection.update(built)
        # The level groups every item it built under the shape of every table of
        # the levels after it, one group per shape: those tables are then one
        # lookup per key
        if later:
            for child, values in built.items():
                for shape in later:
                    pair = (shape, separator.join(values[level_name] for level_name in shape))
                    if pair in prefix:
                        prefix[pair].add(child)
                    else:
                        prefix[pair] = {child}

    # The tables may still build an item "pattern" does not decode back to the
    # combination it was built from: the editor would offer a value the generated
    # model rejects
    for item in sorted(collection):
        values = tuple(collection[item].values())
        match = pattern.fullmatch(item)
        if match is not None and tuple(value or '' for value in match.group(*names)) == values:
            continue
        raise DefinitionError(
            f'Level tables build "{item}", which "pattern" does not decode back to '
            f'{list(values)}')
    return collection


def _filter_regex_misfit(collection, names, values):
    """
    The first level of a decoded item the level tables do not offer

    The item is read as the editor reads it: the levels are walked in order and
    the item of the level values set so far has to be one the level tables build.
    The first level that is not names the level to report, and an item that leaves
    a level unset is read with the levels it does set.

    Args:
        collection (dict): The value of every level of every item the level
            tables build, read by the item itself
        names (list[str]): Names of every level, in the declared order
        values (dict[str, str]): Value of every level

    Returns:
        tuple[str, str] | None: (level name, value) of the first level no built
            combination offers, None when the levels of the item are all built
    """
    item = ''
    for name in names:
        value = values[name]
        if not value:
            continue
        item = f'{item}{FILTER_ORDER_SEPARATOR}{value}' if item else value
        if item not in collection:
            return name, value
    return None


def _resolve_filter_regex_match(level_name, match, ancestors):
    """
    Resolve the "match" of a level, or of one entry of its table

    "match" names the levels the candidate table is keyed by, so it may only
    name the levels before this one. None means the default of the level, the
    caller passes it in as ``ancestors``.

    Args:
        level_name (str): Name of the level, for the error message
        match (Any): "match" as written in the yaml, UNSET or None for the default
        ancestors (list[str]): Names of the levels before this one

    Returns:
        tuple[str]: The named levels, in the order of the levels

    Raises:
        DefinitionError:
    """
    if match is UNSET or match is None:
        return tuple(ancestors)
    if type(match) is str:
        match = [match]
    names = set()
    for name in match:
        if name not in ancestors:
            raise DefinitionError(f'Level "{level_name}" match "{name}" is not a previous level')
        if name in names:
            raise DefinitionError(f'Level "{level_name}" match has duplicate level "{name}"')
        names.add(name)
    return tuple(name for name in ancestors if name in names)


def _validate_filter_regex_candidates(level_name, candidates, pattern):
    """
    Validate the candidates of one entry of a level table

    A candidate is one value of this level and of no other level: it is written
    as itself, so decoding it has to give it back. The empty value is not a
    candidate, a level may always be left unset ("any").

    Args:
        level_name (str): Name of the level, for the error message
        candidates (list[str]): The candidate list, its type is checked by msgspec
        pattern (re.Pattern): Compiled "pattern"

    Returns:
        list[str]: The candidates, in the declared order

    Raises:
        DefinitionError:
    """
    values = []
    counts = Counter()
    for value in candidates:
        if not value:
            raise DefinitionError(
                f'Level "{level_name}" candidate must not be empty, '
                'a level that may be unset is always offered as "any"')
        if FILTER_ORDER_SEPARATOR in value or FILTER_ORDER_LIST_SEPARATOR in value:
            raise DefinitionError(
                f'Level "{level_name}" candidate "{value}" must not contain '
                f'"{FILTER_ORDER_SEPARATOR}" or "{FILTER_ORDER_LIST_SEPARATOR}"')
        decoded = _decode_filter_regex(pattern, value)
        if decoded is None or decoded.get(level_name, '') != value:
            raise DefinitionError(
                f'Level "{level_name}" candidate "{value}" is not decoded by "pattern" '
                f'as a "{level_name}" value')
        counts[value] += 1
        values.append(value)
    for value, count in counts.items():
        if count > 1:
            raise DefinitionError(f'Level "{level_name}" has duplicate candidate "{value}"')
    return values


def _validate_filter_regex_entries(level_name, match, option, pattern, names):
    """
    Validate the candidate tables of one level

    The table is written as a list when the candidates do not depend on the
    levels before this one, and as a dict when they do: the key is the prefix
    written as a value of this arg, and the entry may declare its own "match"
    (a key of a different level count, e.g. "S9-E" next to "E"). The entries
    are grouped by their match into one table per match, and the tables are
    returned from the match naming the most levels to the fallback, so the
    caller walks them in priority order. A key is stored as the values of its
    match joined by the separator, the frontend joins the selected values the
    same way and looks the table up. The shape of the input is checked by
    msgspec, this checks the semantics.

    Args:
        level_name (str): Name of the level, for the error message
        match (tuple[str]): Default match of the level
        option (list[str] | dict): "option" of the level, already converted
        pattern (re.Pattern): Compiled "pattern"
        names (list[str]): Names of every level, in the declared order

    Returns:
        list[dict]: Tables, each {"match": tuple, "option": {key: candidates}},
            the table of the most specific match first, the fallback last

    Raises:
        DefinitionError:
    """
    if isinstance(option, list):
        # The candidates of every prefix: the level is edited without looking at
        # the levels before it, so the table is the fallback of the level
        return [{
            'match': (),
            'option': {'': _validate_filter_regex_candidates(level_name, option, pattern)},
        }]
    if not option:
        raise DefinitionError(f'Level "{level_name}" option is empty')

    ancestors = names[:names.index(level_name)]
    # The tables, read by the levels they are keyed by: {match: {key: candidates}}
    tables = {}
    # The written key of every key of a table, read by the match and the values
    # the key decodes to: two written keys that decode alike would replace each
    # other's candidates
    written_keys = {}
    by_size = {}
    for key, value in option.items():
        if isinstance(value, FilterRegexEntry):
            candidates = value.option
            # An entry that declares no match uses the match of its level, a
            # "match: null" says the same thing explicitly
            declared = value.match is not UNSET
            if value.match is UNSET or value.match is None:
                entry_match = match
            else:
                entry_match = _resolve_filter_regex_match(level_name, value.match, ancestors)
        else:
            candidates = value
            declared = False
            entry_match = match

        if key == '':
            # The key of every prefix is the fallback of the level: it is not
            # keyed by anything, whatever the level declares as its match
            if declared and entry_match:
                raise DefinitionError(
                    f'Level "{level_name}" key "" is the table of every prefix, it has no match')
            entry_match = ()
            fragment = ''
        else:
            decoded = _decode_filter_regex(pattern, key)
            if decoded is None:
                raise DefinitionError(
                    f'Level "{level_name}" key "{key}" is not decoded by "pattern"')
            decoded_key = {name: decoded[name] for name in names if decoded[name]}
            if set(decoded_key) != set(entry_match):
                raise DefinitionError(
                    f'Level "{level_name}" key "{key}" decodes to {sorted(decoded_key)}, '
                    f'but its match is {sorted(entry_match)}')
            # The key of the table is the values it decodes to, in the order of
            # the levels, so the lookup needs no parsing of the written key
            fragment = FILTER_ORDER_SEPARATOR.join(decoded_key.values())
            previous = written_keys.get((entry_match, fragment), None)
            if previous is not None:
                raise DefinitionError(
                    f'Level "{level_name}" key "{key}" decodes like "{previous}"')
            written_keys[(entry_match, fragment)] = key

        # Two tables of the same key length must be keyed by the same levels,
        # otherwise the more specific one of them can not be chosen
        size = len(entry_match)
        previous = by_size.setdefault(size, entry_match)
        if previous != entry_match:
            raise DefinitionError(
                f'Level "{level_name}" has two matches of {size} levels: '
                f'{previous and ", ".join(previous) or "empty"} and '
                f'{entry_match and ", ".join(entry_match) or "empty"}')

        table = tables.get(entry_match, None)
        if table is None:
            tables[entry_match] = table = {}
        table[fragment] = _validate_filter_regex_candidates(
            level_name, candidates, pattern)

    return [
        {'match': entry_match, 'option': tables[entry_match]}
        for entry_match in sorted(tables, key=len, reverse=True)
    ]


def _convert_filter_regex_levels(levels):
    """
    Check the shape of a "levels" list with msgspec

    The struct rejects an unknown key, a missing key and a wrong type, so only
    the semantics are left to the code below. A level is converted on its own so
    that an error names the level it belongs to.

    Args:
        levels (Any): "levels" as written in the yaml

    Returns:
        list[FilterRegexLevel]: The converted levels

    Raises:
        DefinitionError:
    """
    if not isinstance(levels, list):
        raise DefinitionError('"levels" must be a list')
    converted = []
    for index, level in enumerate(levels):
        try:
            converted.append(msgspec.convert(level, FilterRegexLevel))
        except msgspec.ValidationError as e:
            name = level.get('name', None) if isinstance(level, dict) else None
            where = f'Level "{name}"' if type(name) is str and name else f'"levels" item {index}'
            raise DefinitionError(f'{where} is invalid, {e}')
    return converted


def _normalize_filter_regex_levels(levels, pattern):
    """
    Validate "levels" of a dt="filter-regex" and normalize it for the frontend

    Args:
        levels (Any): "levels" as written in the yaml, at least two levels: a
            single level filter is a dt="filter-order"
        pattern (re.Pattern): Compiled "pattern"

    Returns:
        list[dict]: Levels, each {"name": str, "option": [table, ...]}, a table
            being {"match": [level name, ...], "option": {key: [candidate, ...]}}
            and a key the values of its match joined by the separator; the
            tables are ordered from the most specific match to the fallback of
            the level, so the frontend takes the first table its selection is
            written with and never compares key lengths

    Raises:
        DefinitionError:
    """
    levels = _convert_filter_regex_levels(levels)
    if not levels:
        raise DefinitionError('"levels" is empty')

    names = []
    for level in levels:
        if level.name in names:
            raise DefinitionError(f'"levels" has duplicate name "{level.name}"')
        names.append(level.name)
    groups = set(pattern.groupindex)
    if groups != set(names):
        raise DefinitionError(
            f'"pattern" named groups {sorted(groups)} must be the names of "levels" {names}')

    normalized = []
    for level in levels:
        name = level.name
        ancestors = names[:names.index(name)]
        match = _resolve_filter_regex_match(name, level.match, ancestors)
        tables = _validate_filter_regex_entries(name, match, level.option, pattern, names)
        normalized.append({
            'name': name,
            'option': [
                {'match': list(table['match']), 'option': table['option']}
                for table in tables
            ],
        })

    # A single level filter is what the other datatypes are for; the pattern and
    # its candidate tables only pay off when the levels depend on each other. The
    # check stays after the per-level validation, so a broken level still names
    # the error of the level itself
    if len(normalized) < 2:
        raise DefinitionError(
            '"levels" must declare at least two levels, '
            'a single level filter is a "filter-order"')
    return normalized


def _validate_filter_regex_option_command(option_command, pattern):
    """
    Validate "option_command" of a dt="filter-regex"

    A command carries no level at all, like the "reset" of a research filter.
    It is written as itself, so it must not be readable by "pattern", otherwise
    a stored item would be ambiguous.

    Args:
        option_command (Any): The "option_command" as written in the yaml, None for none
        pattern (re.Pattern): Compiled "pattern"

    Returns:
        tuple[str]: The validated commands

    Raises:
        DefinitionError:
    """
    if option_command is None:
        return ()
    if not isinstance(option_command, list):
        raise DefinitionError('"option_command" must be a list')
    counts = Counter()
    for command in option_command:
        if type(command) is not str:
            raise DefinitionError(f'"option_command" item "{command}" must be a str')
        if not command:
            raise DefinitionError('"option_command" item must not be empty')
        if FILTER_ORDER_SEPARATOR in command or FILTER_ORDER_LIST_SEPARATOR in command:
            raise DefinitionError(
                f'"option_command" item "{command}" must not contain "{FILTER_ORDER_SEPARATOR}" '
                f'or "{FILTER_ORDER_LIST_SEPARATOR}"')
        if pattern.fullmatch(command):
            raise DefinitionError(
                f'"option_command" item "{command}" is read by "pattern", '
                'a command must not carry a level')
        counts[command] += 1
    for command, count in counts.items():
        if count > 1:
            raise DefinitionError(f'"option_command" has duplicate item "{command}"')
    return tuple(option_command)


def validate_filter_regex(levels: Any, pattern: Any, option_command: Any, value: Any):
    """
    Validate dt="filter-regex" and its default value

    The value is an ordered list of predicates: every item is decoded by
    "pattern" into one value per level, and has to be one the level tables build,
    and the pattern has to read every built item back as its values (see
    _build_filter_regex_items()). Two items may not decode to the same
    combination. A command of "option_command" carries no level and takes part
    in the uniqueness check as itself. The level tables only bind the default
    value here, a stored value may still name a combination outside them: such a
    predicate is legal and simply never matches, the editor marks it.

    Args:
        levels (Any): "levels" as written in the yaml
        pattern (Any): "pattern" as written in the yaml
        option_command (Any): "option_command" as written in the yaml, None for none
        value (Any): Default value of the arg

    Returns:
        tuple: (normalized levels for the frontend, pattern in javascript syntax)

    Raises:
        DefinitionError:
    """
    compiled, js_pattern = _compile_filter_regex_pattern(pattern)
    normalized = _normalize_filter_regex_levels(levels, compiled)
    commands = _validate_filter_regex_option_command(option_command, compiled)
    # The generated model constrains every item with this regex, a pattern that
    # only compiles on its own would fail when the model file is imported
    try:
        re.compile(filter_item_pattern(js_pattern, commands))
    except re.error as e:
        raise DefinitionError(f'"pattern" can not be used as an item constraint, {e}')
    value = _normalize_filter_order_value(value, dt='filter-regex')

    names = [level['name'] for level in normalized]
    collection = _build_filter_regex_items(normalized, compiled)
    command_items = set(commands)
    used = {}
    for item in value:
        if type(item) is not str:
            raise DefinitionError(
                f'Value of "filter-regex" datatype must be a str, got "{item}"')
        if not item:
            raise DefinitionError('Value of "filter-regex" datatype must not hold an empty item')
        if item in command_items:
            key = item
        else:
            decoded = _decode_filter_regex(compiled, item)
            if decoded is None:
                raise DefinitionError(f'Default value "{item}" is not decoded by "pattern"')
            # The item is read as the editor reads it: walking the levels in
            # order, the first value no table offers is the one to report. The
            # item is a built one exactly when every value is offered
            misfit = _filter_regex_misfit(collection, names, decoded)
            if misfit is not None:
                name, level_value = misfit
                raise DefinitionError(
                    f'Default value "{item}" level "{name}" value "{level_value}" '
                    'is not offered by "levels"')
            key = tuple(decoded[name] for name in names)
        if key in used:
            raise DefinitionError(f'Default value has duplicate value "{item}"')
        used[key] = item
    return normalized, js_pattern
