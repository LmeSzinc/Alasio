"""
Tests of {nav}_config.json (CrossNavGenerator._generate_nav_config_json and
generate_config_json).

The file is the flattened view of the cards of a nav: one entry per card, one
entry per displayed group, and one entry per arg of that group. A card gets an
`_info` row pointing at the group whose translation is shown as the card title,
and a variant group can point at its ancestor's i18n instead of its own.
"""
import pytest

from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.file.jsonfile import json_dumps_custom_indent
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import GitAddSpy, make_cross

MAIN_ARGS = """\
Campaign:
  args:
    Name:
      value: main
      option: [main, event]
StopCondition:
  args:
    Count: 1
"""

MAIN_TASKS = """\
Farming:
  groups:
    Campaign:
    StopCondition:
"""

GEMS_ARGS = """\
GemsCampaign:
  parent: Campaign
  args:
    Name:
      value: gems
      option: [gems, event]
"""

GEMS_TASKS = """\
GemsFarming:
  groups:
    GemsCampaign:
"""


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


class TestNavConfigJson:
    def test_single_group_card(self, fs):
        """A card of one group lists its args, a hidden arg is not listed."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Shown: 1
    Hidden:
      dt: static-hide
      value: x
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Shown": {
        "task": "Task",
        "group": "Group",
        "arg": "Shown",
        "dt": "input-int",
        "value": 1
      }
    }
  }
}"""

    def test_secondary_select_width_payload(self, fs):
        """A secondary-select carries its column widths to the frontend."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Server:
      dt: secondary-select
      value: cn-1
      option_group:
        cn: [cn-0, cn-1]
      width:
        group: 1
        option: 2
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Server": {
        "task": "Task",
        "group": "Group",
        "arg": "Server",
        "dt": "secondary-select",
        "value": "cn-1",
        "option": ["cn-0", "cn-1"],
        "option_group": {
          "cn": ["cn-0", "cn-1"]
        },
        "width": {
          "group": 1,
          "option": 2
        }
      }
    }
  }
}"""

    def test_secondary_select_width_partial_payload(self, fs):
        """Only the configured column is written, the default one is omitted."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Server:
      dt: secondary-select
      value: cn-1
      option_group:
        cn: [cn-0, cn-1]
      width:
        group: 1
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Server": {
        "task": "Task",
        "group": "Group",
        "arg": "Server",
        "dt": "secondary-select",
        "value": "cn-1",
        "option": ["cn-0", "cn-1"],
        "option_group": {
          "cn": ["cn-0", "cn-1"]
        },
        "width": {
          "group": 1
        }
      }
    }
  }
}"""

    def test_input_line_gets_the_vert_layout(self, fs):
        """dt=input-line takes the whole width, the payload carries its vert layout."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Name:
      dt: input-line
      value: some text
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Name": {
        "task": "Task",
        "group": "Group",
        "arg": "Name",
        "dt": "input-line",
        "value": "some text",
        "layout": "vert"
      }
    }
  }
}"""

    def test_optional_payload(self, fs):
        """An optional input carries the whole {"enable", "value"} pair and the range of its inner value."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Limit:
      dt: input-int-optional
      value:
        enable: false
        value: 10000
      range: 0~100000
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Limit": {
        "task": "Task",
        "group": "Group",
        "arg": "Limit",
        "dt": "input-int-optional",
        "value": {"enable": false, "value": 10000},
        "ge": 0,
        "le": 100000
      }
    }
  }
}"""

    def test_secondary_select_default_width_is_not_in_payload(self, fs):
        """An unset width is not written, the frontend applies the default columns."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Server:
      dt: secondary-select
      value: cn-1
      option_group:
        cn: [cn-0, cn-1]
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Server": {
        "task": "Task",
        "group": "Group",
        "arg": "Server",
        "dt": "secondary-select",
        "value": "cn-1",
        "option": ["cn-0", "cn-1"],
        "option_group": {
          "cn": ["cn-0", "cn-1"]
        }
      }
    }
  }
}"""

    def test_select_compact_payload(self, fs):
        """A select-compact keeps its dt and its options in the payload."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Stage:
      dt: select-compact
      value: 20261221_d3
      option: [20261221_d1, 20261221_d3]
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Stage": {
        "task": "Task",
        "group": "Group",
        "arg": "Stage",
        "dt": "select-compact",
        "value": "20261221_d3",
        "option": ["20261221_d1", "20261221_d3"]
      }
    }
  }
}"""

    def test_secondary_select_compact_payload(self, fs):
        """A secondary-select-compact keeps its dt, option_group and width."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Name:
      dt: secondary-select-compact
      value: 20261221_d3
      option_group:
        '20261221': [20261221_d1, 20261221_d3]
        '20250520': [20250520_d3]
      width:
        group: 1
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Name": {
        "task": "Task",
        "group": "Group",
        "arg": "Name",
        "dt": "secondary-select-compact",
        "value": "20261221_d3",
        "option": ["20261221_d1", "20261221_d3", "20250520_d3"],
        "option_group": {
          "20261221": ["20261221_d1", "20261221_d3"],
          "20250520": ["20250520_d3"]
        },
        "width": {
          "group": 1
        }
      }
    }
  }
}"""

    def test_width_of_other_datatypes_is_passed_through(self, fs):
        """An unvalidated width of another datatype reaches the frontend as is."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Text:
      dt: input
      value: some text
      width: wide
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Text": {
        "task": "Task",
        "group": "Group",
        "arg": "Text",
        "dt": "input",
        "value": "some text",
        "width": "wide"
      }
    }
  }
}"""

    def test_filter_order_secondary_payload(self, fs):
        """A two level filter-order keeps its secondary options in the payload."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Order:
      dt: filter-order-select
      value: PlateT4-gun > Chip
      option: [PlateT4, BookT3, Chip]
      option_dict:
        PlateT4: [gun, general]
        BookT3: [red]
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Order": {
        "task": "Task",
        "group": "Group",
        "arg": "Order",
        "dt": "filter-order-select",
        "value": ["PlateT4-gun", "Chip"],
        "option": ["PlateT4", "BookT3", "Chip"],
        "option_dict": {
          "PlateT4": ["gun", "general"],
          "BookT3": ["red"]
        },
        "layout": "vert"
      }
    }
  }
}"""

    def test_filter_order_select_group_payload(self, fs):
        """The display groups are part of the payload, the option list stays flat."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Order:
      dt: filter-order-select-group
      value: PlateT4-gun > Chip
      option_group:
        Equipment: [PlateT4, Chip]
        Books: [BookT3]
      option_dict:
        PlateT4: [gun, general]
        BookT3: [red]
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Order": {
        "task": "Task",
        "group": "Group",
        "arg": "Order",
        "dt": "filter-order-select-group",
        "value": ["PlateT4-gun", "Chip"],
        "option": ["PlateT4", "Chip", "BookT3"],
        "option_dict": {
          "PlateT4": ["gun", "general"],
          "BookT3": ["red"]
        },
        "option_group": {
          "Equipment": ["PlateT4", "Chip"],
          "Books": ["BookT3"]
        },
        "layout": "vert"
      }
    }
  }
}"""

    def test_filter_order_group_payload(self, fs):
        """A filter-order-group sends its display groups and the derived options."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Order:
      dt: filter-order-group
      value: RedT4 > first
      option_group:
        BookT4: [SameT4, RedT4]
      option_command: [first]
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Order": {
        "task": "Task",
        "group": "Group",
        "arg": "Order",
        "dt": "filter-order-group",
        "value": ["RedT4", "first"],
        "option": ["SameT4", "RedT4"],
        "option_group": {
          "BookT4": ["SameT4", "RedT4"]
        },
        "option_command": [
          "first"
        ],
        "layout": "vert"
      }
    }
  }
}"""

    def test_filter_regex_levels_payload(self, fs):
        """Every option of a level table sits on a line of its own, the level keeps
        its keys: a table of a hundred entries stays readable in a diff."""
        gen = make_cross(fs, {
            'main': """\
Group:
  args:
    Filter:
      dt: filter-regex
      value: S9-DR-0.5 > reset
      pattern: '(?P<series>S[1-9])?-?(?P<family>DR)?-?(?P<detail>\\d\\.\\d)?'
      option_command: [reset]
      levels:
        - name: series
          option: [S8, S9]
        - name: family
          option:
            '': [DR]
            S9: [DR]
        - name: detail
          match: family
          option:
            '': ['0.5']
            S9-DR: {match: [series, family], option: ['0.5', '2.5']}
""",
        }, {
            'main': """\
Task:
  groups:
    Group:
  displays:
    - [{info: Group}, Group]
""",
        })
        assert nav_config_json(gen, 'main') == """\
{
  "card-Task-Group": {
    "_info": {"group": "Group", "arg": "_info", "card": "card-Task-Group"},
    "Group": {
      "Filter": {
        "task": "Task",
        "group": "Group",
        "arg": "Filter",
        "dt": "filter-regex",
        "value": ["S9-DR-0.5", "reset"],
        "option_command": [
          "reset"
        ],
        "levels": [
          {
            "name": "series",
            "option": [
              {
                "match": [],
                "option": {
                  "": ["S8", "S9"]
                }
              }
            ]
          },
          {
            "name": "family",
            "option": [
              {
                "match": ["series"],
                "option": {
                  "S9": ["DR"]
                }
              },
              {
                "match": [],
                "option": {
                  "": ["DR"]
                }
              }
            ]
          },
          {
            "name": "detail",
            "option": [
              {
                "match": ["series", "family"],
                "option": {
                  "S9-DR": ["0.5", "2.5"]
                }
              },
              {
                "match": [],
                "option": {
                  "": ["0.5"]
                }
              }
            ]
          }
        ],
        "layout": "vert",
        "pattern": "(?<series>S[1-9])?-?(?<family>DR)?-?(?<detail>\\\\d\\\\.\\\\d)?"
      }
    }
  }
}"""

    def test_variant_with_own_i18n(self, fs):
        """A variant overriding i18n binds the class and keeps its own title."""
        gen = make_cross(fs, {
            'main': """\
Base:
  args:
    Mode:
      value: a
      option: [a, b]
""",
            'gems': """\
Own:
  parent: Base
  override_i18n: true
  args:
    Mode:
      value: b
      option: [a, b]
""",
        }, {
            'main': """\
Task1:
  groups:
    Base:
""",
            'gems': """\
Task2:
  groups:
    Base: Own
""",
        })
        assert nav_config_json(gen, 'gems') == """\
{
  "card-Task2-Base": {
    "_info": {"group": "Own", "arg": "_info", "card": "card-Task2-Base"},
    "Base": {
      "Mode": {
        "task": "Task2",
        "group": "Base",
        "arg": "Mode",
        "cls": "Own",
        "i18ngroup": "Own",
        "dt": "select",
        "value": "b",
        "option": ["a", "b"]
      }
    }
  }
}"""

    def test_variant_without_own_i18n_uses_ancestor(self, fs):
        """A variant without override_i18n shows the title of its ancestor."""
        gen = make_cross(fs, {'main': MAIN_ARGS, 'gems': GEMS_ARGS},
                         {'main': MAIN_TASKS, 'gems': GEMS_TASKS})
        assert nav_config_json(gen, 'gems') == """\
{
  "card-GemsFarming-GemsCampaign": {
    "_info": {"group": "Campaign", "arg": "_info", "card": "card-GemsFarming-GemsCampaign"},
    "GemsCampaign": {
      "Name": {
        "task": "GemsFarming",
        "group": "GemsCampaign",
        "arg": "Name",
        "dt": "select",
        "value": "gems",
        "option": ["gems", "event"]
      }
    }
  }
}"""

    def test_dashboard_group_row(self, fs):
        """A dashboard group adds its type and color to the card."""
        gen = make_cross(fs, {
            'dash': """\
DashboardBase:
  args:
    Time: 2020-01-01 00:00:00
DashboardTotal:
  parent: DashboardBase
Oil:
  parent: DashboardTotal
  dashboard_color: "#FF0000"
  args:
    Value:
      value: 0
      range: 0~100
""",
        }, {
            'dash': """\
OilTask:
  groups:
    Oil:
  displays:
    - [Oil]
""",
        })
        assert nav_config_json(gen, 'dash') == """\
{
  "card-OilTask-Oil": {
    "_info": {"group": "Oil", "arg": "_info", "card": "card-OilTask-Oil"},
    "Oil": {
      "_info": {"group": "Oil", "arg": "_info", "dashboard": "Total", "dashboard_color": "#FF0000"},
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

    def test_dashboard_group_expand_row(self, fs):
        """A dashboard group expanded into the card keeps the flag on its `_info` row."""
        gen = make_cross(fs, {
            'dash': """\
