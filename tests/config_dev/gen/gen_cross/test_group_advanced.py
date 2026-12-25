"""
Tests of the group level advanced settings.

`advanced:` in {nav}.args.yaml is a shorthand on a group: from_group_data()
assigns the level to every arg of the group that declares none of its own, an
arg level overrides it, so only the args carry a level in {nav}_config.json and
a group writes no meta row of its own. A dashboard group shows no arg row, its
summary row is the generated `_info` row and carries the level of the group.
A group of the Scheduler family may not declare a level, its rows render in the
card header, see doc/2026-12-25_group-advanced-settings.md.
"""

import pytest

from alasio.config.const import ADVANCED_MODIFIED, ADVANCED_NONE, ADVANCED_TOGGLE
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.file.jsonfile import json_dumps_custom_indent
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import make_cross


def nav_config_json(gen, nav):
    """
    Render one nav config to json text.

    Args:
        gen (CrossNavGenerator): Generator under test
        nav (str): Nav name

    Returns:
        str: Pretty printed json of {nav}_config.json
    """
    data = gen._generate_nav_config_json(gen.dict_nav_config[nav])
    return json_dumps_custom_indent(data).decode()


class TestBuildGroupMroAdvanced:
    """The level of a group is a shorthand of the level of its args."""

    def test_plain_group(self, fs):
        """A group without the key keeps its args plain."""
        gen = make_cross(fs, {'main': """\
Group:
  args:
    Count: 1
"""})
        assert gen.groups_data['Group'].advanced == ADVANCED_NONE
        assert gen.groups_data['Group'].args['Count'].advanced == ADVANCED_NONE

    @pytest.mark.parametrize('level', [ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_declared_level_reaches_every_arg(self, fs, level):
        gen = make_cross(fs, {'main': f"""\
Group:
  advanced: {level}
  args:
    Count: 1
    Flag: true
"""})
        group = gen.groups_data['Group']
        assert group.advanced == level
        assert group.args['Count'].advanced == level
        assert group.args['Flag'].advanced == level

    @pytest.mark.parametrize('arg_level', [ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_arg_level_overrides_the_group_level(self, fs, arg_level):
        """An arg that declares a level keeps it, a lower level included."""
        gen = make_cross(fs, {'main': f"""\
Group:
  advanced: 2
  args:
    Own:
      value: true
      advanced: {arg_level}
    Shorthand: true
"""})
        group = gen.groups_data['Group']
        assert group.args['Own'].advanced == arg_level
        assert group.args['Shorthand'].advanced == ADVANCED_TOGGLE

    def test_variant_does_not_inherit_the_level_of_its_parent(self, fs):
        """A variant is a plain group unless it declares a level itself."""
        gen = make_cross(fs, {'main': """\
Base:
  advanced: 2
  args:
    Count: 1
Variant:
  parent: Base
  args:
    Count: 2
"""})
        assert gen.groups_data['Base'].advanced == ADVANCED_TOGGLE
        assert gen.groups_data['Base'].args['Count'].advanced == ADVANCED_TOGGLE
        assert gen.groups_data['Variant'].advanced == ADVANCED_NONE
        assert gen.groups_data['Variant'].args['Count'].advanced == ADVANCED_NONE

    def test_variant_declares_its_own_level(self, fs):
        gen = make_cross(fs, {'main': """\
Base:
  advanced: 2
  args:
    Count: 1
Variant:
  parent: Base
  advanced: 1
  args:
    Count: 2
"""})
        assert gen.groups_data['Base'].args['Count'].advanced == ADVANCED_TOGGLE
        assert gen.groups_data['Variant'].args['Count'].advanced == ADVANCED_MODIFIED

    def test_a_variant_keeps_the_args_it_does_not_override(self, fs):
        """The level is expanded per group yaml: inherited args keep their own."""
        gen = make_cross(fs, {'main': """\
Base:
  advanced: 2
  args:
    Count: 1
    Extra: true
Variant:
  parent: Base
  advanced: 1
  args:
    Count: 2
"""})
        variant = gen.groups_data['Variant']
        assert variant.args['Count'].advanced == ADVANCED_MODIFIED
        assert variant.args['Extra'].advanced == ADVANCED_TOGGLE

    def test_cross_nav_variant_does_not_inherit_either(self, fs):
        gen = make_cross(fs, {
            'main': """\
Base:
  advanced: 1
  args:
    Count: 1
""",
            'other': """\
Variant:
  parent: Base
  args:
    Count: 2
Own:
  parent: Base
  advanced: 2
  args:
    Count: 3
""",
        })
        assert gen.groups_data['Variant'].advanced == ADVANCED_NONE
        assert gen.groups_data['Variant'].args['Count'].advanced == ADVANCED_NONE
        assert gen.groups_data['Own'].advanced == ADVANCED_TOGGLE
        assert gen.groups_data['Own'].args['Count'].advanced == ADVANCED_TOGGLE

    def test_scheduler_group_cannot_be_advanced(self, fs):
        """Its rows render in the card header, which is not behind the toggle."""
        with pytest.raises(DefinitionError) as e:
            make_cross(fs, {'main': """\
Scheduler:
  advanced: 2
  args:
    Enable: true
"""})
        assert e.value.msg == (
            'Group "Scheduler" must not be advanced, the Scheduler rows render in the card header'
        )
        assert e.value.keys == ['Scheduler', 'advanced']
        assert e.value.value == ADVANCED_TOGGLE
        assert e.value.file.endswith('main/main.args.yaml')

    def test_scheduler_variant_cannot_be_advanced(self, fs):
        """A Scheduler variant is displayed in the card header as the Scheduler."""
        with pytest.raises(DefinitionError) as e:
            make_cross(fs, {'main': """\
Scheduler:
  args:
    Enable: true
SchedulerU00:
  parent: Scheduler
  advanced: 1
"""})
        assert e.value.msg == (
            'Group "SchedulerU00" must not be advanced, the Scheduler rows render in the card header'
        )
        assert e.value.keys == ['SchedulerU00', 'advanced']
        assert e.value.value == ADVANCED_MODIFIED

    def test_scheduler_variant_of_an_advanced_scheduler_is_allowed(self, fs):
        """The level is not inherited, the variant itself declares none."""
        gen = make_cross(fs, {'main': """\
Scheduler:
  advanced: 0
  args:
    Enable: true
SchedulerU00:
  parent: Scheduler
"""})
        assert gen.groups_data['Scheduler'].advanced == ADVANCED_NONE
        assert gen.groups_data['SchedulerU00'].advanced == ADVANCED_NONE
        assert gen.groups_data['SchedulerU00'].args['Enable'].advanced == ADVANCED_NONE

    def test_scheduler_group_declaring_zero_is_allowed(self, fs):
        gen = make_cross(fs, {'main': """\
Scheduler:
  advanced: 0
  args:
    Enable: true
"""})
        assert gen.groups_data['Scheduler'].advanced == ADVANCED_NONE


class TestNavConfigJsonGroupAdvanced:
    """The generated rows carry the level of the group, the group has no row."""

    def test_plain_group_writes_no_advanced(self, fs):
        """The generated json of a nav that uses no advanced stays unchanged."""
        gen = make_cross(fs, {'main': """\
Group:
  args:
    Count: 1
"""}, {'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
"""})
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Count": {
        "task": "Task",
        "group": "Group",
        "arg": "Count",
        "dt": "input-int",
        "value": 1
      }
    }
  }
}"""

    def test_group_level_is_written_on_every_row(self, fs):
        """The group writes no meta row, its level is the level of its rows."""
        gen = make_cross(fs, {'main': """\
Group:
  advanced: 2
  args:
    Count: 1
    Extra:
      advanced: 1
      value: true
"""}, {'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
"""})
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Count": {
        "task": "Task",
        "group": "Group",
        "arg": "Count",
        "dt": "input-int",
        "value": 1,
        "advanced": 2
      },
      "Extra": {
        "task": "Task",
        "group": "Group",
        "arg": "Extra",
        "dt": "checkbox",
        "value": true,
        "advanced": 1
      }
    }
  }
}"""

    def test_an_arg_set_back_to_plain_keeps_no_advanced(self, fs):
        """An arg that declares level 0 overrides the level of the group."""
        gen = make_cross(fs, {'main': """\
Group:
  advanced: 2
  args:
    Plain:
      value: true
      advanced: 0
    Shorthand: true
"""}, {'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
"""})
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Plain": {
        "task": "Task",
        "group": "Group",
        "arg": "Plain",
        "dt": "checkbox",
        "value": true
      },
      "Shorthand": {
        "task": "Task",
        "group": "Group",
        "arg": "Shorthand",
        "dt": "checkbox",
        "value": true,
        "advanced": 2
      }
    }
  }
}"""

    def test_group_level_of_a_variant_is_written_on_its_own_args(self, fs):
        """The model group owns the i18n, the level follows the args of the variant."""
        gen = make_cross(fs, {
            'main': """\
Base:
  args:
    Count: 1
""",
            'other': """\
Variant:
  parent: Base
  advanced: 1
  args:
    Count: 2
""",
        }, {
            'main': """\
Task:
  groups:
    Base:
""",
            'other': """\
Task2:
  groups:
    Base: Variant
  displays:
    - [Base]
""",
        })
        assert nav_config_json(gen, 'other') == """\
{
  "card-Task2-Base": {
    "_info": {"group": "Base", "arg": "_info", "card": "card-Task2-Base"},
    "Base": {
      "Count": {
        "task": "Task2",
        "group": "Base",
        "arg": "Count",
        "cls": "Variant",
        "i18ngroup": "Variant",
        "dt": "input-int",
        "value": 2,
        "advanced": 1
      }
    }
  }
}"""

    def test_dashboard_group_level_reaches_the_summary_row(self, fs):
        """A dashboard group shows no arg row: its summary row carries the level."""
        gen = make_cross(fs, {'dash': """\
DashboardBase:
  args:
    Time: 2020-01-01 00:00:00
DashboardTotal:
  parent: DashboardBase
Oil:
  parent: DashboardTotal
  advanced: 2
  args:
    Value:
      value: 0
      range: 0~100
"""}, {'dash': """\
OilTask:
  groups:
    Oil:
  displays:
    - [Oil]
"""})
        assert nav_config_json(gen, 'dash') == """\
{
  "card-OilTask-Oil": {
    "_info": {"group": "Oil", "arg": "_info", "card": "card-OilTask-Oil"},
    "Oil": {
      "_info": {"group": "Oil", "arg": "_info", "dashboard": "Total", "advanced": 2},
      "Time": {
        "task": "OilTask",
        "group": "Oil",
        "arg": "Time",
        "i18ngroup": "DashboardBase",
        "dt": "datetime",
        "value": "2020-01-01T00:00:00Z"
      },
      "Value": {
        "task": "OilTask",
        "group": "Oil",
        "arg": "Value",
        "dt": "input-int",
        "value": 0,
        "advanced": 2,
        "ge": 0,
        "le": 100
      }
    }
  }
}"""

    def test_dashboard_group_without_a_level_keeps_its_summary_plain(self, fs):
        gen = make_cross(fs, {'dash': """\
DashboardBase:
  args:
    Time: 2020-01-01 00:00:00
DashboardTotal:
  parent: DashboardBase
Oil:
  parent: DashboardTotal
  args:
    Value:
      value: 0
      range: 0~100
"""}, {'dash': """\
OilTask:
  groups:
    Oil:
  displays:
    - [Oil]
"""})
        assert nav_config_json(gen, 'dash') == """\
{
  "card-OilTask-Oil": {
    "_info": {"group": "Oil", "arg": "_info", "card": "card-OilTask-Oil"},
    "Oil": {
      "_info": {"group": "Oil", "arg": "_info", "dashboard": "Total"},
      "Time": {
        "task": "OilTask",
        "group": "Oil",
        "arg": "Time",
        "i18ngroup": "DashboardBase",
        "dt": "datetime",
        "value": "2020-01-01T00:00:00Z"
      },
      "Value": {
        "task": "OilTask",
        "group": "Oil",
        "arg": "Value",
        "dt": "input-int",
        "value": 0,
        "ge": 0,
        "le": 100
      }
    }
  }
}"""

    def test_a_group_of_hidden_args_writes_no_row(self, fs):
        """The json stays empty, a group has no meta row of its own to write."""
        gen = make_cross(fs, {'main': """\
Group:
  advanced: 2
  args:
    Secret:
      dt: static-hide
      value: x
"""}, {'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
"""})
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"}
  }
}"""
