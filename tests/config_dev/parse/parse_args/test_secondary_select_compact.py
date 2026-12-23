"""
dt="secondary-select-compact": a display variant of dt="secondary-select".

The option_dict rules, the width and the data structure are the same as
dt="secondary-select": the frontend only picks a different input component (a
single option renders as static, a single group as a normal select, otherwise
the two column secondary select).
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestSecondarySelectCompact:
    def test_option_dict(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.dt == 'secondary-select-compact'
        assert arg.value == '1-2'
        assert arg.option_dict == {
            'chapter1': ['1-1', '1-2'],
            'chapter2': ['2-1', '2-2'],
        }
        assert arg.option is UNSET

    def test_single_group_single_option(self):
        """Any shape is accepted, the frontend decides the input component."""
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1]
""")
        assert arg.option_dict == {'chapter1': ['1-1']}

    def test_single_group_multiple_options(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 20261221_d2
option_dict:
  '20261221': [20261221_d1, 20261221_d2, 20261221_d3]
""")
        assert arg.option_dict == {'20261221': ['20261221_d1', '20261221_d2', '20261221_d3']}

    def test_empty_group_is_allowed(self):
        """An empty group is accepted like dt="secondary-select" accepts it."""
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: []
""")
        assert arg.option_dict == {'chapter1': ['1-1', '1-2'], 'chapter2': []}

    def test_dated_stage_names_with_same_suffix(self):
        """Two activity groups may hold the same stage suffix under different dates."""
        arg = parse_arg("""\
dt: secondary-select-compact
value: 20261221_d3
option_dict:
  '20261221': [20261221_d1, 20261221_d3]
  '20250520': [20250520_d1, 20250520_d3]
""")
        assert arg.value == '20261221_d3'
        assert arg.get_literal_groups() == {
            '20261221': ['20261221_d1', '20261221_d3'],
            '20250520': ['20250520_d1', '20250520_d3'],
        }

    def test_option_dict_keeps_group_order(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: jp-0
option_dict:
  cn_android: [cn_android-0, cn_android-1]
  en: [en-0]
  jp: [jp-0]
""")
        assert list(arg.option_dict) == ['cn_android', 'en', 'jp']

    def test_literal_groups(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert arg.get_literal_groups() == {'chapter1': ['1-1', '1-2'], 'chapter2': ['2-1', '2-2']}
        assert arg.get_literal() == "t.Literal['1-1', '1-2', '2-1', '2-2']"
        assert arg.get_anno(literal_ref='LITERAL_Campaign_Name') == 'LITERAL_Campaign_Name'

    def test_option_converted_to_option_dict(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-1
option:
  chapter1: [1-1, 1-2]
""")
        assert arg.option_dict == {'chapter1': ['1-1', '1-2']}
        assert arg.option is UNSET

    def test_default_width_is_not_stored(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width, expected', [
        ({'group': 1, 'option': 2}, {'group': 1, 'option': 2}),
        ({'group': 1.5}, {'group': 1.5}),
        ({'option': 2.5}, {'option': 2.5}),
        ({'group': 1, 'option': 1}, {'group': 1}),
    ], ids=['int', 'group-only', 'option-only', 'option-default-omitted'])
    def test_width_dict(self, width, expected):
        lines = '\n'.join(f'  {key}: {value}' for key, value in width.items())
        arg = parse_arg(f"""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width:
{lines}
""")
        assert arg.width == expected

    def test_width_scalar(self):
        arg = parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: 2
""")
        assert arg.width == 2

    @pytest.mark.parametrize('width', ['-1', '0', '6', '"wide"', 'true', '[1, 2]'])
    def test_invalid_width(self, width):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
width: {width}
""")
        assert '"width" is invalid' in str(e.value)


class TestSecondarySelectCompactValidate:
    def test_option_and_option_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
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
dt: secondary-select-compact
value: 1-1
""")
        assert 'dt="secondary-select-compact" must have "option" or "option_dict" defined' in str(e.value)

    def test_empty_option_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict: {}
""")
        assert '"option_dict" is empty' in str(e.value)

    def test_default_value_must_be_in_options(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: 2-3
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [2-1, 2-2]
""")
        assert 'Default value "2-3" is not in "option"' in str(e.value)

    def test_duplicate_option_in_groups(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [1-1, 2-2]
""")
        assert '"option" has duplicate value "1-1"' in str(e.value)

    def test_group_name_can_not_be_an_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: disabled
option_dict:
  disabled: [disabled]
""")
        assert '"option_dict" group name "disabled" cannot be in "option"' in str(e.value)

    def test_option_dict_must_be_dict_of_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: 1-1
option_dict: [1-1]
""")
        assert '"option_dict" must be a dict[str, list] if dt="secondary-select-compact"' in str(e.value)

    def test_option_dict_items_must_be_literal_items(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: secondary-select-compact
value: 1-2
option_dict:
  chapter1: [1-1, 1-2]
  chapter2: [{key: 1}, 2-2]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('key', ['ge', 'le', 'gt', 'lt'])
    def test_literal_has_no_range(self, key):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: secondary-select-compact
value: 1-1
option_dict:
  chapter1: [1-1, 1-2]
{key}: 0
""")
        assert (
            f'datatype "secondary-select-compact" is a literal, it must not have range constraint "{key}"'
        ) in str(e.value)
