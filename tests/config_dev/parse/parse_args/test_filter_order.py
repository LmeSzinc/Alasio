"""
dt="filter-order": an ordered subset of "option".

"option" is the universe of items the editor can add, the value is the user
order of a part of it: every item of the value must be an option and no item of
either list may repeat. The value is defined as "item-A > item-B" (or as a
list), it is normalized to a tuple before validation and storage.
"""

import pytest

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestFilterOrder:
    def test_value_is_split(self):
        arg = parse_arg("""\
dt: filter-order
value: |-
  Fleet-1 > Fleet-2 > Submarine
option: [Fleet-1, Fleet-2, Fleet-3, Fleet-4, Submarine]
""")
        assert arg.dt == 'filter-order'
        assert arg.value == ('Fleet-1', 'Fleet-2', 'Submarine')
        assert arg.get_anno() == "t.Tuple[t.Literal['Fleet-1', 'Fleet-2', 'Fleet-3', 'Fleet-4', 'Submarine'], ...]"

    def test_literal(self):
        """The value type is a tuple of the "option" literal."""
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1 > Fleet-2
option: [Fleet-1, Fleet-2, Fleet-3]
""")
        assert arg.get_literal_groups() == {'': ['Fleet-1', 'Fleet-2', 'Fleet-3']}
        assert arg.get_literal() == "t.Literal['Fleet-1', 'Fleet-2', 'Fleet-3']"
        assert arg.get_python_type() == "t.Tuple[t.Literal['Fleet-1', 'Fleet-2', 'Fleet-3'], ...]"

    def test_literal_ref(self):
        """The module level literal variable replaces the inline literal."""
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1
option: [Fleet-1, Fleet-2]
""")
        assert arg.get_literal(literal_ref='LITERAL_Group_Arg') == 'LITERAL_Group_Arg'
        assert arg.get_python_type(literal_ref='LITERAL_Group_Arg') == 't.Tuple[LITERAL_Group_Arg, ...]'
        assert arg.get_anno(literal_ref='LITERAL_Group_Arg') == 't.Tuple[LITERAL_Group_Arg, ...]'

    def test_order_is_kept(self):
        """The value order is the priority order, keep it as defined."""
        arg = parse_arg("""\
dt: filter-order
value: Submarine > Fleet-4 > Fleet-1
option: [Fleet-1, Fleet-4, Submarine]
""")
        assert arg.value == ('Submarine', 'Fleet-4', 'Fleet-1')

    def test_spaces_are_stripped(self):
        arg = parse_arg("""\
dt: filter-order
value: ' Fleet-1   >Fleet-2>  Submarine '
option: [Fleet-1, Fleet-2, Submarine]
""")
        assert arg.value == ('Fleet-1', 'Fleet-2', 'Submarine')

    def test_list_value_is_normalized_to_tuple(self):
        arg = parse_arg("""\
dt: filter-order
value: [Fleet-2, Fleet-1]
option: [Fleet-1, Fleet-2, Fleet-3]
""")
        assert arg.value == ('Fleet-2', 'Fleet-1')

    def test_items_are_not_limited_to_str(self):
        """The items are python literal items, not necessarily str."""
        arg = parse_arg("""\
dt: filter-order
value: [2, 1]
option: [1, 2, 3]
""")
        assert arg.value == (2, 1)
        assert arg.option == [1, 2, 3]

    def test_empty_value(self):
        arg = parse_arg("""\
dt: filter-order
value: []
option: [Fleet-1, Fleet-2]
""")
        assert arg.value == ()

    def test_partial_subset(self):
        """Unused options stay in "option", they are the source of the editor."""
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1
option: [Fleet-1, Fleet-2, Fleet-3]
""")
        assert arg.value == ('Fleet-1',)
        assert arg.option == ['Fleet-1', 'Fleet-2', 'Fleet-3']

    def test_option_order_is_kept(self):
        """The option order is what the frontend offers, keep it as defined."""
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1
option: [Fleet-3, Fleet-1, Fleet-2]
""")
        assert arg.option == ['Fleet-3', 'Fleet-1', 'Fleet-2']

    def test_option_dict_is_rejected(self):
        """A two level order is its own datatype, the flat one must not take the
        secondary options of it."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: PlateT4
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == (
            'datatype "filter-order" must not have "option_dict" defined, '
            'use "filter-order-select", "filter-order-select-group" or "filter-order-pair"')

    def test_option_command_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: []
option: [Fleet-1]
option_command: [shortest]
""")
        assert e.value.msg == (
            'datatype "filter-order" must not have "option_command" defined, '
            'use "filter-order-pair" or "filter-order-group"')

    def test_level_separator_is_legal_without_secondary_options(self):
        """An arg without secondary options never splits an item, its names may
        hold the level separator: "Fleet-1" is a legal item here."""
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1 > Fleet-2
option: [Fleet-1, Fleet-2]
""")
        assert arg.value == ('Fleet-1', 'Fleet-2')
        assert arg.get_literal_groups() == {'': ['Fleet-1', 'Fleet-2']}

    def test_vert_layout_by_default(self):
        arg = parse_arg("""\
