"""
Unit tests of the dt="secondary-select" width model and the width validators of
the select datatypes.

The dt-specific pipeline tests live in tests/config_dev/parse/parse_args/, these
tests call validate_secondary_select_width() and validate_select_width()
directly, so their contracts are pinned independently of the yaml pipeline: the
msgspec Struct rejects unknown columns, wrong types and values outside 0.05~5,
columns left at their defaults are omitted, and a select popup width is a single
number in 1~5.
"""

import pytest

from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_select_utils import (
    SecondarySelectWidth, validate_secondary_select_width, validate_select_width
)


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


class TestSecondarySelectWidthModel:
    def test_defaults(self):
        width = SecondarySelectWidth()
        assert width.group == 0.65
        assert width.option == 1


class TestValidateWidthDict:
    @pytest.mark.parametrize('width, expected', [
        ({}, {}),
        ({'group': 1, 'option': 2}, {'group': 1, 'option': 2}),
        ({'group': 1.5, 'option': 2.5}, {'group': 1.5, 'option': 2.5}),
        ({'group': 0.05, 'option': 5}, {'group': 0.05, 'option': 5}),
        ({'group': 0.05, 'option': 5.0}, {'group': 0.05, 'option': 5.0}),
        ({'group': 1}, {'group': 1}),
        ({'option': 2.5}, {'option': 2.5}),
        ({'option': 1}, {}),
        ({'group': 1, 'option': 1}, {'group': 1}),
    ], ids=[
        'empty', 'int', 'float', 'min-max', 'float-min-max', 'group-only', 'option-only',
        'option-default', 'option-default-omitted',
    ])
    def test_valid_dict(self, width, expected):
        assert validate_secondary_select_width(width) == expected

    @pytest.mark.parametrize('width, message', [
        ({'group': -1}, '"width" is invalid, Expected `int` >= 1 - at `$.group`'),
        ({'group': 0}, '"width" is invalid, Expected `int` >= 1 - at `$.group`'),
        ({'group': -0.5}, '"width" is invalid, Expected `float` >= 0.05 - at `$.group`'),
        ({'group': 0.0}, '"width" is invalid, Expected `float` >= 0.05 - at `$.group`'),
        ({'group': 0.04}, '"width" is invalid, Expected `float` >= 0.05 - at `$.group`'),
        ({'group': 6}, '"width" is invalid, Expected `int` <= 5 - at `$.group`'),
        ({'group': 5.1}, '"width" is invalid, Expected `float` <= 5.0 - at `$.group`'),
        ({'option': 0.0}, '"width" is invalid, Expected `float` >= 0.05 - at `$.option`'),
        ({'option': 5.1}, '"width" is invalid, Expected `float` <= 5.0 - at `$.option`'),
    ], ids=[
        'group-int-low', 'group-int-zero', 'group-float-low', 'group-float-zero', 'group-float-below-min',
        'group-int-high', 'group-float-high', 'option-low', 'option-high',
    ])
    def test_value_out_of_range(self, width, message):
        _assert_error(validate_secondary_select_width, width, message=message)

    @pytest.mark.parametrize('value, message', [
        (float('nan'), '"width" is invalid, Expected `float` >= 0.05 - at `$.group`'),
        (float('inf'), '"width" is invalid, Expected `float` <= 5.0 - at `$.group`'),
        (float('-inf'), '"width" is invalid, Expected `float` >= 0.05 - at `$.group`'),
    ], ids=['nan', 'inf', 'negative-inf'])
    def test_value_must_be_finite(self, value, message):
        _assert_error(validate_secondary_select_width, {'group': value}, message=message)

    @pytest.mark.parametrize('key', ['groups', 'options', 'Group'])
    def test_unknown_key(self, key):
        _assert_error(
            validate_secondary_select_width, {key: 1},
            message=f'"width" is invalid, Object contains unknown field `{key}`',
        )

    def test_key_must_be_str(self):
        _assert_error(
            validate_secondary_select_width, {1: 2},
            message='"width" is invalid, Expected `str` - at `key` in `$`',
        )

    @pytest.mark.parametrize('value, got', [
        ('wide', 'str'),
        (True, 'bool'),
        (None, 'null'),
        ([1], 'array'),
    ], ids=['str', 'bool', 'null', 'list'])
    def test_value_must_be_a_number(self, value, got):
        _assert_error(
            validate_secondary_select_width, {'group': value},
            message=f'"width" is invalid, Expected `int | float`, got `{got}` - at `$.group`',
        )


