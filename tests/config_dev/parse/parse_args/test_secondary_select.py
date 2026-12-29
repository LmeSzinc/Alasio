"""
dt="secondary-select": one value out of a grouped option list.

The groups are only a navigation aid of the frontend, the stored value is the
item only. The default value may live in any group, but it must be an item.
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestSecondarySelect:
    def test_option_group(self):
        arg = parse_arg("""\
dt: secondary-select
value: 1-2
option_group:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.dt == 'secondary-select'
        assert arg.value == '1-2'
        assert arg.option_group == {
            'chapter1': ['1-1', '1-2'],
            'chapter2': ['2-1', '2-2'],
        }
        assert arg.option == ['1-1', '1-2', '2-1', '2-2']
        assert arg.option_dict is UNSET

    def test_option_group_keeps_group_order(self):
        """Group order is what the frontend shows, keep it as defined."""
        arg = parse_arg("""\
dt: secondary-select
value: jp-0
option_group:
  cn_android: [cn_android-0, cn_android-1]
  en: [en-0]
  jp: [jp-0]
""")
        assert list(arg.option_group) == ['cn_android', 'en', 'jp']
        assert arg.option == ['cn_android-0', 'cn_android-1', 'en-0', 'jp-0']

    def test_literal_groups(self):
        """The literal items are grouped by "option_group"."""
        arg = parse_arg("""\
dt: secondary-select
value: 1-2
option_group:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.get_literal_groups() == {'chapter1': ['1-1', '1-2'], 'chapter2': ['2-1', '2-2']}
        assert arg.get_literal() == "t.Literal['1-1', '1-2', '2-1', '2-2']"

    def test_literal_groups_keep_group_order(self):
        """Neither the groups nor the items are sorted into the literal."""
        arg = parse_arg("""\
dt: secondary-select
value: 2-1
option_group:
  chapter2: [2-2, 2-1]
  chapter1: [1-1]
""")
        assert arg.get_literal_groups() == {'chapter2': ['2-2', '2-1'], 'chapter1': ['1-1']}
        assert arg.get_literal() == "t.Literal['2-2', '2-1', '1-1']"

    def test_option_group_groups_may_be_prefixed_values(self):
        """Group names may be the i18n prefix of the values, not a value."""
        arg = parse_arg("""\
dt: secondary-select
value: cn_android-1
option_group:
  cn_android: [cn_android-0, cn_android-1]
  jp: [jp-0]
""")
        assert arg.option_group['cn_android'] == ['cn_android-0', 'cn_android-1']

    def test_empty_group_is_allowed(self):
        """A group without an item stays as a group of the popup."""
        arg = parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
  chapter2: []
""")
        assert arg.option_group == {'chapter1': ['1-1', '1-2'], 'chapter2': []}
        assert arg.option == ['1-1', '1-2']

    def test_bool_options(self):
        arg = parse_arg("""\
dt: secondary-select
value: disabled
option_group:
  group: [disabled, true]
""")
        assert arg.option_group == {'group': ['disabled', True]}


class TestSecondarySelectValidate:
    def test_option_is_rejected(self):
        """The groups are declared in "option_group", a dict "option" is gone."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option:
  chapter1: [1-1]
""")
        assert e.value.msg == (
            'datatype "secondary-select" must not have "option" defined, '
            'declare the groups in "option_group"')

    def test_option_dict_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1]
""")
        assert e.value.msg == (
            'datatype "secondary-select" must not have "option_dict" defined, '
            'use "option_group"')

    def test_missing_option_group(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
""")
        assert e.value.msg == 'datatype "secondary-select" must have "option_group" defined'

    def test_empty_option_group(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group: {}
""")
        assert e.value.msg == '"option_group" is empty'

    def test_option_group_must_be_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group: [1-1]
""")
        assert e.value.msg == '"option_group" must be a dict'

    def test_option_group_key_must_be_a_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  1: [1-1]
