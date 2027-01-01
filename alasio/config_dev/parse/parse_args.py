from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Union

import msgspec
from msgspec import UNSET, Struct, UnsetType

from alasio.backport import to_literal
from alasio.codegen.python import ReprWrapper
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_advanced_utils import ADVANCED_NONE, convert_advanced
from alasio.config_dev.parse.parse_arg_utils import (
    TYPE_ARG_LITERAL, TYPE_ARG_OPTIONAL, validate_option, validate_range_default
)
from alasio.config_dev.parse.parse_filter_utils import (
    TYPE_ARG_FILTER_ORDER, TYPE_ARG_FILTER_REGEX, expand_filter_order_group_items, expand_filter_order_items,
    filter_item_pattern, validate_filter_order, validate_filter_order_group, validate_filter_order_pair,
    validate_filter_order_select, validate_filter_order_select_group, validate_filter_regex
)
from alasio.config_dev.parse.parse_range import parse_range
from alasio.config_dev.parse.parse_select_utils import (
    validate_secondary_select, validate_secondary_select_width, validate_select_width
)

"""
The following dicts require manual maintain

Concepts explained:
    1. "dt" is the data type of an "arg".
        It tells frontend which component should be used to display the "arg"
"""
# Convert yaml value to "dt"
# Example:
#   `Enable: true` will be populated to {'dt': 'checkbox'}
TYPE_YAML_TO_DT = {
    bool: 'checkbox',
    int: 'input-int',
    float: 'input-float',
    str: 'input',
    datetime: 'datetime',
}
# Convert "dt" to python typehint
# Example:
#   {'dt': 'input-float'} means this field is a float in python
# Notes:
#   Syntax "tuple[str]" is on py3.9, to be compatible with py3.8, you should use "t.Tuple" instead of "tuple[str]"
#   Annotated is on py3.9, to be compatible with py3.8, you should use "e.Annotated", where "e" is typing_extensions
#   Default value must be static, you should use "t.Tuple" instead of "t.List"
#   All datetime should be timezone aware
TYPE_DT_TO_PYTHON = {
    # python type str of static is meaningless, as it will be convert to literal
    'static': 'str',
    # 'static-hide' is an alias of dt='static' and hide=True
    # text input
    'input': 'str',
    # input-line is a single line text box: it is drawn like a textarea but it is
    # edited by an <input>, so a newline can not be typed and never breaks the line
    'input-line': 'str',
    'input-int': 'int',
    'input-float': 'float',
    # optional inputs: a base input datatype plus an "enable" flag, the value is
    # {"enable": bool, "value": inner}, see TYPE_ARG_OPTIONAL. The annotation
    # carries the constraints of the inner value, see get_anno()
    'input-optional': 'a.OptionalValue[str]',
    'input-line-optional': 'a.OptionalValue[str]',
    'input-int-optional': 'a.OptionalValue[int]',
    'input-float-optional': 'a.OptionalValue[float]',
    'textarea': 'str',
    # checkbox
    'checkbox': 'bool',
    # enable is like checkbox but with "true" and "false" as options
    # frontend will display it as a button with i18n support
    'enable': 'bool',
    # select
    'select': 'str',
    # select-compact is a display variant of select: constraints, option rules
    # and data structure are the same, the frontend renders a single option as
    # static and otherwise a normal select
    'select-compact': 'str',
    'radio': 'str',
    # multi-select / multi-radio (multiple values out of "option") are not
    # implemented yet, no dt for them. A future one is a t.Tuple[str, ...] whose
    # default value is an unordered subset of "option" (see dt="filter-order")

    # secondary-select is like select in data structure level
    # frontend will display wth secondary select menu, group -> item
    # "option_group" maps a display group to its items, both are the two levels
    'secondary-select': 'str',
    # secondary-select-compact is a display variant of secondary-select:
    # constraints, option_group rules and data structure are the same, the
    # frontend renders a single item as static, a single group as a normal
    # select and otherwise the secondary select menu
    'secondary-select-compact': 'str',
    # datatime
    'datetime': 'e.Annotated[d.datetime, m.Meta(tz=True)]',
    # filter
    'filter': 't.Tuple[str, ...]',
    # filter-order is an ordered subset of "option", the frontend edits the order
    # with a transfer-like dialog (see parse_arg_utils.validate_filter_order)
    # the real annotation is Tuple[Literal[option...], ...], see get_python_type()
    'filter-order': 't.Tuple[str, ...]',
    # filter-order-select is a two level filter-order: the primary item is the
    # identity, it is used once and carries one of its own secondary options
    'filter-order-select': 't.Tuple[str, ...]',
    # filter-order-select-group is a filter-order-select with display groups:
    # "option_group" groups the primary items for the editor, the value still
    # stores "item-option" and a primary item is used once
    'filter-order-select-group': 't.Tuple[str, ...]',
    # filter-order-pair is a two level filter-order: the whole "item-option" is
    # the identity, several options of one item may coexist
    'filter-order-pair': 't.Tuple[str, ...]',
    # filter-order-group is an option order grouped for display: "option_group"
    # maps a display group to the options themselves, the value holds the option
    # itself, options must be unique across groups
    'filter-order-group': 't.Tuple[str, ...]',
    # filter-regex is a multi level filter: "levels" declares one candidate
    # table per level, "pattern" decodes a stored item back into one value per
    # level (see parse_arg_utils.validate_filter_regex)
    'filter-regex': 't.Tuple[str, ...]',
}
# Define which "dt" holds a number, see RANGE_CONSTRAINT in parse_arg_utils.py
TYPE_ARG_NUMERIC = frozenset(
    dt for dt, anno in TYPE_DT_TO_PYTHON.items() if anno in ('int', 'float')
)
# Define which "dt" is a tuple of value
# Example:
#   You define `value: option-A > option-B > option-C`
#   It's default value will be: ("option-A", "option-B", "option-C")
TYPE_ARG_TUPLE = set()
for _dt, _anno in TYPE_DT_TO_PYTHON.items():
    if 't.Tuple' in _anno:
        TYPE_ARG_TUPLE.add(_dt)