DashboardBase:
  args:
    Time: 2020-01-01 00:00:00
DashboardAmount:
  parent: DashboardBase
Emotion:
  parent: DashboardAmount
  dashboard_expand: true
  args:
    Value:
      value: 0
      range: 0~150
    Control:
      value: auto
      option: [auto, manual]
""",
        }, {
            'dash': """\
Main:
  groups:
    Emotion1: Emotion
  displays:
    - [Emotion1]
""",
        })
        assert nav_config_json(gen, 'dash') == """\
{
  "card-Main-Emotion1": {
    "_info": {"group": "Emotion", "arg": "_info", "card": "card-Main-Emotion1"},
    "Emotion1": {
      "_info": {"group": "Emotion", "arg": "_info", "dashboard": "Amount", "dashboard_expand": true},
      "Time": {
        "task": "Main",
        "group": "Emotion1",
        "arg": "Time",
        "cls": "Emotion",
        "i18ngroup": "DashboardBase",
        "dt": "datetime",
        "value": "2020-01-01T00:00:00Z"
      },
      "Value": {
        "task": "Main",
        "group": "Emotion1",
        "arg": "Value",
        "cls": "Emotion",
        "i18ngroup": "Emotion",
        "dt": "input-int",
        "value": 0,
        "ge": 0,
        "le": 150
      },
      "Control": {
        "task": "Main",
        "group": "Emotion1",
        "arg": "Control",
        "cls": "Emotion",
        "i18ngroup": "Emotion",
        "dt": "select",
        "value": "auto",
        "option": ["auto", "manual"]
      }
    }
  }
}"""

    def test_dashboard_group_alias_uses_model_group(self, fs):
        """A dashboard group displayed under an alias records its model for i18n."""
        gen = make_cross(fs, {
            'main': """\
