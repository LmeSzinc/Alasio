"""
Unit tests of the literal item, "option" and range validators of the args.

The dt-specific pipeline tests live in tests/config_dev/parse/parse_args/, these
tests call validate_literal_item(), validate_option() and
validate_range_default() directly, so their contract is pinned independently of
the yaml pipeline: every rejected definition raises DefinitionError with an
exact message, and the accepted items are python literal items
(None/bool/int/str), matching msgspec's typing.Literal. float and bytes are
rejected because msgspec does not support them in Literal.

The filter datatypes have validators of their own, their unit tests live in
test_parse_filter_utils.py.
"""

from datetime import date

import pytest

from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_arg_utils import (
    RANGE_CONSTRAINT, TYPE_ARG_LITERAL, validate_literal_item, validate_option, validate_range_default
)
from alasio.config_dev.parse.parse_args import ArgData

# placeholder value, used when the option itself is the subject of the test
ANY_VALUE = 'A'
RANGE_KEYS = [key for key, _ in RANGE_CONSTRAINT]


def _assert_error(func, *args, message):
    """
    Call a validator and assert it raises DefinitionError with the exact message.

    Args:
        func (callable): Validator to test
        *args: Arguments of the validator
        message (str): Expected DefinitionError.msg

    Returns:
        DefinitionError: The raised error
    """
    with pytest.raises(DefinitionError) as e:
        func(*args)
    assert e.value.msg == message
    return e.value


class TestValidateLiteralItem:
    @pytest.mark.parametrize('item', [
        'A',
        '',
        '0',
        0,
        1,
        -1,
        True,
        False,
        None,
    ], ids=['str', 'empty-str', 'str-number', 'zero', 'int', 'negative-int', 'true', 'false', 'none'])
    def test_valid_literal_item(self, item):
        assert validate_literal_item(item) is None

    @pytest.mark.parametrize('item', [
        1.0,
        1.5,
        b'A',
        b'',
        [1, 2],
        (1, 2),
        {'key': 1},
        {1},
        date(2026, 10, 26),
    ], ids=['float-int', 'float', 'bytes', 'empty-bytes', 'list', 'tuple', 'dict', 'set', 'date'])
    def test_invalid_literal_item(self, item):
        """Only None/bool/int/str are supported by msgspec's Literal."""
        _assert_error(
            validate_literal_item, item,
            message=f'Value of "{item}" must be None/bool/int/str',
        )


class TestValidateOption:
    @pytest.mark.parametrize('option', [
        1,
        1.5,
        True,
        None,
        'A',
        ('A', 'B'),
        {'A', 'B'},
        {'A': 1},
    ], ids=['int', 'float', 'bool', 'none', 'str', 'tuple', 'set', 'dict'])
    def test_option_must_be_a_list(self, option):
        """A non-list option can not be traversed, reject it before anything else."""
        _assert_error(validate_option, option, ANY_VALUE, message='"option" must be a list')

    def test_option_must_not_be_empty(self):
        _assert_error(validate_option, [], ANY_VALUE, message='"option" is empty')

    @pytest.mark.parametrize('option, value', [
        (['A', 'B'], 'C'),
        ([1, 2], 3),
        ([1, 2], True),
        ([True], 1),
        ([None], 'None'),
        (['A'], None),
    ], ids=['str', 'int', 'bool-vs-int', 'int-vs-bool', 'none-vs-str', 'none'])
    def test_default_value_must_be_an_option(self, option, value):
        """The default value must be an option of the same type."""
        _assert_error(validate_option, option, value, message=f'Default value "{value}" is not in "option"')

    @pytest.mark.parametrize('option, value', [
        (['A'], 'A'),
        (['A', 'B', 'C'], 'B'),
        ([1, 2, 3], 2),
        ([1, -1, 0], -1),
        ([True, False], False),
        ([None, 'A'], None),
        (['', 0, None], ''),
    ], ids=['only', 'middle', 'int', 'negative-int', 'bool', 'none', 'mixed-literal'])
    def test_valid_option(self, option, value):
        assert validate_option(option, value) is None

    @pytest.mark.parametrize('option, value, duplicate', [
        (['A', 'A'], 'A', 'A'),
        (['A', 'B', 'A'], 'B', 'A'),
        ([1, 2, 1], 2, 1),
        ([True, True], True, True),
        ([None, None], None, None),
    ], ids=['adjacent', 'str', 'int', 'bool', 'none'])
    def test_duplicate_option(self, option, value, duplicate):
        _assert_error(validate_option, option, value, message=f'"option" has duplicate value "{duplicate}"')

    @pytest.mark.parametrize('item', [
        {'key': 1},
        [1, 2],
        {1},
    ], ids=['dict', 'list', 'set'])
    def test_unhashable_option_item(self, item):
        """An unhashable item can not be a literal item, name the item in the error."""
        _assert_error(
            validate_option, ['A', item], 'A',
            message=f'Value of "{item}" must be None/bool/int/str',
        )

    @pytest.mark.parametrize('option, wrong', [
        ([1.5], 1.5),
        ([1, 2.5], 2.5),
        ([b'A'], b'A'),
        ([1, date(2026, 10, 26)], date(2026, 10, 26)),
    ], ids=['float', 'mixed', 'bytes', 'date'])
    def test_non_literal_option_items(self, option, wrong):
        """Only None/bool/int/str are literal items, float/bytes/date are not."""
        _assert_error(
            validate_option, option, 1,
            message=f'Value of "{wrong}" must be None/bool/int/str',
        )

    @pytest.mark.parametrize('value', [
        1.0,
        1.5,
        b'A',
        b'',
        [1, 2],
        {'key': 1},
        date(2026, 10, 26),
    ], ids=['float-int', 'float', 'bytes', 'empty-bytes', 'list', 'dict', 'date'])
    def test_default_value_must_be_a_literal_item(self, value):
        """A default value of another type is not dynamically coerced to an option."""
        _assert_error(
            validate_option, [1, 2], value,
            message=f'Value of "{value}" must be None/bool/int/str',
        )

    def test_default_value_is_checked_before_duplicates(self):
        """A wrong default value is reported before a duplicate option."""
        _assert_error(validate_option, ['A', 'A'], 'B', message='Default value "B" is not in "option"')