# The optional "dt" of each base input datatype, the inverse of TYPE_ARG_OPTIONAL
OPTIONAL_DT_BY_INNER = {inner: optional for optional, inner in TYPE_ARG_OPTIONAL.items()}


def populate_arg(value) -> dict:
    """
    Populate shortened struct definition to dict.
    If type is not given, predict type by default value

    Enable: true
    -> Enable: {'dt': 'checkbox', 'default': true}
    """
    # Only default value
    vtype = type(value)
    dt = TYPE_YAML_TO_DT.get(vtype, None)
    if dt:
        return {'dt': dt, 'value': value}

    # dict
    if vtype is dict:
        try:
            default = value['value']
        except KeyError:
            raise DefinitionError(f'Missing "value" attribute')
        if 'dt' in value:
            return value
        # No pre-defined type, if it has option, predict as select
        if 'option' in value:
            value['dt'] = 'select'
            return value
        # No pre-defined type, predict by default value
        vtype = type(default)
        dt = TYPE_YAML_TO_DT.get(vtype, None)
        if dt:
            value['dt'] = dt
            return value

    raise DefinitionError(f'Cannot predict "dt"')


def populate_input(dt: str, value):
    """
    Auto redirect dt='input' to dt='input-int' or dt='input-float' if value is int or float
    Convert value to corresponding input type

    Returns:
        tuple[str, Any]: (dt, value)
    """
    vtype = type(value)
    if dt == 'input':
        if vtype is str:
            pass
        elif vtype is int:
            dt = 'input-int'
        elif vtype is float:
            dt = 'input-float'
        else:
            raise DefinitionError(f'Value of "input-*" datatype must be str/int/float')
    elif dt == 'input-int':
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise DefinitionError(f'Value of "input-int" datatype must be int')
    elif dt == 'input-float':
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise DefinitionError(f'Value of "input-float" datatype must be float')
    return dt, value