dt: filter-order
value: Fleet-1
option: [Fleet-1]
""")
        assert arg.layout == 'vert'


class TestFilterOrderSelect:
    """
    dt="filter-order-select" with "option_dict": every item of the value carries
    one of its own secondary options as "item-option", a primary item is used
    once.
    """

    def test_composite_items(self):
        arg = parse_arg("""\
dt: filter-order-select
value: PlateT4-gun > BookT3-red > Chip
option: [PlateT4, BookT3, Chip, PR]
option_dict:
  PlateT4: [gun, general]
  BookT3: [red, blue]
""")
        assert arg.value == ('PlateT4-gun', 'BookT3-red', 'Chip')
        assert arg.option_dict == {'PlateT4': ['gun', 'general'], 'BookT3': ['red', 'blue']}
        assert arg.layout == 'vert'

    def test_literal_is_the_expanded_items(self):
        """The literal holds the pairs, a secondary option of another item is
        not a legal item of the value."""
        arg = parse_arg("""\
dt: filter-order-select
value: PlateT4-gun
option: [PlateT4, BookT3, Chip]
option_dict:
  PlateT4: [gun, general]
  BookT3: [red]
""")
        assert arg.get_literal_groups() == {'': [
            'PlateT4-gun', 'PlateT4-general', 'BookT3-red', 'Chip',
        ]}
        assert arg.get_python_type() == (
            "t.Tuple[t.Literal['PlateT4-gun', 'PlateT4-general', 'BookT3-red', 'Chip'], ...]")

    def test_literal_ref(self):
        arg = parse_arg("""\
dt: filter-order-select
value: PlateT4-gun
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert arg.get_anno(literal_ref='LITERAL_G_A') == 't.Tuple[LITERAL_G_A, ...]'

    def test_list_value(self):
        arg = parse_arg("""\
dt: filter-order-select
value: [PlateT4-general, Chip]
option: [PlateT4, Chip]
option_dict:
  PlateT4: [gun, general]
""")
        assert arg.value == ('PlateT4-general', 'Chip')

    def test_empty_value(self):
        arg = parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert arg.value == ()

    def test_primary_without_secondary(self):
        """An item without an entry in "option_dict" is stored as itself."""
        arg = parse_arg("""\
dt: filter-order-select
value: Chip
option: [PlateT4, Chip]
option_dict:
  PlateT4: [gun]
""")
        assert arg.value == ('Chip',)

    def test_primary_must_specify_secondary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT4
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'Default value "PlateT4" must specify its secondary option'

    def test_secondary_must_belong_to_the_primary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT4-red
option: [PlateT4, BookT3]
option_dict:
  PlateT4: [gun]
  BookT3: [red]
""")
        assert e.value.msg == 'Default value "PlateT4-red" is not a valid item of "PlateT4"'

    def test_primary_without_secondary_must_not_carry_one(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: Chip-gun
option: [Chip]
option_dict:
  Chip2: [gun]
""")
        # the option_dict key is reported first, it is not in "option"
        assert '"option_dict" key "Chip2" is not in "option"' in str(e.value)

    def test_primary_without_secondary_must_not_carry_one_with_valid_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: Chip-gun