def make_arg(**kwargs):
    """
    Build an ArgData directly.

    validate_range_default() only inspects the fields of an ArgData, so the
    cases are built without the yaml pipeline. dt and value have to be valid
    themselves, otherwise the case would test another validator.
    """
    kwargs.setdefault('dt', 'input-int')
    kwargs.setdefault('value', 5)
    return ArgData(**kwargs)


class TestValidateRangeDefault:
    @pytest.mark.parametrize('key', RANGE_KEYS)
    @pytest.mark.parametrize('dt', sorted(TYPE_ARG_LITERAL))
    def test_literal_datatype_has_no_range(self, dt, key):
        """A literal value is an item of "option", a numeric range is meaningless."""
        _assert_error(
            validate_range_default, make_arg(dt=dt, value='A', **{key: 1}),
            message=f'datatype "{dt}" is a literal, it must not have range constraint "{key}"',
        )

    @pytest.mark.parametrize('arg', [
        {},
        {'dt': 'input', 'value': 'text'},
        {'dt': 'checkbox', 'value': True},
        {'dt': 'filter', 'value': ('A',)},
        {'dt': 'input-int', 'value': -5},
    ], ids=['numeric', 'str', 'bool', 'tuple', 'negative'])
    def test_no_constraint(self, arg):
        """Without any constraint there is nothing to validate."""
        assert validate_range_default(make_arg(**arg)) is None

    @pytest.mark.parametrize('arg, value', [
        ({'dt': 'input', 'value': 'text'}, 'text'),
        ({'dt': 'textarea', 'value': 'text'}, 'text'),
        ({'dt': 'checkbox', 'value': True}, True),
        ({'dt': 'filter', 'value': ('A',)}, ('A',)),
        ({'dt': 'datetime', 'value': date(2026, 10, 26)}, date(2026, 10, 26)),
    ], ids=['input', 'textarea', 'checkbox', 'filter', 'datetime'])
    def test_constraint_needs_a_numeric_value(self, arg, value):
        """A bound can not be compared with a str / bool / tuple / date value."""
        _assert_error(
            validate_range_default, make_arg(ge=0, **arg),
            message=f'Range constraint "ge" requires a numeric default value, got {value!r}',
        )

    @pytest.mark.parametrize('kwargs', [
        {'value': 5, 'ge': 5},
        {'value': 6, 'gt': 5},
        {'value': 5, 'le': 5},
        {'value': 4, 'lt': 5},
        {'value': 5, 'gt': 0, 'lt': 10},
        {'value': 0, 'ge': 0, 'le': 10},
        {'value': -5, 'gt': -10, 'le': 0},
        {'value': 0.5, 'dt': 'input-float', 'ge': 0.0, 'le': 1.0},
        {'value': 5, 'le': 15, 'lt': 10},
    ], ids=[
        'ge-boundary', 'gt-boundary', 'le-boundary', 'lt-boundary', 'inside', 'zero',
        'negative', 'float', 'stricter-lt',
    ])
    def test_value_inside_the_range(self, kwargs):
        assert validate_range_default(make_arg(**kwargs)) is None

    @pytest.mark.parametrize('kwargs, message', [
        ({'value': 4, 'ge': 5}, 'Default value 4 violates ge=5'),
        ({'value': 5, 'gt': 5}, 'Default value 5 violates gt=5'),
        ({'value': 6, 'le': 5}, 'Default value 6 violates le=5'),
        ({'value': 5, 'lt': 5}, 'Default value 5 violates lt=5'),
        ({'value': -5, 'ge': 0}, 'Default value -5 violates ge=0'),
        ({'value': 11, 'le': 10, 'ge': 0}, 'Default value 11 violates le=10'),
        # the stricter bound of a side is the one reported
        ({'value': 4, 'gt': 3, 'ge': 5}, 'Default value 4 violates ge=5'),
        ({'value': 12, 'le': 15, 'lt': 10}, 'Default value 12 violates lt=10'),
        # equal bounds on one side, the exclusive one wins
        ({'value': 5, 'ge': 5, 'gt': 5}, 'Default value 5 violates gt=5'),
        ({'value': 5, 'le': 5, 'lt': 5}, 'Default value 5 violates lt=5'),
        ({'value': 0.5, 'dt': 'input-float', 'ge': 1}, 'Default value 0.5 violates ge=1'),
    ], ids=[
        'ge', 'gt', 'le', 'lt', 'auto-ge0', 'le-inside', 'stricter-ge', 'stricter-lt',
        'ge-gt-tie', 'le-lt-tie', 'float',
    ])
    def test_value_out_of_range(self, kwargs, message):
        _assert_error(validate_range_default, make_arg(**kwargs), message=message)

    @pytest.mark.parametrize('kwargs, message', [
        ({'value': 0, 'ge': 5, 'le': -1}, 'Range is empty: ge=5 and le=-1'),
        ({'value': 0, 'gt': 5, 'lt': 5}, 'Range is empty: gt=5 and lt=5'),
        ({'value': 0, 'gt': 5, 'le': 5}, 'Range is empty: gt=5 and le=5'),
        ({'value': 5, 'ge': 5, 'lt': 5}, 'Range is empty: ge=5 and lt=5'),
        ({'value': 5, 'gt': 6, 'le': 6}, 'Range is empty: gt=6 and le=6'),
    ], ids=['ge-le', 'gt-lt', 'gt-le', 'ge-lt', 'gt-le-tight'])
    def test_empty_range(self, kwargs, message):
        _assert_error(validate_range_default, make_arg(**kwargs), message=message)

    def test_empty_range_is_reported_before_the_default_value(self):
        """No value can satisfy the bounds, the default value is not the problem."""
        _assert_error(
            validate_range_default, make_arg(value=-100, ge=5, le=-1),
            message='Range is empty: ge=5 and le=-1',
        )

    def test_non_numeric_value_is_reported_before_the_bounds(self):
        """A bound can not be compared with the value, the type is the first error."""
        _assert_error(
            validate_range_default, make_arg(dt='input', value='text', ge=5, le=-1),
            message='Range constraint "ge" requires a numeric default value, got \'text\'',
        )


