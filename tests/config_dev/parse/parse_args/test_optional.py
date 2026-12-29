"""
dt="input-*-optional": a base input gated by an enable flag.

The value is always the {"enable": bool, "value": inner} pair, both keys are
required and a bare inner value is rejected. The inner value keeps the
semantics of the base datatype: its normalization, its constraints and the
validation of its default value, even while the arg is disabled. The runtime
type is a.OptionalValue[inner] and the constraints go inside the generic
parameter of the generated annotation.
"""

import pytest

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_args.helpers import parse_arg


class TestOptionalInput:
    def test_int(self):
        arg = parse_arg("""\
dt: input-int-optional
value:
  enable: false
  value: 10000
""")
        assert arg.dt == 'input-int-optional'
        assert arg.value == {'enable': False, 'value': 10000}
        assert arg.get_anno() == 'a.OptionalValue[int]'
        assert repr(arg.get_value()) == 'a.OptionalValue(enable=False, value=10000)'
        assert arg.to_dict() == {
            'dt': 'input-int-optional', 'value': {'enable': False, 'value': 10000}}

    def test_str(self):
        arg = parse_arg("""\
dt: input-optional
value:
  enable: true
  value: abc
""")
        assert arg.dt == 'input-optional'
        assert arg.value == {'enable': True, 'value': 'abc'}
        assert arg.get_anno() == 'a.OptionalValue[str]'
        assert repr(arg.get_value()) == "a.OptionalValue(enable=True, value='abc')"

    def test_float(self):
        arg = parse_arg("""\
dt: input-float-optional
value:
  enable: true
  value: 1.5
""")
        assert arg.value == {'enable': True, 'value': 1.5}
        assert arg.get_anno() == 'a.OptionalValue[float]'
        assert repr(arg.get_value()) == 'a.OptionalValue(enable=True, value=1.5)'

    def test_line_optional(self):
        arg = parse_arg("""\
dt: input-line-optional
value:
  enable: false
  value: S9-E-315
""")
        assert arg.dt == 'input-line-optional'
        assert arg.get_anno() == 'a.OptionalValue[str]'

    def test_line_optional_is_vert_by_default(self):
        arg = parse_arg("""\
dt: input-line-optional
value:
  enable: false
  value: S9-E-315
""")
        assert arg.layout == 'vert'

    def test_explicit_layout_is_kept(self):
        arg = parse_arg("""\
dt: input-line-optional
value:
  enable: false
  value: S9-E-315
layout: hori
""")
        assert arg.layout == 'hori'

    def test_int_inner_is_normalized(self):
        """The inner value is parsed like the base datatype parses its value."""
        arg = parse_arg("""\
dt: input-int-optional
value:
  enable: true
  value: '128'
""")
        assert arg.value == {'enable': True, 'value': 128}

    def test_float_inner_is_normalized(self):
        arg = parse_arg("""\
dt: input-float-optional
value:
  enable: true
  value: 5
""")
        assert arg.value == {'enable': True, 'value': 5.0}

    def test_input_with_int_inner_is_input_int_optional(self):
        """A number default follows the base datatype rule, dt="input" -> input-int."""
        arg = parse_arg("""\
dt: input-optional
value:
  enable: true
  value: 10000
""")
        assert arg.dt == 'input-int-optional'
        assert arg.get_anno() == 'a.OptionalValue[int]'

    def test_input_with_float_inner_is_input_float_optional(self):
        arg = parse_arg("""\
dt: input-optional
value:
  enable: true
  value: 1.5
""")
        assert arg.dt == 'input-float-optional'
        assert arg.get_anno() == 'a.OptionalValue[float]'

    def test_range_constraints_the_inner_value(self):
        arg = parse_arg("""\
dt: input-int-optional
value:
  enable: false
  value: 10000
range: 0~100000
""")
        assert arg.get_anno() == 'a.OptionalValue[e.Annotated[int, m.Meta(ge=0, le=100000)]]'
        assert repr(arg.get_value()) == 'a.OptionalValue(enable=False, value=10000)'

    def test_text_constraints_the_inner_value(self):
        arg = parse_arg("""\
dt: input-optional
value:
  enable: true
  value: abc
pattern: '^[a-z]+$'
max_length: 10
""")
        assert arg.get_anno() == (
            "a.OptionalValue[e.Annotated[str, m.Meta(pattern='^[a-z]+$', max_length=10)]]")

    def test_the_disabled_value_is_validated_too(self):
        """The inner value is stored while disabled, it must satisfy the constraints."""
        with pytest.raises(DefinitionError) as e:
            parse_arg("""\
dt: input-int-optional
value:
  enable: false
  value: 100001
range: 0~100000
""")
        assert 'Default value 100001 violates le=100000' in str(e.value)


