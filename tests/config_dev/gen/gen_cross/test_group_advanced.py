"""
Tests of the group level advanced settings.

The level of a group is declared with `advanced:` in {nav}.args.yaml, checked by
CrossNavGenerator.build_group_mro() and written into the `_group` meta row of
{nav}_config.json, see doc/2026-12-25_group-advanced-settings.md. Like
dashboard_color, the level is not inherited: a variant is a plain group unless
it declares a level of its own.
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
    """The level of a group is its own declaration, it is not inherited."""

    def test_plain_group(self, fs):
        """A group without the key stays a plain group."""
        gen = make_cross(fs, {'main': """\
Group:
  args:
    Count: 1
"""})
        assert gen.groups_data['Group'].advanced == ADVANCED_NONE

    @pytest.mark.parametrize('level', [ADVANCED_NONE, ADVANCED_MODIFIED, ADVANCED_TOGGLE])
    def test_declared_level(self, fs, level):
        gen = make_cross(fs, {'main': f"""\
Group:
  advanced: {level}
  args:
    Count: 1
"""})
        assert gen.groups_data['Group'].advanced == level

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
        assert gen.groups_data['Variant'].advanced == ADVANCED_NONE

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
        assert gen.groups_data['Base'].advanced == ADVANCED_TOGGLE
        assert gen.groups_data['Variant'].advanced == ADVANCED_MODIFIED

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
        assert gen.groups_data['Own'].advanced == ADVANCED_TOGGLE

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

    def test_scheduler_group_declaring_zero_is_allowed(self, fs):
        gen = make_cross(fs, {'main': """\
Scheduler:
  advanced: 0
  args:
    Enable: true
"""})
        assert gen.groups_data['Scheduler'].advanced == ADVANCED_NONE


class TestNavConfigJsonGroupMeta:
    """The level of a group is sent to the frontend as the `_group` row of the group."""

    def test_plain_group_writes_no_group_row(self, fs):
        """The generated json of a nav that uses no group level stays unchanged."""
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

    def test_group_row_carries_the_level(self, fs):
        """The row level written by the author is kept as is."""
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
      "_group": {"group": "Group", "advanced": 2},
      "Count": {
        "task": "Task",
        "group": "Group",
        "arg": "Count",
        "dt": "input-int",
        "value": 1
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

    def test_group_row_of_a_variant_uses_the_model_group(self, fs):
        """A group has no i18n of its own, the caption of a variant is its model name."""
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
      "_group": {"group": "Variant", "advanced": 1},
      "Count": {
        "task": "Task2",
        "group": "Base",
        "arg": "Count",
        "cls": "Variant",
        "i18ngroup": "Variant",
        "dt": "input-int",
        "value": 2
      }
    }
  }
}"""

    def test_group_row_of_an_alias_group_uses_the_model_group(self, fs):
        gen = make_cross(fs, {'main': """\
Base:
  args:
    Count: 1
Own:
  parent: Base
  advanced: 2
  override_i18n: true
  args:
    Count: 2
"""}, {'main': """\
Task:
  groups:
    Base: Own
  displays:
    - [Base]
"""})
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Base": {
    "_info": {"group": "Own", "arg": "_info", "card": "card-Task-Base"},
    "Base": {
      "_group": {"group": "Own", "advanced": 2},
      "Count": {
        "task": "Task",
        "group": "Base",
        "arg": "Count",
        "cls": "Own",
        "i18ngroup": "Own",
        "dt": "input-int",
        "value": 2
      }
    }
  }
}"""

    def test_dashboard_group_carries_both_rows(self, fs):
        """The level of a dashboard group hides its summary row, not its editor."""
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
      "_group": {"group": "Oil", "advanced": 2},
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

    def test_group_row_written_when_every_arg_is_hidden(self, fs):
        """The frontend ignores the group of an empty block, the row is still written."""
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
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "_group": {"group": "Group", "advanced": 2}
    }
  }
}"""