class TestValidateRangeDefaultOptional:
    """
    The range constraints of an optional input bound its inner value.

    The enable flag is a bool, it is never compared with a bound, and the inner
    value is validated while the arg is disabled too, because it is stored and
    can be enabled again.
    """

    @staticmethod
    def make_optional(dt='input-int-optional', inner=5, enable=True, **kwargs):
        """
        Build an ArgData of an optional dt with the given inner value.

        Args:
            dt (str): Optional datatype
            inner (Any): Inner value
            enable (bool): Enable flag of the pair
            **kwargs: Additional ArgData fields, e.g. the range constraints

        Returns:
            ArgData:
        """
        return ArgData(dt=dt, value={'enable': enable, 'value': inner}, **kwargs)

    @pytest.mark.parametrize('kwargs', [
        {'inner': 5, 'ge': 0, 'le': 10},
        {'inner': 0, 'ge': 0},
        {'inner': 5, 'gt': 0, 'lt': 10},
        {'inner': True, 'enable': False},
        {'inner': 0.5, 'dt': 'input-float-optional', 'ge': 0.0, 'le': 1.0},
    ], ids=['inside', 'boundary', 'exclusive', 'no-constraint', 'float'])
    def test_valid_inner_value(self, kwargs):
        inner = kwargs.pop('inner')
        assert validate_range_default(self.make_optional(inner=inner, **kwargs)) is None

    @pytest.mark.parametrize('dt, inner, kwargs, message', [
        ('input-int-optional', 4, {'ge': 5}, 'Default value 4 violates ge=5'),
        ('input-int-optional', 11, {'le': 10}, 'Default value 11 violates le=10'),
        ('input-float-optional', 1.5, {'le': 1.0}, 'Default value 1.5 violates le=1.0'),
    ], ids=['ge', 'le', 'float'])
    def test_out_of_range_inner_value(self, dt, inner, kwargs, message):
        arg = self.make_optional(dt=dt, inner=inner, **kwargs)
        _assert_error(validate_range_default, arg, message=message)

    def test_the_disabled_value_is_validated_too(self):
        """A disabled inner value is stored and can be enabled again."""
        arg = self.make_optional(inner=11, enable=False, le=10)
        _assert_error(validate_range_default, arg, message='Default value 11 violates le=10')

    @pytest.mark.parametrize('dt', ['input-optional', 'input-line-optional'])
    def test_text_inner_value_has_no_range(self, dt):
        """The inner value of a text optional input is a str, a bound is meaningless."""
        arg = self.make_optional(dt=dt, inner='text', ge=0)
        _assert_error(
            validate_range_default, arg,
            message='Range constraint "ge" requires a numeric default value, got \'text\'',
        )

    def test_empty_range(self):
        arg = self.make_optional(inner=0, ge=5, le=-1)
        _assert_error(validate_range_default, arg, message='Range is empty: ge=5 and le=-1')