class TestOptionalRejected:
    @pytest.mark.parametrize('text, message', [
        (
            'dt: input-int-optional\nvalue:\n  value: 1\n',
            'Value of "input-int-optional" datatype is missing "enable"',
        ),
        (
            'dt: input-int-optional\nvalue:\n  enable: true\n',
            'Value of "input-int-optional" datatype is missing "value"',
        ),
        (
            'dt: input-int-optional\nvalue:\n  enable: true\n  value: 1\n  x: 2\n',
            'Value of "input-int-optional" datatype has unknown key "x"',
        ),
        (
            'dt: input-int-optional\nvalue:\n  enable: 1\n  value: 1\n',
            '"enable" of "input-int-optional" datatype must be a bool, got 1',
        ),
        (
            'dt: input-int-optional\nvalue: 5\n',
            'Value of "input-int-optional" datatype must be a dict of "enable" and "value"',
        ),
        (
            'dt: input-int-optional\nvalue: [1, 2]\n',
            'Value of "input-int-optional" datatype must be a dict of "enable" and "value"',
        ),
        (
            'dt: input-int-optional\nvalue:\n  enable: true\n  value: some text\n',
            'Value of "input-int" datatype must be int',
        ),
        (
            'dt: input-float-optional\nvalue:\n  enable: true\n  value: some text\n',
            'Value of "input-float" datatype must be float',
        ),
        (
            'dt: input-optional\nvalue:\n  enable: true\n  value: true\n',
            'Value of "input-*" datatype must be str/int/float',
        ),
        (
            'dt: input-optional\nvalue: abc\n',
            'Value of "input-optional" datatype must be a dict of "enable" and "value"',
        ),
        (
            'dt: input-optional\nvalue:\n  enable: true\n  value: abc\nrange: 0~10\n',
            'Range constraint "ge" requires a numeric default value, got \'abc\'',
        ),
        (
            'dt: input-line-optional\nvalue:\n  enable: true\n  value: abc\nrange: 0~10\n',
            'Range constraint "ge" requires a numeric default value, got \'abc\'',
        ),
    ], ids=[
        'missing-enable', 'missing-value', 'unknown-key', 'enable-int', 'bare-int', 'list',
        'int-inner-type', 'float-inner-type', 'bool-inner', 'bare-str', 'text-range', 'line-range',
    ])
    def test_invalid_value(self, text, message):
        with pytest.raises(DefinitionError) as e:
            parse_arg(text)
        assert message in e.value.msg

    @pytest.mark.parametrize('key, yaml_value', [
        ('option', '[a, b]'),
        ('option_dict', '{g: [a]}'),
        ('option_group', '{g: [a]}'),
        ('option_command', '[a]'),
        ('levels', '[]'),
    ], ids=['option', 'option_dict', 'option_group', 'option_command', 'levels'])
    def test_option_keys_are_rejected(self, key, yaml_value):
        """An optional input has no options, the inner value is the only content."""
        with pytest.raises(DefinitionError) as e:
            parse_arg(f"""\
dt: input-int-optional
value:
  enable: true
  value: 1
{key}: {yaml_value}
""")
        assert f'datatype "input-int-optional" must not have "{key}" defined' in str(e.value)