def populate_optional(dt: str, value):
    """
    Validate and normalize the value of an optional input datatype

    The value is always the full {"enable": bool, "value": inner} object, both
    keys are required: a bare value is rejected instead of being guessed, it can
    not be told apart from the inner value of an older non optional arg. The
    inner value is parsed by the base datatype, e.g. an "input-int" inner value
    written as a string is converted to int.

    Args:
        dt (str): Datatype of the arg, one of TYPE_ARG_OPTIONAL
        value (Any): Value of the arg

    Returns:
        tuple[str, dict]: (dt, value) normalized. The datatype is redirected to
            the optional form of the base datatype it was redirected to, e.g.
            dt="input-optional" with an int inner value is input-int-optional

    Raises:
        DefinitionError:
    """
    if type(value) is not dict:
        raise DefinitionError(f'Value of "{dt}" datatype must be a dict of "enable" and "value"')
    if 'enable' not in value:
        raise DefinitionError(f'Value of "{dt}" datatype is missing "enable"')
    if 'value' not in value:
        raise DefinitionError(f'Value of "{dt}" datatype is missing "value"')
    for key in value:
        if key not in ('enable', 'value'):
            raise DefinitionError(f'Value of "{dt}" datatype has unknown key "{key}"')
    enable = value['enable']
    if type(enable) is not bool:
        raise DefinitionError(f'"enable" of "{dt}" datatype must be a bool, got {enable!r}')
    # The inner value keeps the semantics of the base datatype
    inner_dt = TYPE_ARG_OPTIONAL[dt]
    parsed_dt, inner = populate_input(inner_dt, value['value'])
    if parsed_dt != inner_dt:
        # the base datatype itself was redirected, dt="input" with an int value
        # is dt="input-int", the optional arg follows the same rule
        dt = OPTIONAL_DT_BY_INNER[parsed_dt]
    return dt, {'enable': enable, 'value': inner}