DashboardBase:
  args:
    Time: 2020-01-01 00:00:00
DashboardAmount:
  parent: DashboardBase
  args:
    Value: 0
EmotionRecord:
  parent: DashboardAmount
""",
            'gems': """\
GemsCampaign:
""",
        }, {
            'gems': """\
GemsFarming:
  groups:
    Emotion1: EmotionRecord
""",
        })
        assert nav_config_json(gen, 'gems') == """\
{
  "card-GemsFarming-Emotion1": {
    "_info": {"group": "EmotionRecord", "arg": "_info", "card": "card-GemsFarming-Emotion1"},
    "Emotion1": {
      "_info": {"group": "EmotionRecord", "arg": "_info", "dashboard": "Amount"},
      "Time": {
        "task": "GemsFarming",
        "group": "Emotion1",
        "arg": "Time",
        "cls": "EmotionRecord",
        "i18ngroup": "DashboardBase",
        "dt": "datetime",
        "value": "2020-01-01T00:00:00Z"
      },
      "Value": {
        "task": "GemsFarming",
        "group": "Emotion1",
        "arg": "Value",
        "cls": "EmotionRecord",
        "i18ngroup": "DashboardAmount",
        "dt": "input-int",
        "value": 0,
        "ge": 0
      }
    }
  }
}"""

    def test_dashboard_nav_has_no_card_info(self, fs):
        """The dashboard nav has no card `_info`, its data stays flat."""
        gen = make_cross(fs, {
            'dashboard': """\
