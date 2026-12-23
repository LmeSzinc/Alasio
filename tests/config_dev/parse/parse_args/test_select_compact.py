"""
dt="select-compact": a display variant of dt="select".

The option rules, the literal and the data structure are the same as dt="select":
the frontend only picks a different input component (a single option renders as
static, more options render as a normal select).
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestSelectCompact:
    def test_str(self):
        arg = parse_arg("""\
dt: select-compact
value: option-A
option: [option-A, option-B]
""")
        assert arg.dt == 'select-compact'
        assert arg.value == 'option-A'
        assert arg.option == ['option-A', 'option-B']
        assert arg.get_anno() == "t.Literal['option-A', 'option-B']"

    def test_single_option(self):
        """A single option is valid, the frontend renders it as static."""
        arg = parse_arg("""\
dt: select-compact
value: campaign_main
option: [campaign_main]
""")
        assert arg.value == 'campaign_main'
        assert arg.get_literal_groups() == {'': ['campaign_main']}
        assert arg.get_anno() == "t.Literal['campaign_main']"

    def test_int_options(self):
        arg = parse_arg("""\
dt: select-compact
value: 1
option: [1, 2, 3]
""")
        assert arg.value == 1
        assert arg.get_anno() == 't.Literal[1, 2, 3]'

    def test_literal_ref(self):
        arg = parse_arg("""\
dt: select-compact
value: option-A
option: [option-A, option-B]
""")
        assert arg.get_literal_groups() == {'': ['option-A', 'option-B']}
        assert arg.get_literal() == "t.Literal['option-A', 'option-B']"
        assert arg.get_literal(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'
        assert arg.get_python_type(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'
        assert arg.get_anno(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'

    def test_prefixed_option_values(self):
        """Activity dated stage values are plain strings, two activities may share a stage suffix."""
        arg = parse_arg("""\
dt: select-compact
value: 20261221_d3
option: [20261221_d1, 20261221_d3, 20250520_d1, 20250520_d3]
""")
        assert arg.value == '20261221_d3'
        assert arg.option == ['20261221_d1', '20261221_d3', '20250520_d1', '20250520_d3']

    def test_option_dict_is_dropped(self):
        arg = parse_arg("""\
dt: select-compact
value: option-A
option: [option-A, option-B]
option_dict:
  group: [option-A]
""")
        assert arg.option_dict is UNSET
        assert arg.option == ['option-A', 'option-B']


class TestSelectCompactValidate:
    def test_option_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: option-A
""")
        assert 'datatype "select-compact" must have "option" defined' in str(e.value)

    def test_option_dict_does_not_replace_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: option-A
option_dict:
  group: [option-A]
""")
        assert 'datatype "select-compact" must have "option" defined' in str(e.value)

    def test_default_value_must_be_in_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: option-C
option: [option-A, option-B]
""")
        assert 'Default value "option-C" is not in "option"' in str(e.value)

    def test_option_must_not_be_empty(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: option-A
option: []
""")
        assert '"option" is empty' in str(e.value)

    def test_duplicate_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: option-A
option: [option-A, option-A]
""")
        assert '"option" has duplicate value "option-A"' in str(e.value)

    @pytest.mark.parametrize('option', ['A', '1', '1.5', 'true', '{key: 1}'])
    def test_option_must_be_list(self, option):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select-compact
value: A
option: {option}
""")
        assert '"option" must be a list' in str(e.value)

    def test_option_items_must_be_literal_items(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: B
option:
  - 2026-01-02T03:04:05Z
  - B
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('option', ['1.5', '!!binary QQ=='], ids=['float', 'bytes'])
    def test_non_literal_option_items(self, option):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select-compact
value: 1
option: [{option}, 1]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_unhashable_option_item(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: select-compact
value: B
option:
  - {key: 1}
  - B
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('key, value', [('ge', 1), ('le', 1), ('gt', 0), ('lt', 2)])
    def test_literal_has_no_range(self, key, value):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: select-compact
value: option-A
option: [option-A, option-B]
{key}: {value}
""")
        assert f'datatype "select-compact" is a literal, it must not have range constraint "{key}"' in str(e.value)