def preprocess_arg(arg: dict) -> dict:
    """
    Additional pre-process before validating as ArgData

    Args:
        arg: {'dt': 'checkbox', 'default': true}
    """
    try:
        value = arg['value']
    except KeyError:
        raise DefinitionError(f'Missing "value" attribute')
    try:
        dt = arg['dt']
    except KeyError:
        raise DefinitionError(f'Missing "dt" attribute')

    # Parse range
    range_str = arg.get('range', '')
    if range_str:
        try:
            dict_range = parse_range(range_str)
        except ValueError as e:
            raise DefinitionError(f'Cannot parse range "{range_str}", {e}')
        arg.update(dict_range)
    # "range" is a yaml-only shorthand, it is expanded into msgspec
    # constraints above and removed so ArgData can reject unknown fields
    arg.pop('range', None)

    # 'static-hide' is an alias of dt='static' and hide=True
    if dt == 'static-hide':
        arg['hide'] = True
        arg['dt'] = dt = 'static'

    # "advanced" used to be a bool, the legacy syntax is converted to the level
    # of the row here
    if 'advanced' in arg:
        arg['advanced'] = convert_advanced(arg['advanced'])

    # check if dt valid
    if dt not in TYPE_DT_TO_PYTHON:
        raise DefinitionError(f'Invalid datatype "{dt}"')

    # auto redirect dt='input' to dt='input-int' or dt='input-float' if value is int or float
    dt, value = populate_input(dt, value)
    arg['dt'] = dt
    arg['value'] = value

    # An optional input wraps the value of a base input datatype, the inner
    # value is validated and normalized by that base datatype
    if dt in TYPE_ARG_OPTIONAL:
        for key in ('option', 'option_dict', 'option_group', 'option_command', 'levels'):
            if key in arg:
                raise DefinitionError(f'datatype "{dt}" must not have "{key}" defined')
        dt, value = populate_optional(dt, value)
        arg['dt'] = dt
        arg['value'] = value

    # dt="static" must have option
    if dt == 'static':
        arg['option'] = [value]
    if dt == 'enable':
        arg['option'] = ['true', 'false']

    # dt="filter" is a free-form filter, its value is parsed at runtime,
    # a value limited to "option" is dt="filter-order" instead
    if dt == 'filter' and 'option' in arg:
        raise DefinitionError('datatype "filter" must not have "option" defined, '
                              'use "filter-order" if the value is limited to "option"')

    # "option_group" is the group - item two levels of the secondary selects and
    # the display grouping of the two grouped filter-order datatypes, every
    # other datatype rejects it
    if 'option_group' in arg and dt not in (
        'secondary-select', 'secondary-select-compact',
        'filter-order-select-group', 'filter-order-group'
    ):
        raise DefinitionError(
            f'datatype "{dt}" must not have "option_group" defined, '
            'use "secondary-select", "filter-order-select-group" or "filter-order-group"')

    # Check if literal args have option
    # dt="secondary-select" and dt="secondary-select-compact" are checked in the
    # block below, their items are declared in "option_group"; the two grouped
    # filter-order datatypes derive their "option" from "option_group" in their
    # own branches
    if dt in TYPE_ARG_LITERAL and dt not in (
        'secondary-select', 'secondary-select-compact',
        'filter-order-select-group', 'filter-order-group'
    ) and 'option' not in arg:
        raise DefinitionError(f'datatype "{dt}" must have "option" defined')

    # populate secondary-select / secondary-select-compact
    if dt in ('secondary-select', 'secondary-select-compact'):
        if 'option' in arg:
            raise DefinitionError(
                f'datatype "{dt}" must not have "option" defined, '
                'declare the groups in "option_group"')
        if 'option_dict' in arg:
            raise DefinitionError(
                f'datatype "{dt}" must not have "option_dict" defined, '
                'use "option_group"')
        if 'option_group' not in arg:
            raise DefinitionError(
                f'datatype "{dt}" must have "option_group" defined')
        # The flat items are what the literal, the frontend payload and the i18n
        # read, the group names only order and label the left column of the popup
        arg['option'] = validate_secondary_select(arg['option_group'], value)
    elif dt in TYPE_ARG_FILTER_ORDER:
        # every filter-order datatype: the flat "option" list is the universe of
        # items the frontend editor can add, the value is an ordered subset of it.
        # The grouped two datatypes derive "option" from "option_group" in their
        # own branches below.
        # The value is defined as "option-A > option-B" in yaml, or as a list,
        # normalize it to a tuple before validating (filter keeps the old split
        # position, see below)
        if type(value) is str:
            value = tuple(s.strip() for s in value.split('>'))
        elif type(value) is list:
            value = tuple(value)
        arg['value'] = value

        if dt == 'filter-order':
            # one level, an item is the identity. The two level datatypes are
            # explicit so that the datatype alone tells the editor what to show
            if 'option_dict' in arg:
                raise DefinitionError(
                    'datatype "filter-order" must not have "option_dict" defined, '
                    'use "filter-order-select", "filter-order-select-group" or "filter-order-pair"')
            if 'option_command' in arg:
                raise DefinitionError(
                    'datatype "filter-order" must not have "option_command" defined, '
                    'use "filter-order-pair" or "filter-order-group"')
            validate_filter_order(arg['option'], value)
        elif dt == 'filter-order-select':
            # two levels: "option_dict" is {item: [secondary option, ...]}, the
            # primary item is the identity, it is used once
            option_dict = arg.get('option_dict', None)
            if not option_dict:
                raise DefinitionError('datatype "filter-order-select" must have "option_dict" defined')
            if 'option_command' in arg:
                raise DefinitionError(
                    'datatype "filter-order-select" must not have "option_command" defined, '
                    'use "filter-order-pair" or "filter-order-group"')
            validate_filter_order_select(arg['option'], value, option_dict)
        elif dt == 'filter-order-select-group':
            # two levels with display groups: "option_group" maps a display
            # group to the primary items, "option_dict" maps a primary item to
            # its secondary options; the value is the same "item-option" as
            # filter-order-select
            if 'option' in arg:
                raise DefinitionError(
                    'datatype "filter-order-select-group" must not have "option" defined, '
                    'declare the items in "option_group"')
            if 'option_command' in arg:
                raise DefinitionError(
                    'datatype "filter-order-select-group" must not have "option_command" defined')
            option_group = arg.get('option_group', None)
            if not option_group:
                raise DefinitionError(
                    'datatype "filter-order-select-group" must have "option_group" defined')
            option_dict = arg.get('option_dict', None)
            if not option_dict:
                raise DefinitionError(
                    'datatype "filter-order-select-group" must have "option_dict" defined')
            validate_filter_order_select_group(option_group, value, option_dict)
            # The flat primary items are what the frontend and the literal read
            arg['option'] = expand_filter_order_group_items(option_group)
        elif dt == 'filter-order-pair':
            # two levels, the whole "item-option" is the identity, and "option_command"
            # are entries that carry no item at all ("shortest")
            option_dict = arg.get('option_dict', None)
            if not option_dict:
                raise DefinitionError('datatype "filter-order-pair" must have "option_dict" defined')
            option_command = arg.get('option_command', None)
            validate_filter_order_pair(arg['option'], value, option_dict, option_command=option_command)
            if not option_command:
                arg.pop('option_command', None)
        elif dt == 'filter-order-group':
            # grouped for display, the value holds the option itself; group names
            # order and label the unused column, options are unique across
            # groups, "option_command" are entries that carry no option at all
            # ("shortest")
            if 'option' in arg:
                raise DefinitionError(
                    'datatype "filter-order-group" must not have "option" defined, '
                    'declare the options in "option_group"')
            if 'option_dict' in arg:
                raise DefinitionError(
                    'datatype "filter-order-group" must not have "option_dict" defined, '
                    'use "option_group"')
            option_group = arg.get('option_group', None)
            if not option_group:
                raise DefinitionError(
                    'datatype "filter-order-group" must have "option_group" defined')
            option_command = arg.get('option_command', None)
            validate_filter_order_group(option_group, value, option_command=option_command)
            arg['option'] = expand_filter_order_group_items(option_group)
            if not option_command:
                arg.pop('option_command', None)
    elif dt == 'filter-regex':
        # A multi level filter decoded by a regex: there is no "option" list,
        # the candidates live in the tables of "levels". The value is a list of
        # predicates, each one written as the layers it sets ("S9-E-315").
        if 'option' in arg:
            raise DefinitionError(
                'datatype "filter-regex" must not have "option" defined, '
                'declare the candidates in "levels"')
        if 'option_dict' in arg:
            raise DefinitionError(
                'datatype "filter-regex" must not have "option_dict" defined, '
                'declare the candidates in "levels"')
        if 'levels' not in arg:
            raise DefinitionError('datatype "filter-regex" must have "levels" defined')
        if 'pattern' not in arg:
            raise DefinitionError('datatype "filter-regex" must have "pattern" defined')
        if type(value) is str:
            value = tuple(s.strip() for s in value.split('>'))
        elif type(value) is list:
            value = tuple(value)
        arg['value'] = value
        levels, pattern = validate_filter_regex(
            arg['levels'], arg['pattern'], arg.get('option_command', None), value)
        arg['levels'] = levels
        # The stored pattern is the javascript one: the frontend decodes the
        # rows with it, see validate_filter_regex()
        arg['pattern'] = pattern
        if not arg.get('option_command'):
            arg.pop('option_command', None)
    else:
        arg.pop('option_dict', None)
        arg.pop('option_command', None)
        # check option
        if dt != 'enable':
            if 'option' in arg:
                option = arg['option']
                validate_option(option, value)

    vtype = type(value)
    # Timezone default to UTC
    if vtype is datetime and not value.tzinfo:
        arg['value'] = value = value.replace(tzinfo=timezone.utc)
    # Split filters
    if dt in TYPE_ARG_TUPLE and vtype is str:
        arg['value'] = value = tuple(s.strip() for s in value.split('>'))
    # textarea-like inputs take the whole width, they are default to vert layout
    if 'layout' not in arg:
        if dt in ['input-line', 'input-line-optional', 'textarea', 'filter', 'filter-order',
                  'filter-order-select', 'filter-order-select-group',
                  'filter-order-pair', 'filter-order-group', 'filter-regex']:
            arg['layout'] = 'vert'
    # Only the select datatypes validate their width; other datatypes pass
    # "width" through untouched to the frontend. The validated width omits the
    # values equal to the defaults (the columns of a secondary select, the
    # trigger width of a select), an all-default width comes back as an empty
    # dict and is dropped: the frontend falls back to the defaults.
    if dt in ('secondary-select', 'secondary-select-compact') and 'width' in arg:
        width = validate_secondary_select_width(arg['width'])
        if not width:
            arg.pop('width')
        else:
            arg['width'] = width
    elif dt in ('select', 'select-compact') and 'width' in arg:
        width = validate_select_width(arg['width'])
        if width == 1:
            arg.pop('width')
        else:
            arg['width'] = width
    return arg


