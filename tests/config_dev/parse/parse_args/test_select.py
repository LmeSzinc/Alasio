"""
dt="select": one value out of "option".

The options become a python "t.Literal", so they must be valid literal items
and the default value must be one of them.
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestSelect:
    def test_str(self):
        arg = parse_arg("""\
dt: select
value: option-A
option: [option-A, option-B]
""")
        assert arg.value == 'option-A'
        assert arg.option == ['option-A', 'option-B']
        assert arg.get_anno() == "t.Literal['option-A', 'option-B']"

    def test_int_options(self):
        arg = parse_arg("""\
dt: select
value: 1
option: [1, 2, 3]
""")
        assert arg.value == 1
        assert arg.get_anno() == 't.Literal[1, 2, 3]'

    def test_bool_options(self):
        arg = parse_arg("""\
dt: select
value: false
option: [true, false]
""")
        assert arg.value is False
        assert arg.get_anno() == 't.Literal[True, False]'

    def test_literal_ref(self):
        """The module level literal variable replaces the inline literal."""
        arg = parse_arg("""\
dt: select
value: option-A
option: [option-A, option-B]
""")
        assert arg.get_literal_groups() == {'': ['option-A', 'option-B']}
        assert arg.get_literal() == "t.Literal['option-A', 'option-B']"
        assert arg.get_literal(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'
        assert arg.get_python_type(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'
        assert arg.get_anno(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'

    def test_option_dict_is_dropped(self):
        arg = parse_arg("""\
dt: select
value: option-A
option: [option-A, option-B]
option_dict:
  group: [option-A]
""")
        assert arg.option_dict is UNSET
        assert arg.option == ['option-A', 'option-B']

    def test_option_dict_does_not_replace_option(self):
        """dt="select" has a single level of options."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: option-A
option_dict:
  group: [option-A]
""")
        assert 'datatype "select" must have "option" defined' in str(e.value)


class TestSelectValidate:
    def test_option_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: option-A
""")
        assert 'datatype "select" must have "option" defined' in str(e.value)

    def test_default_value_must_be_in_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: option-C
option: [option-A, option-B]
""")
        assert 'Default value "option-C" is not in "option"' in str(e.value)

    def test_option_must_not_be_empty(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: option-A
option: []
""")
        assert '"option" is empty' in str(e.value)

    def test_duplicate_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: option-A
option: [option-A, option-A]
""")
        assert '"option" has duplicate value "option-A"' in str(e.value)

    @pytest.mark.parametrize('option', ['A', '1', '1.5', 'true', '{key: 1}'])
    def test_option_must_be_list(self, option):
        """A non list option (even a non-iterable one) is a definition error."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select
value: A
option: {option}
""")
        assert '"option" must be a list' in str(e.value)

    def test_option_items_must_be_literal_items(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: B
option:
  - 2026-01-02T03:04:05Z
  - B
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('option', ['1.5', '!!binary QQ=='], ids=['float', 'bytes'])
    def test_non_literal_option_items(self, option):
        """float and bytes are not supported by msgspec's Literal."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select
value: 1
option: [{option}, 1]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('value', ['1.5', '1.0', '!!binary QQ=='], ids=['float', 'float-int', 'bytes'])
    def test_default_value_must_be_a_literal_item(self, value):
        """float and bytes are not supported by msgspec's Literal."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select
value: {value}
option: [1, 2]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_bool_default_does_not_match_int_option(self):
        """bool and int are different literal items, True is not the option 1."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: true
option: [1, 2]
""")
        assert 'Default value "True" is not in "option"' in str(e.value)

    def test_unhashable_option_item(self):
        """A dict item can not be an option, report it as a definition error."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: B
option:
  - {key: 1}
  - B
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_list_option_item(self):
        """A list item is unhashable as well."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select
value: B
option:
  - [1, 2]
  - B
""")
        assert 'must be None/bool/int/str' in str(e.value)


class TestSelectWidth:
    """The popup is one column wide, so "width" is its width relative to the
    trigger: it can not be narrower than the trigger, so the values start at 1,
    which is the trigger width and the default that is not stored.
    """

    def test_default_width_is_not_stored(self):
        arg = parse_arg("""\
dt: select
value: option-A
option: [option-A, option-B]
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width', [1.5, 2, 2.5, 5, 5.0])
    def test_width_scalar(self, width):
        arg = parse_arg(f"""\
dt: select
value: option-A
option: [option-A, option-B]
width: {width}
""")
        assert arg.width == width

    @pytest.mark.parametrize('dt', ['select', 'select-compact'])
    def test_compact_validates_width_as_well(self, dt):
        arg = parse_arg(f"""\
dt: {dt}
value: option-A
option: [option-A, option-B]
width: 3
""")
        assert arg.width == 3

    def test_default_width_scalar_is_not_stored(self):
        """A width of 1 is the trigger width, so it stays unset."""
        arg = parse_arg("""\
dt: select
value: option-A
option: [option-A, option-B]
width: 1
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width, message', [
        ('-1', '"width" is invalid, Expected `int` >= 1'),
        ('0', '"width" is invalid, Expected `int` >= 1'),
        ('0.5', '"width" is invalid, Expected `float` >= 1.0'),
        ('0.9', '"width" is invalid, Expected `float` >= 1.0'),
        ('6', '"width" is invalid, Expected `int` <= 5'),
        ('5.1', '"width" is invalid, Expected `float` <= 5.0'),
        ('"wide"', '"width" is invalid, Expected `int | float`, got `str`'),
        ('true', '"width" is invalid, Expected `int | float`, got `bool`'),
        ('[1, 2]', '"width" is invalid, Expected `int | float`, got `array`'),
        ('{group: 1}', '"width" is invalid, Expected `int | float`, got `object`'),
    ], ids=[
        'int-low', 'int-zero', 'float-low', 'float-below-min', 'int-high', 'float-high',
        'str', 'bool', 'list', 'dict',
    ])
    def test_invalid_width_is_reported_through_the_pipeline(self, width, message):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select
value: option-A
option: [option-A, option-B]
width: {width}
""")
        assert e.value.msg == message