""")
        assert e.value.msg == '"option_group" key "1" is not a non-empty str'

    def test_option_group_value_must_be_a_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: 1-1
""")
        assert e.value.msg == '"option_group" value of "chapter1" must be a list'

    def test_only_empty_groups(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: []
""")
        assert e.value.msg == '"option_group" has no item'

    def test_default_value_must_be_in_option_group(self):
        """The default value is one of the items, no matter the group."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 2-3
option_group:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert e.value.msg == 'Default value "2-3" is not in "option_group"'

    def test_duplicate_item_in_groups(self):
        """An item may only appear once, the value is the item only."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
  chapter2: [1-1, 2-2]
""")
        assert e.value.msg == '"option_group" has duplicate item "1-1"'

    def test_group_name_can_not_be_an_item(self):
        """A group name colliding with an item makes the label ambiguous."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: disabled
option_group:
  disabled: [disabled]
""")
        assert e.value.msg == '"option_group" group name "disabled" is also an item'

    def test_option_group_items_must_be_literal_items(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-2
option_group:
  chapter1: [1-1, 1-2]
  chapter2: [{key: 1}, 2-2]
""")
        assert 'must be None/bool/int/str' in e.value.msg

    @pytest.mark.parametrize('option', ['1.5', '!!binary QQ=='], ids=['float', 'bytes'])
    def test_non_literal_items(self, option):
        """float and bytes items are rejected after the groups are flattened."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: disabled
option_group:
  group: [{option}, disabled]
""")
        assert 'must be None/bool/int/str' in e.value.msg


class TestSecondarySelectWidth:
    """Widths are multiples of one input box, defaulting to group 0.65, option 1.

    A width left at the defaults stays unset, the frontend falls back to the
    default columns when the config json has no "width".
    """

    def test_default_width_is_not_stored(self):
        arg = parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width, expected', [
        ({'group': 1, 'option': 2}, {'group': 1, 'option': 2}),
        ({'group': 1.5}, {'group': 1.5}),
        ({'option': 2.5}, {'option': 2.5}),
        ({'group': 0.05, 'option': 5}, {'group': 0.05, 'option': 5}),
        ({'group': 1, 'option': 1}, {'group': 1}),
    ], ids=['int', 'group-only', 'option-only', 'min-max', 'option-default-omitted'])
    def test_width_dict(self, width, expected):
        lines = '\n'.join(f'  {key}: {value}' for key, value in width.items())
        arg = parse_arg(f"""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
width:
{lines}
""")
        assert arg.width == expected

    @pytest.mark.parametrize('width', [0.05, 0.5, 1.0, 1.5, 2.0, 5])
    def test_width_scalar(self, width):
        arg = parse_arg(f"""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert arg.width == width

    def test_default_width_scalar_is_not_stored(self):
        """A scalar of the default option column width leaves width unset."""
        arg = parse_arg("""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
width: 1
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width, message', [
        ('-1', '"width" is invalid, Expected `int` >= 1'),
        ('0', '"width" is invalid, Expected `int` >= 1'),
        ('-0.5', '"width" is invalid, Expected `float` >= 0.05'),
        ('0.0', '"width" is invalid, Expected `float` >= 0.05'),
        ('0.04', '"width" is invalid, Expected `float` >= 0.05'),
        ('6', '"width" is invalid, Expected `int` <= 5'),
        ('"wide"', '"width" is invalid, Expected `int | float | object`, got `str`'),
        ('true', '"width" is invalid, Expected `int | float | object`, got `bool`'),
        ('[1, 2]', '"width" is invalid, Expected `int | float | object`, got `array`'),
    ], ids=['int-low', 'int-zero', 'float-low', 'float-zero', 'float-below-min', 'int-high', 'str', 'bool', 'list'])
    def test_invalid_width_is_reported_through_the_pipeline(self, width, message):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_group:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert e.value.msg == message
