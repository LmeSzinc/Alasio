"""
dt-independent behavior of parse_args.

Covers the shorthand inference (populate_arg), the generic errors, the range
expansion and the ArgData fields used by the code generator and the GUI
payload. The dt-specific behavior has one test file per dt in this package.
"""

import pytest
from msgspec import UNSET

from alasio.config.const import ADVANCED_MODIFIED, ADVANCED_NONE, ADVANCED_TOGGLE
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_args import ArgData, preprocess_arg
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestPopulateArgInference:
    """Shorthand args of {nav}.args.yaml predict their own "dt"."""

    def test_bool_is_checkbox(self):
        arg = parse_arg("true")
        assert arg.dt == 'checkbox'
        assert arg.value is True

    def test_int_is_input_int(self):
        arg = parse_arg("128")
        assert arg.dt == 'input-int'
        assert arg.value == 128

    def test_float_is_input_float(self):
        arg = parse_arg("0.85")
        assert arg.dt == 'input-float'
        assert arg.value == 0.85

    def test_str_is_input(self):
        arg = parse_arg("some text")
        assert arg.dt == 'input'
        assert arg.value == 'some text'

    def test_value_with_option_is_select(self):
        arg = parse_arg("""\
value: option-A
option: [option-A, option-B]
""")
        assert arg.dt == 'select'
        assert arg.option == ['option-A', 'option-B']

    def test_value_with_range_predicts_dt(self):
        arg = parse_arg("""\
value: 1
range: 1~15
""")
        assert arg.dt == 'input-int'
        assert arg.ge == 1
        assert arg.le == 15

    def test_cannot_predict_dt(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("value: [1, 2]")
        assert 'Cannot predict "dt"' in str(e.value)


class TestPreprocessArgErrors:
    """Errors raised by preprocess_arg itself, before the ArgData validation."""

    def test_missing_dt(self):
        # populate_arg predicts or rejects the "dt" first, so preprocess_arg is
        # called directly to reach its own check
        with pytest.raises(DefinitionError) as e:
            preprocess_arg({'value': 1})
        assert 'Missing "dt" attribute' in str(e.value)

    def test_missing_value(self):
        with pytest.raises(DefinitionError) as e:
            preprocess_arg({'dt': 'input'})
        assert 'Missing "value" attribute' in str(e.value)

    def test_missing_value_in_yaml(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("dt: input")
        assert 'Missing "value" attribute' in str(e.value)

    def test_invalid_dt(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: unknown-dt
value: 1
""")
        assert 'Invalid datatype "unknown-dt"' in str(e.value)


class TestRange:
    """`range` is expanded into msgspec constraints."""

    def test_int_range(self):
        arg = parse_arg("""\
dt: input-int
value: 10
range: 1~15
""")
        assert arg.ge == 1
        assert arg.le == 15
        assert arg.get_anno() == 'e.Annotated[int, m.Meta(ge=1, le=15)]'

    def test_float_range(self):
        arg = parse_arg("""\
dt: input-float
value: 0.4
range: 0.0~1.0
""")
        assert arg.ge == 0.0
        assert arg.le == 1.0

    def test_default_value_must_be_in_range(self):
        """A default value outside of the range would fail when a config loads."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input-int
value: 1000
range: 1~15
""")
        assert e.value.msg == 'Default value 1000 violates le=15'

    def test_range_on_literal_is_rejected(self):
        """A literal datatype has no range, its value is an item of "option"."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
value: option-a
option: [option-a, option-b]
range: 0~1
""")
        assert e.value.msg == 'datatype "select" is a literal, it must not have range constraint "ge"'

    def test_range_needs_a_numeric_value(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input
value: text
range: 0~1
""")
        assert e.value.msg == 'Range constraint "ge" requires a numeric default value, got \'text\''

    def test_invalid_range(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input-int
value: 5
range: a~b
""")
        assert 'Cannot parse range "a~b"' in str(e.value)

    def test_range_is_removed_after_expansion(self):
        """`range` is a yaml-only shorthand, it must not reach ArgData."""
        arg = parse_arg("""\
dt: input-int
value: 5
range: 1~15
""")
        assert arg.to_dict() == {
            'dt': 'input-int', 'value': 5, 'ge': 1, 'le': 15,
        }

    def test_input_data_is_not_mutated(self):
        data = {'dt': 'input-int', 'value': 5, 'range': '1~15'}
        arg = ArgData.from_arg_data(data)
        assert data == {'dt': 'input-int', 'value': 5, 'range': '1~15'}
        assert arg.ge == 1
        assert arg.le == 15


class TestUnknownFields:
    """ArgData forbids unknown fields, a typo must not be dropped silently."""

    def test_unknown_field_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input
value: text
modo: typo
""")
        assert e.value.msg == 'ValidationError(Object contains unknown field `modo`)'

    def test_unknown_field_in_shorthand_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
value: 1
range: 1~15
modo: typo
""")
        assert e.value.msg == 'ValidationError(Object contains unknown field `modo`)'


class TestLayout:
    """The "layout" field: unset by default, explicit values are kept."""

    def test_layout_is_unset_by_default(self):
        arg = parse_arg("""\
dt: checkbox
value: true
""")
        assert arg.layout is UNSET

    def test_explicit_layout_is_kept(self):
        arg = parse_arg("""\
dt: input
value: some text
layout: vert-rev
""")
        assert arg.layout == 'vert-rev'

    def test_invalid_layout(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input
value: some text
layout: diagonal
""")
        assert 'Invalid enum value' in str(e.value)


class TestAdvanced:
    """The "advanced" field: the visibility level of a row, 0 by default."""

    def test_a_plain_row_by_default(self):
        arg = parse_arg("""\
dt: checkbox
value: true
""")
        assert arg.advanced == ADVANCED_NONE
        assert 'advanced' not in arg.to_dict()

    @pytest.mark.parametrize('level', [ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_an_explicit_level_is_kept(self, level):
        arg = parse_arg(f"""\
dt: checkbox
value: true
advanced: {level}
""")
        assert arg.advanced == level
        assert arg.to_dict()['advanced'] == level

    def test_the_legacy_bool_true_is_the_modified_level(self):
        """`advanced: true` put the row behind the advanced settings, which is level 1."""
        arg = parse_arg("""\
dt: checkbox
value: true
advanced: true
""")
        assert arg.advanced == ADVANCED_MODIFIED

    def test_the_legacy_bool_false_is_a_plain_row(self):
        arg = parse_arg("""\
dt: checkbox
value: true
advanced: false
""")
        assert arg.advanced == ADVANCED_NONE
        assert 'advanced' not in arg.to_dict()

    def test_a_level_out_of_range_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: checkbox
value: true
advanced: 3
""")
        assert 'Invalid enum value' in str(e.value)


class TestWidth:
    """Only dt="secondary-select" validates width, others pass it through."""

    def test_width_is_unset_by_default(self):
        arg = parse_arg("""\
dt: input
value: some text
""")
        assert arg.width is UNSET
        assert 'width' not in arg.to_dict()

    @pytest.mark.parametrize('width_yaml, expected', [
        ('2', 2),
        ('1.5', 1.5),
        ('wide', 'wide'),
        ('{foo: 1}', {'foo': 1}),
        ('[1, 2]', [1, 2]),
        ('null', None),
    ], ids=['int', 'float', 'str', 'dict', 'list', 'null'])
    def test_width_is_passed_through_for_other_datatypes(self, width_yaml, expected):
        arg = parse_arg(f"""\
dt: input
value: some text
width: {width_yaml}
""")
        assert arg.width == expected
        assert arg.to_dict()['width'] == expected


class TestArgDataHelpers:
    """The ArgData fields used by the code generator and the GUI payload."""

    def test_get_meta_is_empty_without_constraints(self):
        arg = parse_arg("""\
dt: input
value: some text
""")
        assert arg.get_meta() == ''

    def test_get_meta(self):
        arg = parse_arg("""\
dt: input-int
value: 5
range: 1~15
""")
        assert arg.get_meta() == 'm.Meta(ge=1, le=15)'

    def test_get_value(self):
        arg = parse_arg("""\
dt: input
value: some text
""")
        assert arg.get_value() == 'some text'

    def test_get_value_of_datetime_is_the_shared_default(self):
        arg = parse_arg("""\
dt: datetime
value: 2026-01-02T03:04:05Z
""")
        assert repr(arg.get_value()) == 'a.DEFAULT_TIME'

    def test_to_dict_omits_defaults(self):
        arg = parse_arg("""\
dt: checkbox
value: true
""")
        assert arg.to_dict() == {'dt': 'checkbox', 'value': True}