Oil:
  args:
    Value: 0
""",
        }, {
            'dashboard': """\
OilTask:
  groups:
    Oil:
  displays:
    - [Oil]
""",
        })
        assert nav_config_json(gen, 'dashboard') == """\
{
  "card-OilTask-Oil": {
    "Oil": {
      "Value": {
        "task": "OilTask",
        "group": "Oil",
        "arg": "Value",
        "dt": "input-int",
        "value": 0
      }
    }
  }
}"""

    def test_card_info_must_exist(self, fs):
        """A card info pointing at an unknown group is reported."""
        gen = make_cross(fs, {'main': MAIN_ARGS}, {'main': MAIN_TASKS})
        config = gen.dict_nav_config['main']
        card = next(iter(config.tasks_data['Farming'].displays.values()))
        card.info = 'Missing'
        with pytest.raises(DefinitionError) as e:
            gen._generate_nav_config_json(config)
        assert e.value.msg == 'No such group "Missing"'
        assert e.value.value is card


class TestGenerateConfigJson:
    def test_writes_every_nav(self, fs):
        """Each nav gets its own {nav}_config.json, staged to git."""
        gen = make_cross(fs, {'main': MAIN_ARGS, 'gems': GEMS_ARGS},
                         {'main': MAIN_TASKS, 'gems': GEMS_TASKS})
        main = gen.dict_nav_config['main']
        gems = gen.dict_nav_config['gems']
        gitadd = GitAddSpy()
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json(gitadd=gitadd)
        assert capture.concat() == f"""\