# No need to modify
MSGSPEC_CONSTRAINT = [
    'gt', 'ge', 'lt', 'le', 'multiple_of', 'pattern', 'min_length', 'max_length', 'tz',
    # 'title', 'description', 'examples', 'extra_json_schema', 'extra'
]


class ArgData(Struct, omit_defaults=True, forbid_unknown_fields=True):
    # data type
    dt: to_literal(TYPE_DT_TO_PYTHON.keys())
    # default value
    value: Any
    option: Union[list, UnsetType] = UNSET
    # {item: [secondary option, ...]} in filter-order-select,
    # filter-order-select-group and filter-order-pair, an item of the value then
    # carries its secondary option as "item-option"
    option_dict: Union[Dict[str, list], UnsetType] = UNSET
    # {group: [item, ...]} in secondary-select and secondary-select-compact, the
    # group is only a navigation aid of the frontend and the items are the
    # options of the arg. Display groups of a filter-order-select-group
    # ({group: [primary item, ...]}) or a filter-order-group ({group: [option,
    # ...]}), the group name orders and labels the unused column of the editor,
    # it never enters the value
    option_group: Union[Dict[str, list], UnsetType] = UNSET
    # Items of a filter-order-pair or filter-order-group value that carry no item, e.g.
    # the "shortest" of a commission filter
    option_command: Union[List[str], UnsetType] = UNSET
    # Candidate tables of a dt="filter-regex", one entry per level, normalized
    # by preprocess_arg to {"name": str, "option": [{"key": {level: value},
    # "option": [str]}]}: the key is already decoded, so the frontend looks a
    # table up by comparing level values instead of parsing a prefix
    levels: Union[list, UnsetType] = UNSET

    # Data topics events will have `option_i18n` for option translations
    # key is option, value is translation
    # option_i18n: Union[Dict[any, str], UnsetType] = UNSET

    # Dot color if arg is dashboard arg (`dt` startswith "dashboard")
    # Might be #RGB, #RGBA, #RRGGBB, #RRGGBBAA
    # dashboard_color is defined at group level and insert to arg level
    # dashboard_color: Union[str, UnsetType] = UNSET

    # True to hide arg on UI, but still accessible in runtime config
    hide: bool = False
    # True to collapse help text by default, user need to click to expand
    fold_help: bool = False
    # Level of the advanced settings, see ADVANCED_* in alasio/config/const.py
    # 0: a plain setting, always shown (default)
    # 1: an advanced setting, also shown while its value differs from the default
    # 2: an advanced setting, shown only after the advanced settings are opened
    advanced: Literal[0, 1, 2] = ADVANCED_NONE
    # Layout style, layout is determined according to `dt` by frontend (see $lib/component/arg/Arg.svelte)
    # Most `dt` are show as horizontal, some are special e.g. dt=textarea is vertical
    # If you need custom layout, set this value
    # 1. "hori" for horizontal layout
    # - {name} {input}
    # - {help} (placeholder)
    # placeholder disappear when component in compact mode
    # 2. "vert" for vertical layout with 3 rows:
    # - {name}
    # - {help}
    # - {input}
    # 3. "vert-rev" for reversed vertical layout with 3 rows:
    # - {name}
    # - {input}
    # - {help}
    # 4. "desc" to show arg like plain text
    # - {name} {input}
    # help is ignored, input follows name instead of right aligned
    layout: Union[Literal['hori', 'vert', 'vert-rev', 'desc'], UnsetType] = UNSET
    # Width of the frontend input, relative to one input box width (1 = one
    # input box). dt="secondary-select" and dt="secondary-select-compact"
    # validate it as their two popup columns, dt="select" and dt="select-compact"
    # validate it as their single popup width in 1~5 (see parse_select_utils.py);
    # other datatypes pass it through untouched. A validated width omits the
    # values equal to the defaults and stays UNSET when nothing is left, the
    # frontend falls back to them.
    width: Any = UNSET

    # Msgspec constraints
    # https://jcristharif.com/msgspec/constraints.html
    # The annotated value must be greater than gt.
    gt: Union[int, float, UnsetType] = UNSET
    # The annotated value must be greater than or equal to ge.
    ge: Union[int, float, UnsetType] = UNSET
    # The annotated value must be less than lt.
    lt: Union[int, float, UnsetType] = UNSET
    # The annotated value must be less than or equal to le.
    le: Union[int, float, UnsetType] = UNSET
    # The annotated value must be a multiple of multiple_of.
    multiple_of: Union[int, float, UnsetType] = UNSET
    # A regex pattern that the annotated value must match against.
    # On a dt="filter-regex" it is the decoder of the stored items instead (one
    # named group per level); the generated model then constrains every item with
    # filter_item_pattern(), and the value itself carries no Meta pattern
    pattern: Union[str, UnsetType] = UNSET
    # The annotated value must have a length greater than or equal to min_length.
    min_length: Union[int, UnsetType] = UNSET
    # The annotated value must have a length less than or equal to max_length.
    max_length: Union[int, UnsetType] = UNSET
    # Configures the timezone-requirements for annotated datetime/time types.
    tz: Union[bool, UnsetType] = UNSET

    # The title to use for the annotated value when generating a json-schema.
    # title: Union[str, UnsetType] = UNSET
    # The description to use for the annotated value when generating a json-schema.
    # description: Union[str, UnsetType] = UNSET
    # A list of examples to use for the annotated value when generating a json-schema.
    # examples: Union[List, UnsetType] = UNSET
    # A dict of extra fields to set for the annotated value when generating a json-schema.
    # extra_json_schema: Union[Dict, UnsetType] = UNSET
    # Any additional user-defined metadata.
    # extra: Union[Dict, UnsetType] = UNSET

    @classmethod
    def from_arg_data(cls, data) -> "ArgData":
        # preprocess_arg adds and removes keys, do not mutate the caller's dict
        if type(data) is dict:
            data = dict(data)
        try:
            data = populate_arg(data)
            data = preprocess_arg(data)
        except DefinitionError as e:
            e.value = data
            raise
        try:
            arg = msgspec.convert(data, ArgData)
        except msgspec.ValidationError as e:
            ne = DefinitionError(e, value=data)
            raise ne
        try:
            validate_range_default(arg)
        except DefinitionError as e:
            e.value = data
            raise
        return arg

    def to_dict(self) -> dict:
        """
        Returns:

        """
        return msgspec.to_builtins(self)

    def get_meta(self) -> str:
        """
        Generate a Meta representation string from the validation constraints.

        Example:
            data = ArgsData(type='int', value=512, option=[])
            data.ge = 256
            data.le = 8192
            data.gen_meta()
            'Meta(ge=256, le=8192)'
        """
        # Filter out unset constraints and format each as key=value
        params = []
        for key in MSGSPEC_CONSTRAINT:
            if key == 'pattern' and self.dt == 'filter-regex':
                # The "pattern" of a filter-regex decodes a stored item into its
                # level values, it is not a msgspec constraint of the value
                continue
            value = getattr(self, key, UNSET)
            if value is not UNSET:
                # Use repr() for all values to ensure proper string formatting
                params.append(f'{key}={repr(value)}')

        # Combine all parameters into the Meta string
        if params:
            return f'm.Meta({", ".join(params)})'
        else:
            return ''

    def get_literal_groups(self):
        """
        Get the literal items of this arg, grouped like its option groups

        A two level filter-order is a flat group of composite items, so the
        generated literal rejects a secondary option that does not belong to its
        primary item, while a filter-order-group expands to the options
        themselves. A secondary select is grouped by its display groups, the
        group names never enter the literal. The display group names of a
        filter-order never enter the literal either. The "option_command" of a
        filter-order-pair or filter-order-group are entries of their own, they
        are part of the literal too.

        Returns:
            dict[str, list]: Literal items of each group, keyed by group name,
                e.g. {'chapter1': ['a', 'b'], 'chapter2': ['c']}. A group without
                a name (every datatype except the secondary selects) uses "".
        """
        if self.dt in ('filter-order-select', 'filter-order-pair', 'filter-order-select-group') and self.option_dict:
            items = expand_filter_order_items(self.option, self.option_dict)
            if self.dt == 'filter-order-pair' and self.option_command:
                items.extend(self.option_command)
            return {'': items}
        if self.dt == 'filter-order-group':
            items = list(self.option or [])
            if self.option_command:
                items.extend(self.option_command)
            return {'': items}
        if self.dt in ('secondary-select', 'secondary-select-compact'):
            return dict(self.option_group)
        return {'': self.option}

    def get_literal(self, literal_ref=''):
        """
        Get the literal of this arg as python code

        Args:
            literal_ref (str): Name of the module level literal variable,
                empty to build the inline literal

        Returns:
            str: Python code of the literal, e.g. "t.Literal['a', 'b']" or "LITERAL_Group_Arg"
        """
        if literal_ref:
            return literal_ref
        items = [item for options in self.get_literal_groups().values() for item in options]
        option = ', '.join([repr(o) for o in items])
        return f't.Literal[{option}]'

    def get_item_pattern(self):
        """
        The regex every item of a dt="filter-regex" value has to match

        The generated model constrains every item of the value with it, so a
        stored item the pattern can not read (or that is not one of the
        commands) is reported when a config is loaded.

        Returns:
            str: Anchored python regex, empty for the other datatypes
        """
        if self.dt not in TYPE_ARG_FILTER_REGEX or not self.pattern:
            return ''
        return filter_item_pattern(self.pattern, self.option_command or ())

    def get_python_type(self, literal_ref='', pattern_ref=''):
        """
        Generate python typehint in string from ArgData

        Args:
            literal_ref (str): Name of the module level literal variable,
                empty to build the inline literal
            pattern_ref (str): Name of the module level pattern variable of a
                dt="filter-regex", empty to build the inline pattern

        Examples:
            int
            t.Tuple[str, ...]
            t.Tuple[LITERAL_Group_Arg, ...]
            t.Literal['zh', 'en', 'ja', 'kr']
            t.Tuple[e.Annotated[str, m.Meta(pattern=PATTERN_Group_Arg)], ...]
        """
        # Convert options to literal
        if self.dt in TYPE_ARG_LITERAL:
            literal = self.get_literal(literal_ref)
            # a "dt" both literal and tuple (filter-order) is a tuple of the literal
            if self.dt in TYPE_ARG_TUPLE:
                return f't.Tuple[{literal}, ...]'
            return literal
        # A filter-regex decodes every item with its pattern, msgspec can only
        # constrain the item type, a pattern on the tuple itself is a TypeError
        if self.dt in TYPE_ARG_FILTER_REGEX:
            pattern = pattern_ref or repr(self.get_item_pattern())
            return f't.Tuple[e.Annotated[str, m.Meta(pattern={pattern})], ...]'
        # Find in pre-defined dict
        return TYPE_DT_TO_PYTHON.get(self.dt, 'Any')

    def get_anno(self, literal_ref='', pattern_ref=''):
        """
        Generate annotation string from ArgData

        Args:
            literal_ref (str): Name of the module level literal variable,
                empty to build the inline literal
            pattern_ref (str): Name of the module level pattern variable of a
                dt="filter-regex", empty to build the inline pattern

        Examples:
            Annotated[int, Meta(ge=256, le=8192)]
            t.Tuple[LITERAL_Group_Arg, ...]
        """
        # The constraints of an optional input belong to its inner value: the Meta
        # goes inside the generic parameter, a Meta on the OptionalValue itself
        # would be compared with the struct instead of the value
        if self.dt in TYPE_ARG_OPTIONAL:
            inner = TYPE_DT_TO_PYTHON[TYPE_ARG_OPTIONAL[self.dt]]
            meta = self.get_meta()
            if meta:
                inner = f'e.Annotated[{inner}, {meta}]'
            return f'a.OptionalValue[{inner}]'
        python_type = self.get_python_type(literal_ref, pattern_ref)
        meta = self.get_meta()
        if meta:
            anno = f"e.Annotated[{python_type}, {meta}]"
        else:
            anno = python_type
        # reuse alias
        if anno == 'e.Annotated[d.datetime, m.Meta(tz=True)]':
            anno = 'a.T_DATETIME'
        if anno == 'e.Annotated[int, m.Meta(ge=0)]':
            anno = 'a.T_INT_GE0'
        if anno == 't.Tuple[str, ...]':
            anno = 'a.T_TUPLE_STR'
        return anno

    def get_value(self):
        """
        Generate default value in python code from ArgData

        Examples:
            d.datetime(2020, 1, 1, 0, 0, tzinfo=d.timezone.utc)
        """
        if type(self.value) is datetime:
            # use DEFAULT_TIME
            return ReprWrapper('a.DEFAULT_TIME')
            # value = repr(self.value)
            # value = value.replace('datetime.datetime', 'd.datetime')
            # value = value.replace('datetime.timezone', 'd.timezone')
            # return ReprWrapper(value)
        if self.dt in TYPE_ARG_OPTIONAL:
            # the default pair is a constructor call instead of a dict literal
            enable, inner = self.value['enable'], self.value['value']
            return ReprWrapper(f'a.OptionalValue(enable={enable!r}, value={inner!r})')
        # others
        return self.value
