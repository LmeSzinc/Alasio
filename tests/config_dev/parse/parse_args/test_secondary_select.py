"""
dt="secondary-select": one value out of a grouped option list.

The groups are only a navigation aid of the frontend, the stored value is the
option only. The default value may live in any group, but it must be an option.
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestSecondarySelect:
    def test_option_dict(self):
        arg = parse_arg("""\
dt: secondary-select
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.dt == 'secondary-select'
        assert arg.value == '1-2'
        assert arg.option_dict == {
            'chapter1': ['1-1', '1-2'],
            'chapter2': ['2-1', '2-2'],
        }
        assert arg.option is UNSET

    def test_option_dict_keeps_group_order(self):
        """Group order is what the frontend shows, keep it as defined."""
        arg = parse_arg("""\
dt: secondary-select
value: jp-0
option_dict:
  cn_android: [cn_android-0, cn_android-1]
  en: [en-0]
  jp: [jp-0]
""")
        assert list(arg.option_dict) == ['cn_android', 'en', 'jp']

    def test_literal_groups(self):
        """The literal items are grouped like "option_dict"."""
        arg = parse_arg("""\
dt: secondary-select
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.get_literal_groups() == [['1-1', '1-2'], ['2-1', '2-2']]
        assert arg.get_literal() == "t.Literal['1-1', '1-2', '2-1', '2-2']"
        assert arg.get_anno(literal_ref='LITERAL_Campaign_Name') == 'LITERAL_Campaign_Name'

    def test_option_dict_groups_may_be_prefixed_values(self):
        """Group names may be the i18n prefix of the values, not a value."""
        arg = parse_arg("""\
dt: secondary-select
value: cn_android-1
option_dict:
  cn_android: [cn_android-0, cn_android-1]
  jp: [jp-0]
""")
        assert arg.option_dict['cn_android'] == ['cn_android-0', 'cn_android-1']

    def test_option_converted_to_option_dict(self):
        """A dict given as "option" is moved to "option_dict"."""
        arg = parse_arg("""\
dt: secondary-select
value: 1-1
option:
  chapter1: [1-1, 1-2]
""")
        assert arg.option_dict == {'chapter1': ['1-1', '1-2']}
        assert arg.option is UNSET


class TestSecondarySelectValidate:
    def test_option_and_option_dict(self):
        """Both defined at the same time is ambiguous."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option:
  chapter1: [1-1]
option_dict:
  chapter1: [1-1]
""")
        assert 'cannot be defined at the same time' in str(e.value)

    def test_missing_option_and_option_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
""")
        assert 'must have "option" or "option_dict" defined' in str(e.value)

    def test_empty_option_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_dict: {}
""")
        assert '"option_dict" is empty' in str(e.value)

    def test_default_value_must_be_in_options(self):
        """The default value is one of the options, no matter the group."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 2-3
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert 'Default value "2-3" is not in "option"' in str(e.value)

    def test_duplicate_option_in_groups(self):
        """An option may only appear once, the value is the option only."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [1-1, 2-2]
""")
        assert '"option" has duplicate value "1-1"' in str(e.value)

    def test_group_name_can_not_be_an_option(self):
        """A group name colliding with an option makes the label ambiguous."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: disabled
option_dict:
  disabled: [disabled]
""")
        assert '"option_dict" group name "disabled" cannot be in "option"' in str(e.value)

    def test_option_dict_must_be_dict_of_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_dict: [1-1]
""")
        assert 'must be a dict[str, list]' in str(e.value)

    def test_option_dict_items_must_be_literal_items(self):
        """An unhashable item is reported as an invalid option, not as a bad option_dict."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [{key: 1}, 2-2]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('option', ['1.5', '!!binary QQ=='], ids=['float', 'bytes'])
    def test_non_literal_option_items(self, option):
        """float and bytes option items are rejected after the groups are flattened."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: disabled
option_dict:
  group: [{option}, disabled]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_bool_options(self):
        arg = parse_arg("""\
dt: secondary-select
value: disabled
option_dict:
  group: [disabled, true]
""")
        assert arg.option_dict == {'group': ['disabled', True]}


class TestSecondarySelectWidth:
    """Widths are multiples of one input box, defaulting to group 0.65, option 1."""

    def test_default_width(self):
        arg = parse_arg("""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
""")
        assert arg.width == {'group': 0.65, 'option': 1}
        assert arg.to_dict()['width'] == {'group': 0.65, 'option': 1}

    @pytest.mark.parametrize('width', [
        {'group': 0.65, 'option': 1},
        {'group': 1, 'option': 2},
        {'group': 1.5},
        {'option': 2.5},
    ])
    def test_width_dict(self, width):
        lines = '\n'.join(f'  {key}: {value}' for key, value in width.items())
        arg = parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width:
{lines}
""")
        assert arg.width == width

    @pytest.mark.parametrize('width', [1, 0.5, 1.5, 2.0])
    def test_width_scalar(self, width):
        arg = parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert arg.width == width

    @pytest.mark.parametrize('width', ['0', '-1', '-0.5'])
    def test_width_must_be_positive(self, width):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert 'must be greater than 0' in str(e.value)

    @pytest.mark.parametrize('width', ['"wide"', 'true', '[1, 2]'])
    def test_width_must_be_a_number_or_dict(self, width):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert 'must be an int or float' in str(e.value)

    @pytest.mark.parametrize('width', ['.nan', '.inf', '-.inf'])
    def test_width_must_be_finite(self, width):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert 'must be a finite number' in str(e.value)

    def test_width_dict_must_not_be_empty(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {}
""")
        assert 'must not be an empty dict' in str(e.value)

    @pytest.mark.parametrize('key', ['groups', 'options', 'value'])
    def test_width_unknown_key(self, key):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width:
  {key}: 1
""")
        assert f'unknown key "{key}"' in str(e.value)

    @pytest.mark.parametrize('width', ['0', '-1', '"wide"', 'true'])
    def test_width_dict_value_invalid(self, width):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width:
  group: {width}
""")
        assert 'must' in str(e.value)