option: [PlateT4, Chip]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'Default value "Chip-gun" is not a valid item of "Chip"'

    def test_primary_must_be_in_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT5-gun
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'Default value "PlateT5-gun" is not in "option"'

    def test_duplicate_primary(self):
        """A primary item is used once, the editor shows one row per primary."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT4-gun > PlateT4-general
option: [PlateT4]
option_dict:
  PlateT4: [gun, general]
""")
        assert e.value.msg == 'Default value has duplicate item "PlateT4"'

    def test_empty_item(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT4-gun > > Chip
option: [PlateT4, Chip]
option_dict:
  PlateT4: [gun]
""")
        assert 'Default value "" is not a valid item' in str(e.value)

    def test_empty_secondary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: 'PlateT4-'
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'is not a valid item' in str(e.value)

    def test_value_item_must_be_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: [1]
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'must be a str if "option_dict" is defined' in str(e.value)

    def test_option_items_must_be_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: ['1-gun']
option: [1]
option_dict:
  '1': [gun]
""")
        assert '"option" item "1" must be a str if "option_dict" is defined' in str(e.value)

    def test_option_dict_key_not_in_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: PlateT4-gun
option: [PlateT4]
option_dict:
  PlateT5: [gun]
""")
        assert e.value.msg == '"option_dict" key "PlateT5" is not in "option"'

    @pytest.mark.parametrize('option_dict, message', [
        ('[gun]', '"option_dict" must be a dict'),
    ], ids=['list'])
    def test_option_dict_must_be_a_dict(self, option_dict, message):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict: {option_dict}
""")
        assert e.value.msg == message

    def test_option_dict_value_must_be_a_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: gun
""")
        assert e.value.msg == '"option_dict" value of "PlateT4" must be a list'

    def test_option_dict_value_must_not_be_empty(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: []
""")
        assert e.value.msg == '"option_dict" value of "PlateT4" is empty'

    def test_option_dict_item_must_be_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: [1]
""")
        assert e.value.msg == '"option_dict" item "1" must be a str'

    def test_option_dict_duplicate_item(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: [gun, gun]
""")
        assert e.value.msg == '"option_dict" value of "PlateT4" has duplicate item "gun"'

    def test_separator_in_option(self):
        """A primary item can not hold the item-option separator."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: ['Plate-T4']
option_dict:
  'Plate-T4': [gun]
""")
        assert e.value.msg == '"option" item "Plate-T4" must not contain "-", it separates the secondary option'

    def test_separator_in_secondary(self):
        """A secondary option may hold the separator, the split takes the first one."""
        arg = parse_arg("""\
dt: filter-order-select
value: PlateT4-gun-x
option: [PlateT4]
option_dict:
  PlateT4: ['gun-x']
""")
        assert arg.value == ('PlateT4-gun-x',)
        assert arg.get_literal_groups() == {'': ['PlateT4-gun-x']}

    def test_list_separator_in_option(self):
        """>" separates the items of a value, so a primary item can not hold one."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: []
option: ['Plate>T4']
""")
        assert e.value.msg == (
            '"option" item "Plate>T4" must not contain ">", it separates the items of the value')

    def test_list_separator_in_secondary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: ['gun>x']
""")
        assert e.value.msg == (
            '"option_dict" item of "PlateT4" "gun>x" must not contain ">", '
            'it separates the items of the value')

    def test_list_separator_is_checked_without_secondary_options(self):
        """The rule is not limited to an arg with "option_dict"."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: []
option: ['PlateT4>x']
""")
        assert 'must not contain ">"' in str(e.value)

    def test_separator_is_checked_in_value(self):
        """A value item holding a list separator is not a legal item either."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: ['PlateT4-gun>x']
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'is not a valid item of "PlateT4"' in str(e.value)

    def test_value_must_be_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: 1
option: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'Value of "filter-order-select" datatype must be a list' in str(e.value)

    def test_item_can_not_share_a_name_with_a_secondary_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4, red]
option_dict:
  PlateT4: [red, blue]
""")
        assert e.value.msg == '"option" item "red" is also an option in "option_dict"'

    def test_secondary_option_may_repeat_across_items(self):
        arg = parse_arg("""\
dt: filter-order-select
value: [BookT3-red, BookT2-red]
option: [BookT3, BookT2]
option_dict:
  BookT3: [red, blue]
  BookT2: [red, blue]
