"""
dashboard="AmountReserve": an amount with a reserve amount, e.g. 123 (2000).

The reserve is a virtual value computed from what the player owns, e.g. the
stamina granted by using every stamina item. It is a separate `Reserve` arg
instead of a `le` constraint of Value, and the two values are independent:
neither bounds nor follows the other.
"""

import pytest
from msgspec import UNSET

from alasio.config_dev.parse.base import DefinitionError
from tests.config_dev.parse.parse_groups.helpers import YAML_DASHBOARD_BASE, parse_dashboard_groups


class TestDashboardAmountReserve:
    def test_type_comes_from_parent(self):
        groups = parse_dashboard_groups(YAML_DASHBOARD_BASE + """\
Stamina:
  parent: DashboardAmountReserve
  dashboard_color: "#123456"
""")
        group = groups['Stamina']
        assert group.parent == ('DashboardAmountReserve',)
        assert group.mro == (
            'Stamina', 'DashboardAmountReserve', 'DashboardAmount', 'DashboardBase',
        )
        assert group.dashboard == 'AmountReserve'
        assert group.dashboard_color == '#123456'

    def test_inherits_value_and_reserve(self):
        groups = parse_dashboard_groups(YAML_DASHBOARD_BASE + """\
Stamina:
  parent: DashboardAmountReserve
""")
        group = groups['Stamina']
        assert list(group.args) == ['Time', 'Value', 'Reserve']
        assert group.args['Value'].dt == 'input-int'
        assert group.args['Value'].ge == 0
        assert group.args['Reserve'].dt == 'input-int'
        assert group.args['Reserve'].ge == 0

    def test_override_value_and_reserve(self):
        groups = parse_dashboard_groups(YAML_DASHBOARD_BASE + """\
Stamina:
  parent: DashboardAmountReserve
  args:
    Value:
      value: 100
      range: 0~2000
    Reserve:
      value: 50
      range: 0~100
""")
        args = groups['Stamina'].args
        assert args['Value'].value == 100
        assert args['Value'].le == 2000
        assert args['Reserve'].value == 50
        assert args['Reserve'].le == 100

    def test_value_and_reserve_have_no_relation(self):
        """The reserve gets no bound from Value, it may exceed the le of Value"""
        groups = parse_dashboard_groups(YAML_DASHBOARD_BASE + """\
Stamina:
  parent: DashboardAmountReserve
  args:
    Value:
      value: 5
      range: 0~10
    Reserve: 2000
""")
        args = groups['Stamina'].args
        assert args['Value'].le == 10
        assert args['Reserve'].value == 2000
        assert args['Reserve'].ge == 0
        assert args['Reserve'].le is UNSET

    def test_invalid_reserve_default_is_rejected(self):
        with pytest.raises(DefinitionError) as e:
            parse_dashboard_groups(YAML_DASHBOARD_BASE + """\
Stamina:
  parent: DashboardAmountReserve
  args:
    Reserve: -1
""")
        assert e.value.msg == 'Default value -1 violates ge=0'
        assert e.value.keys == ['Stamina', 'Reserve']