class TestValidateWidthScalar:
    @pytest.mark.parametrize('width', [0.05, 5, 0.5, 1.0, 1.5, 5.0], ids=['0.05', '5', '0.5', '1.0', '1.5', '5.0'])
    def test_valid_scalar(self, width):
        result = validate_secondary_select_width(width)
        assert result == width
        assert type(result) is type(width)

    def test_default_scalar_is_empty_dict(self):
        """A scalar of the default option width is all defaults."""
        assert validate_secondary_select_width(1) == {}

    @pytest.mark.parametrize('width, message', [
        (-1, '"width" is invalid, Expected `int` >= 1'),
        (0, '"width" is invalid, Expected `int` >= 1'),
        (-0.5, '"width" is invalid, Expected `float` >= 0.05'),
        (0.0, '"width" is invalid, Expected `float` >= 0.05'),
        (0.04, '"width" is invalid, Expected `float` >= 0.05'),
        (6, '"width" is invalid, Expected `int` <= 5'),
        (5.1, '"width" is invalid, Expected `float` <= 5.0'),
    ], ids=['int-low', 'int-zero', 'float-low', 'float-zero', 'float-below-min', 'int-high', 'float-high'])
    def test_scalar_out_of_range(self, width, message):
        _assert_error(validate_secondary_select_width, width, message=message)

    @pytest.mark.parametrize('width, got', [
        ('wide', 'str'),
        (True, 'bool'),
        (None, 'null'),
        ([1], 'array'),
    ], ids=['str', 'bool', 'null', 'list'])
    def test_scalar_must_be_a_number_or_dict(self, width, got):
        _assert_error(
            validate_secondary_select_width, width,
            message=f'"width" is invalid, Expected `int | float | object`, got `{got}`',
        )


class TestValidateSelectWidth:
    @pytest.mark.parametrize('width', [1, 2, 1.0, 1.5, 5, 5.0], ids=['1', '2', '1.0', '1.5', '5', '5.0'])
    def test_valid_scalar(self, width):
        result = validate_select_width(width)
        assert result == width
        assert type(result) is type(width)

    @pytest.mark.parametrize('width, message', [
        (-1, '"width" is invalid, Expected `int` >= 1'),
        (0, '"width" is invalid, Expected `int` >= 1'),
        (-0.5, '"width" is invalid, Expected `float` >= 1.0'),
        (0.0, '"width" is invalid, Expected `float` >= 1.0'),
        (0.9, '"width" is invalid, Expected `float` >= 1.0'),
        (6, '"width" is invalid, Expected `int` <= 5'),
        (5.1, '"width" is invalid, Expected `float` <= 5.0'),
    ], ids=['int-low', 'int-zero', 'float-low', 'float-zero', 'float-below-min', 'int-high', 'float-high'])
    def test_value_out_of_range(self, width, message):
        _assert_error(validate_select_width, width, message=message)

    @pytest.mark.parametrize('width, message', [
        (float('nan'), '"width" is invalid, Expected `float` >= 1.0'),
        (float('inf'), '"width" is invalid, Expected `float` <= 5.0'),
        (float('-inf'), '"width" is invalid, Expected `float` >= 1.0'),
    ], ids=['nan', 'inf', 'negative-inf'])
    def test_value_must_be_finite(self, width, message):
        _assert_error(validate_select_width, width, message=message)

    @pytest.mark.parametrize('width, got', [
        ('wide', 'str'),
        (True, 'bool'),
        (None, 'null'),
        ([1], 'array'),
        ({'group': 1}, 'object'),
    ], ids=['str', 'bool', 'null', 'list', 'dict'])
    def test_value_must_be_a_number(self, width, got):
        _assert_error(
            validate_select_width, width,
            message=f'"width" is invalid, Expected `int | float`, got `{got}`',
        )