""")
        assert arg.value == ('BookT3-red', 'BookT2-red')


class TestFilterOrderValidate:
    def test_option_required(self):
        """The editor adds items out of "option", so it is not optional."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1 > Fleet-2
""")
        assert 'datatype "filter-order" must have "option" defined' in str(e.value)

    def test_option_must_be_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1
option: Fleet-1
""")
        assert '"option" must be a list' in str(e.value)

    def test_option_must_not_be_empty(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1
option: []
""")
        assert '"option" is empty' in str(e.value)

    def test_unhashable_option_item(self):
        """A dict item can not be an option, report it as a definition error."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1
option: [{key: 1}, Fleet-1]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    @pytest.mark.parametrize('option', [
        '2026-10-26',
        '1.5',
        '!!binary QQ==',
    ], ids=['date', 'float', 'bytes'])
    def test_non_literal_option_item(self, option):
        """A hashable but non-literal item would generate an invalid Literal."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: filter-order
value: []
option: [{option}, Fleet-1]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_bool_items(self):
        """bool is a literal item supported by msgspec."""
        arg = parse_arg("""\
dt: filter-order
value: [true, false]
option: [true, false]
""")
        assert arg.value == (True, False)

    def test_duplicate_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1
option: [Fleet-1, Fleet-1, Fleet-2]
""")
        assert '"option" has duplicate value "Fleet-1"' in str(e.value)

    def test_value_item_must_be_in_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1 > Fleet-9
option: [Fleet-1, Fleet-2]
""")
        assert 'Default value "Fleet-9" is not in "option"' in str(e.value)

    def test_duplicate_value_item(self):
        """An item can not be used twice, the editor shows it once per row."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: Fleet-1 > Fleet-2 > Fleet-1
option: [Fleet-1, Fleet-2]
""")
        assert 'Default value has duplicate value "Fleet-1"' in str(e.value)

    def test_value_must_be_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: 1
option: ['1', '2']
""")
        assert 'Value of "filter-order" datatype must be a list' in str(e.value)

    def test_unhashable_value_item(self):
        """The option lookup hashes the value item, report it as a definition error."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order
value: [{key: 1}]
option: [Fleet-1]
""")
        assert 'must be None/bool/int/str' in str(e.value)

    def test_option_dict_required(self):
        """The two level datatypes are explicit about their second level."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
""")
        assert e.value.msg == 'datatype "filter-order-select" must have "option_dict" defined'

    def test_option_command_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select
value: []
option: [PlateT4]
option_dict:
  PlateT4: [gun]
option_command: [shortest]
""")
        assert e.value.msg == (
            'datatype "filter-order-select" must not have "option_command" defined, '
            'use "filter-order-pair" or "filter-order-group"')


class TestFilterOrderPair:
    """
    dt="filter-order-pair": the whole "item-option" is the identity, so several
    options of one item may coexist.
    """

    def test_pairs_of_one_item_coexist(self):
        arg = parse_arg("""\
dt: filter-order-pair
value: UrgentCube-1:30 > UrgentCube-3 > ExtraCube-0:30
option: [UrgentCube, ExtraCube, Major]
option_dict:
  UrgentCube: ['1:30', '3', '6']
  ExtraCube: ['0:30', '1:30']
""")
        assert arg.value == ('UrgentCube-1:30', 'UrgentCube-3', 'ExtraCube-0:30')
        assert arg.layout == 'vert'

    def test_literal_is_the_expanded_items(self):
        arg = parse_arg("""\
dt: filter-order-pair
value: UrgentCube-1:30
option: [UrgentCube, Major]
option_dict:
  UrgentCube: ['1:30', '3']
