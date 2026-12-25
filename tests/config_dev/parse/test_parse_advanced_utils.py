"""
Unit tests of the "advanced" attribute helpers shared by an arg and a group.

convert_advanced() normalizes the legacy bool syntax to the level numbers, a
value that is not a bool is returned as it is for the caller to validate.
validate_group_advanced() checks the raw level of a group before msgspec
converts the group, so an invalid value points at the "advanced" key instead of
the whole group. An arg keeps relying on msgspec for that check, its pipeline
tests live in parse_args/test_common.py.
"""

import pytest

from alasio.config.const import ADVANCED_MODIFIED, ADVANCED_NONE, ADVANCED_TOGGLE
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_advanced_utils import ADVANCED_LEVELS, convert_advanced, validate_group_advanced


class TestAdvancedLevels:
    def test_the_levels_of_the_runtime_constants(self):
        assert ADVANCED_LEVELS == (ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE)
        assert ADVANCED_LEVELS == (0, 1, 2)


class TestConvertAdvanced:
    def test_true_is_the_modified_level(self):
        """`advanced: true` put the setting behind the advanced settings, level 1."""
        result = convert_advanced(True)
        assert result == ADVANCED_MODIFIED
        assert type(result) is int

    def test_false_is_the_plain_level(self):
        result = convert_advanced(False)
        assert result == ADVANCED_NONE
        assert type(result) is int

    @pytest.mark.parametrize('level', [ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_a_level_is_returned_as_it_is(self, level):
        result = convert_advanced(level)
        assert result == level
        assert type(result) is int

    @pytest.mark.parametrize('value', [
        3, -1, '2', None, [1], 1.0, 1.5, {}, 'True',
    ], ids=[
        'too-high', 'negative', 'str', 'none', 'list', 'float-int',
        'float', 'dict', 'bool-str',
    ])
    def test_an_invalid_value_is_left_to_the_caller(self, value):
        """The conversion does not validate, an invalid value is passed through."""
        assert convert_advanced(value) == value


class TestValidateGroupAdvanced:
    @pytest.mark.parametrize('level', [ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_a_valid_level(self, level):
        assert validate_group_advanced(level, group='Group') is None
        assert validate_group_advanced(level) is None

    @pytest.mark.parametrize('value', [
        3, -1, '2', None, [1], 1.0, 1.5, {}, True, False,
    ], ids=[
        'too-high', 'negative', 'str', 'none', 'list', 'float-int',
        'float', 'dict', 'true', 'false',
    ])
    def test_an_invalid_level(self, value):
        """A bool is the legacy syntax: convert_advanced() must run before the check."""
        with pytest.raises(DefinitionError) as e:
            validate_group_advanced(value, group='Group')
        assert e.value.msg == f'Invalid group advanced: "{value}", expected 0, 1, 2 or a bool'
        assert e.value.keys == ['Group', 'advanced']
        assert e.value.value == value

    def test_the_group_name_is_optional(self):
        with pytest.raises(DefinitionError) as e:
            validate_group_advanced(3)
        assert e.value.keys == ['advanced']
        assert e.value.value == 3