INFO | Write file {main.config_file}
INFO | Write file {gems.config_file}
"""
        assert gitadd.files == [str(main.config_file), str(gems.config_file)]
        assert main.config_file.exists()
        assert gems.config_file.exists()

    def test_second_run_writes_nothing(self, fs):
        """The same data does not rewrite the files."""
        gen = make_cross(fs, {'main': MAIN_ARGS}, {'main': MAIN_TASKS})
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json()
        assert capture.concat() == (
            f'INFO | Write file {gen.dict_nav_config["main"].config_file}\n'
        )
        gitadd = GitAddSpy()
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json(gitadd=gitadd)
        assert capture.concat() == ''
        assert gitadd.files == []

    def test_deletes_empty_nav(self, fs):
        """A nav without card no longer has a config json, the deletion is staged."""
        gen = make_cross(fs, {'main': 'Info:\n'}, {'main': ''})
        config = gen.dict_nav_config['main']
        fs.create_file(config.config_file, contents='{}\n')
        gitadd = GitAddSpy()
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json(gitadd=gitadd)
        assert capture.concat() == f'INFO | Delete file {config.config_file}\n'
        assert not config.config_file.exists()
        assert gitadd.files == [str(config.config_file)]

    def test_absent_empty_nav_is_not_reported(self, fs):
        """A nav without card and without a previous config json deletes nothing."""
        gen = make_cross(fs, {'main': 'Info:\n'}, {'main': ''})
        config = gen.dict_nav_config['main']
        gitadd = GitAddSpy()
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json(gitadd=gitadd)
        assert capture.concat() == ''
        assert gitadd.files == []
        assert not config.config_file.exists()


class TestConfigJsonFile:
    def test_file_content(self, fs):
        """The file on disk is the pretty printed card data."""
        gen = make_cross(fs, {'main': MAIN_ARGS}, {'main': MAIN_TASKS})
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json()
        assert capture.concat() == (
            f'INFO | Write file {gen.dict_nav_config["main"].config_file}\n'
        )
        content = gen.dict_nav_config['main'].config_file.atomic_read_text()
        assert content == """\
{
  "card-Farming-Campaign": {
    "_info": {"group": "Campaign", "arg": "_info", "card": "card-Farming-Campaign"},
    "Campaign": {
      "Name": {
        "task": "Farming",
        "group": "Campaign",
        "arg": "Name",
        "dt": "select",
        "value": "main",
        "option": ["main", "event"]
      }
    },
    "StopCondition": {
      "Count": {
        "task": "Farming",
        "group": "StopCondition",
        "arg": "Count",
        "dt": "input-int",
        "value": 1
      }
    }
  }
}"""

    def test_second_run_is_a_noop(self, fs):
        """The same data does not rewrite the file."""
        gen = make_cross(fs, {'main': MAIN_ARGS}, {'main': MAIN_TASKS})
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json()
        assert capture.concat() == (
            f'INFO | Write file {gen.dict_nav_config["main"].config_file}\n'
        )
        config = gen.dict_nav_config['main']
        gitadd = GitAddSpy()
        with logger.mock_capture_writer() as capture:
            gen.generate_config_json(gitadd=gitadd)
        assert capture.concat() == ''
        assert gitadd.files == []
        assert config.config_file.exists()