""")
        assert arg.get_literal_groups() == {'': [
            'UrgentCube-1:30', 'UrgentCube-3', 'Major',
        ]}

    def test_duplicate_pair(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: UrgentCube-1:30 > UrgentCube-1:30
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30', '3']
""")
        assert e.value.msg == 'Default value has duplicate value "UrgentCube-1:30"'

    def test_bare_primary_of_a_declared_item(self):
        """An item that declares options is written with one of them."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: UrgentCube > Major
option: [UrgentCube, Major]
option_dict:
  UrgentCube: ['1:30']
""")
        assert e.value.msg == 'Default value "UrgentCube" must specify its secondary option'

    def test_bare_primary_without_options(self):
        arg = parse_arg("""\
dt: filter-order-pair
value: Major > DailyChip
option: [Major, DailyChip, UrgentCube]
option_dict:
  UrgentCube: ['1:30']
""")
        assert arg.value == ('Major', 'DailyChip')

    def test_option_command(self):
        arg = parse_arg("""\
dt: filter-order-pair
value: UrgentCube-1:30 > shortest
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: [shortest]
""")
        assert arg.value == ('UrgentCube-1:30', 'shortest')
        assert arg.option_command == ['shortest']

    def test_empty_option_command_is_dropped(self):
        arg = parse_arg("""\
dt: filter-order-pair
value: []
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: []
""")
        assert 'option_command' not in arg.to_dict()

    def test_unknown_command(self):
        """An entry that is neither a pair nor a declared command is rejected."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: shortest
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: [reset]
""")
        assert e.value.msg == 'Default value "shortest" is not in "option"'

    def test_duplicate_command(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: shortest > shortest
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: [shortest]
""")
        assert e.value.msg == 'Default value has duplicate value "shortest"'

    @pytest.mark.parametrize('option_command, message', [
        ('shortest', '"option_command" must be a list'),
        ('[1]', '"option_command" item "1" must be a str'),
        ('[]', None),
    ], ids=['not-list', 'not-str', 'empty'])
    def test_option_command_shape(self, option_command, message):
        yaml = f"""\
dt: filter-order-pair
value: []
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: {option_command}
"""
        if message is None:
            assert parse_arg(yaml).value == ()
        else:
            with pytest.raises(DefinitionError) as e:
                parse_arg(yaml)
            assert e.value.msg == message

    def test_command_can_not_be_an_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: []
option: [Major, UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: [Major]
""")
        assert e.value.msg == '"option_command" item "Major" is in "option"'

    def test_command_can_not_hold_a_separator(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: []
option: [UrgentCube]
option_dict:
  UrgentCube: ['1:30']
option_command: ['some-token']
""")
        assert '"option_command" item "some-token" must not contain' in str(e.value)

    def test_option_dict_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: []
option: [UrgentCube]
""")
        assert e.value.msg == 'datatype "filter-order-pair" must have "option_dict" defined'

    def test_custom_separator_is_not_a_level_separator(self):
        """The level is "item-option", a value in the secondary option may hold
        the level separator only after the first one."""
        arg = parse_arg("""\
dt: filter-order-pair
value: BookT3-1:30
option: [BookT3]
option_dict:
  BookT3: ['1:30']
""")
        assert arg.value == ('BookT3-1:30',)

    def test_item_can_not_share_a_name_with_a_secondary_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-pair
value: []
option: [UrgentCube, red]
option_dict:
  UrgentCube: [red, blue]
""")
        assert e.value.msg == '"option" item "red" is also an option in "option_dict"'


class TestFilterOrderGroup:
    """
    dt="filter-order-group": the value holds the option itself, the display
    groups come from "option_group"; options are unique across groups and
    option_command is stored as itself.
    """

    def test_value_is_the_option_itself(self):
        arg = parse_arg("""\
dt: filter-order-group
value: SameT4 > RedT4 > Major
option_group:
  BookT4: [SameT4, RedT4, BlueT4]
  Other: [Major, DailyChip]
""")
        assert arg.value == ('SameT4', 'RedT4', 'Major')
        assert arg.option_group == {
            'BookT4': ['SameT4', 'RedT4', 'BlueT4'],
            'Other': ['Major', 'DailyChip'],
        }
        # The flat option list is derived from option_group, in group order
        assert arg.option == ['SameT4', 'RedT4', 'BlueT4', 'Major', 'DailyChip']
        assert arg.layout == 'vert'

    def test_option_dict_is_not_in_payload(self):
        arg = parse_arg("""\
dt: filter-order-group
value: SameT4
option_group:
  BookT4: [SameT4, RedT4]
""")
        data = arg.to_dict()
        assert 'option_dict' not in data
        assert data['option_group'] == {'BookT4': ['SameT4', 'RedT4']}
        assert data['option'] == ['SameT4', 'RedT4']

    def test_literal_is_the_options_themselves(self):
        arg = parse_arg("""\
dt: filter-order-group
value: SameT4
option_group:
  BookT4: [SameT4, RedT4, BlueT4]
  Other: [Major]
""")
        assert arg.get_literal_groups() == {'': [
            'SameT4', 'RedT4', 'BlueT4', 'Major',
        ]}
        assert arg.get_python_type() == (
            "t.Tuple[t.Literal['SameT4', 'RedT4', 'BlueT4', 'Major'], ...]")

    def test_literal_includes_option_command(self):
        arg = parse_arg("""\
dt: filter-order-group
value: RedT4 > first
option_group:
  BookT4: [RedT4, BlueT4]
option_command: [first]
""")
        assert arg.get_literal_groups() == {'': ['RedT4', 'BlueT4', 'first']}
        assert arg.option_command == ['first']

    def test_duplicate_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: RedT4 > RedT4
option_group:
  BookT4: [RedT4, BlueT4]
""")
        assert e.value.msg == 'Default value has duplicate value "RedT4"'

    def test_group_name_is_not_a_valid_option(self):
        """A group name labels the group, it never enters the value."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: BookT4
option_group:
  BookT4: [RedT4]
""")
        assert e.value.msg == 'Default value "BookT4" is not a valid option'

    def test_plain_option_in_a_group_is_legal(self):
        arg = parse_arg("""\
dt: filter-order-group
value: Major > DailyChip
option_group:
  BookT4: [RedT4]
  Other: [Major, DailyChip]
""")
        assert arg.value == ('Major', 'DailyChip')

    def test_unknown_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: Gone
option_group:
  BookT4: [RedT4]
""")
        assert e.value.msg == 'Default value "Gone" is not a valid option'

    def test_option_must_be_unique_across_groups(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4, Same]
  BookT3: [RedT3, Same]
""")
        assert e.value.msg == '"option_group" has duplicate item "Same"'

    def test_duplicate_option_in_one_group(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4, RedT4]
""")
        assert e.value.msg == '"option_group" has duplicate item "RedT4"'

    def test_separator_in_option_is_legal(self):
        """The value is never split, so an option may hold the level separator."""
        arg = parse_arg("""\
dt: filter-order-group
value: Red-T4
option_group:
  BookT4: [Red-T4]
""")
        assert arg.value == ('Red-T4',)

    def test_list_separator_in_option_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: ['Red>T4']
""")
        assert e.value.msg == (
            '"option" item "Red>T4" must not contain ">", it separates the items of the value')

    def test_option_command(self):
        arg = parse_arg("""\
dt: filter-order-group
value: RedT4 > first
option_group:
  BookT4: [RedT4]
option_command: [first]
""")
        assert arg.value == ('RedT4', 'first')
        assert arg.option_command == ['first']

    def test_unknown_command(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: shortest
option_group:
  BookT4: [RedT4]
option_command: [reset]
""")
        assert e.value.msg == 'Default value "shortest" is not a valid option'

    def test_command_can_not_be_an_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4, shortest]
option_command: [shortest]
""")
        assert e.value.msg == '"option_command" item "shortest" is in "option"'

    def test_command_can_not_be_a_group_name(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4]
option_command: [BookT4]
""")
        assert e.value.msg == '"option_command" item "BookT4" is in "option_group"'

    def test_duplicate_command(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: first > first
option_group:
  BookT4: [RedT4]
option_command: [first]
""")
        assert e.value.msg == 'Default value has duplicate value "first"'

    def test_option_command_shape(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4]
option_command: shortest
""")
        assert e.value.msg == '"option_command" must be a list'

    def test_empty_option_command_is_dropped(self):
        arg = parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4]
option_command: []
""")
        assert 'option_command' not in arg.to_dict()

    def test_option_group_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
""")
        assert e.value.msg == 'datatype "filter-order-group" must have "option_group" defined'

    def test_option_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option: [BookT4]
option_group:
  BookT4: [RedT4]
""")
        assert e.value.msg == (
            'datatype "filter-order-group" must not have "option" defined, '
            'declare the options in "option_group"')

    def test_option_dict_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [RedT4]
option_dict:
  BookT4: [RedT4]
""")
        assert e.value.msg == (
            'datatype "filter-order-group" must not have "option_dict" defined, '
            'use "option_group"')

    @pytest.mark.parametrize('option_group, message', [
        ('[BookT4]', '"option_group" must be a dict'),
        ('1: [RedT4]', '"option_group" key "1" is not a non-empty str'),
        ('"": [RedT4]', '"option_group" key "" is not a non-empty str'),
        ('BookT4: RedT4', '"option_group" value of "BookT4" must be a list'),
        ('BookT4: []', '"option_group" value of "BookT4" is empty'),
        ('BookT4: [1]', '"option_group" item "1" must be a str'),
    ], ids=['not-dict', 'key-int', 'key-empty', 'value-not-list', 'value-empty', 'item-not-str'])
    def test_option_group_shape(self, option_group, message):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: filter-order-group
value: []
option_group:
  {option_group}
""")
        assert e.value.msg == message

    def test_group_name_shadowing_an_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: []
option_group:
  BookT4: [BookT4, RedT4]
""")
        assert e.value.msg == '"option_group" group name "BookT4" is also an option'

    def test_value_must_be_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: 1
option_group:
  BookT4: [RedT4]
""")
        assert 'Value of "filter-order-group" datatype must be a list' in str(e.value)

    def test_value_item_must_be_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: [1]
option_group:
  BookT4: [RedT4]
""")
        assert 'Value of "filter-order-group" datatype must be a str, got "1"' in str(e.value)

    def test_invalid_item_with_leading_separator(self):
        """An option-like string with a separator is not parsed into parts, it
        is just not a legal option."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-group
value: BookT4-RedT4
option_group:
  BookT4: [RedT4]
""")
        assert e.value.msg == 'Default value "BookT4-RedT4" is not a valid option'


class TestFilterOrderSelectGroup:
    """
    dt="filter-order-select-group": a filter-order-select with display groups;
    "option_group" groups the primary items for the editor, the value still
    stores "item-option" and a primary item is used once.
    """

    def test_composite_items_and_display_groups(self):
        arg = parse_arg("""\
dt: filter-order-select-group
value: PlateT4-gun > BookT3-red > Chip
option_group:
  Equipment: [PlateT4, Chip]
  Books: [BookT3, PR]
option_dict:
  PlateT4: [gun, general]
  BookT3: [red, blue]
  PR: [neptune]
""")
        assert arg.value == ('PlateT4-gun', 'BookT3-red', 'Chip')
        assert arg.dt == 'filter-order-select-group'
        assert arg.option_group == {
            'Equipment': ['PlateT4', 'Chip'],
            'Books': ['BookT3', 'PR'],
        }
        # Derived option order: group order, then member order
        assert arg.option == ['PlateT4', 'Chip', 'BookT3', 'PR']
        assert arg.option_dict == {
            'PlateT4': ['gun', 'general'],
            'BookT3': ['red', 'blue'],
            'PR': ['neptune'],
        }
        assert arg.layout == 'vert'

    def test_literal_is_the_expanded_items(self):
        arg = parse_arg("""\
dt: filter-order-select-group
value: PlateT4-gun
option_group:
  Equipment: [PlateT4, Chip]
  Books: [BookT3]
option_dict:
  PlateT4: [gun, general]
  BookT3: [red]
""")
        assert arg.get_literal_groups() == {'': [
            'PlateT4-gun', 'PlateT4-general', 'Chip', 'BookT3-red',
        ]}
        assert arg.get_python_type() == (
            "t.Tuple[t.Literal['PlateT4-gun', 'PlateT4-general', 'Chip', 'BookT3-red'], ...]")

    def test_literal_ref(self):
        arg = parse_arg("""\
dt: filter-order-select-group
value: PlateT4-gun
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert arg.get_anno(literal_ref='LITERAL_G_A') == 't.Tuple[LITERAL_G_A, ...]'

    def test_list_value(self):
        arg = parse_arg("""\
dt: filter-order-select-group
value: [PlateT4-general, Chip]
option_group:
  Equipment: [PlateT4, Chip]
option_dict:
  PlateT4: [gun, general]
""")
        assert arg.value == ('PlateT4-general', 'Chip')

    def test_empty_value(self):
        arg = parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert arg.value == ()

    def test_primary_without_secondary(self):
        """An item without an entry in "option_dict" is stored as itself."""
        arg = parse_arg("""\
dt: filter-order-select-group
value: Chip
option_group:
  Equipment: [PlateT4, Chip]
option_dict:
  PlateT4: [gun]
""")
        assert arg.value == ('Chip',)

    def test_primary_must_specify_secondary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: PlateT4
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'Default value "PlateT4" must specify its secondary option'

    def test_secondary_must_belong_to_the_primary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: PlateT4-red
option_group:
  Equipment: [PlateT4]
  Books: [BookT3]
option_dict:
  PlateT4: [gun]
  BookT3: [red]
""")
        assert e.value.msg == 'Default value "PlateT4-red" is not a valid item of "PlateT4"'

    def test_primary_must_be_in_option_group(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: Ghost-gun
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'Default value "Ghost-gun" is not in "option"'

    def test_duplicate_primary(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: PlateT4-gun > PlateT4-general
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun, general]
""")
        assert e.value.msg == 'Default value has duplicate item "PlateT4"'

    def test_value_must_be_list(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: 1
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'Value of "filter-order-select-group" datatype must be a list' in str(e.value)

    def test_value_item_must_be_str(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: [1]
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert 'must be a str if "option_dict" is defined' in str(e.value)

    def test_option_dict_key_must_be_a_primary_item(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT5: [gun]
""")
        assert e.value.msg == '"option_dict" key "PlateT5" is not in "option"'

    def test_option_dict_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4]
""")
        assert e.value.msg == 'datatype "filter-order-select-group" must have "option_dict" defined'

    def test_option_group_required(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == 'datatype "filter-order-select-group" must have "option_group" defined'

    def test_option_group_must_be_a_dict(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == '"option_group" must be a dict'

    def test_option_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option: [PlateT4]
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == (
            'datatype "filter-order-select-group" must not have "option" defined, '
            'declare the items in "option_group"')

    def test_option_command_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4]
option_dict:
  PlateT4: [gun]
option_command: [shortest]
""")
        assert e.value.msg == (
            'datatype "filter-order-select-group" must not have "option_command" defined')

    def test_group_item_must_be_unique_across_groups(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4, Chip]
  Books: [Chip]
option_dict:
  PlateT4: [gun]
""")
        assert e.value.msg == '"option_group" has duplicate item "Chip"'

    def test_group_name_can_not_equal_a_primary_item(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  PlateT4: [Chip]
  Books: [PlateT4, BookT3]
option_dict:
  PlateT4: [gun]
  BookT3: [red]
""")
        assert e.value.msg == '"option_group" group name "PlateT4" is also an item in "option"'

    def test_group_name_can_not_equal_a_secondary_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  red: [PlateT4, Chip]
  Books: [BookT3]
option_dict:
  PlateT4: [red, gun]
  BookT3: [red]
""")
        assert e.value.msg == (
            '"option_group" group name "red" is also an option in "option_dict"')

    def test_primary_item_can_not_equal_a_secondary_option(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: filter-order-select-group
value: []
option_group:
  Equipment: [PlateT4, Chip]
  Books: [BookT3]
option_dict:
  PlateT4: [PlateT4, gun]
  BookT3: [red]
""")
        assert e.value.msg == '"option" item "PlateT4" is also an option in "option_dict"'

    @pytest.mark.parametrize('dt, body', [
        ('filter-order', "value: []\noption: [A]"),
        ('filter-order-select', "value: []\noption: [A]\noption_dict:\n  A: [x]"),
        ('filter-order-pair', "value: []\noption: [A]\noption_dict:\n  A: [x]"),
        ('select', "value: A\noption: [A]"),
    ], ids=['filter-order', 'filter-order-select', 'filter-order-pair', 'select'])
    def test_option_group_is_rejected_by_other_datatypes(self, dt, body):
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: {dt}
{body}
option_group:
  Group: [A]
""")
        assert e.value.msg == (
            f'datatype "{dt}" must not have "option_group" defined, '
            'use "secondary-select", "filter-order-select-group" or "filter-order-group"')
