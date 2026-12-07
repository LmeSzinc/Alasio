"""
Tests of the merged task data of a cross-nav generator.

`tasks_data` is the tasks of the library plus the tasks of the mod being
generated. A process builds several generators (the library is built while a mod
is generated, and a backend serves several mods), so the dict of the library must
stay its own: the tasks of one mod must not appear in the library, nor in the
next mod.
"""

from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.ext.path.calc import joinpath
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import make_cross, make_entry, nav_dir

NAVS = {
    'main': """\
Campaign:
  args:
    Name: main
StopCondition:
  args:
    Count: 1
""",
    'gems': """\
GemsCampaign:
  parent: Campaign
  args:
    Name: gems
""",
}

TASKS = {
    'main': """\
Farming:
  groups:
    Campaign:
    StopCondition:
""",
    'gems': """\
GemsFarming:
  groups:
    GemsCampaign:
""",
}

TASKS_OTHER = {
    'main': """\
Harvest:
  groups:
    Campaign:
    StopCondition:
""",
    'gems': """\
GemsHarvest:
  groups:
    GemsCampaign:
""",
}


def replace_tasks(fs, tasks):
    for nav, yaml in tasks.items():
        file = joinpath(nav_dir(fs, nav), f'{nav}.tasks.yaml')
        fs.remove(file)
        fs.create_file(file, contents=yaml)


def build_over_existing(fs):
    """A second generator over the navs already written, nothing is created"""
    gen = CrossNavGenerator(make_entry(fs))
    gen.build_group_mro()
    gen.validate_nav_model_parents()
    return gen


class TestTasksData:
    def test_a_mod_does_not_share_the_dict_of_the_library(self, fs):
        gen = make_cross(fs, NAVS, TASKS, CrossNavGenerator)
        assert list(gen.tasks_data) == ['Farming', 'GemsFarming']
        # the merge reads the library, it does not write into it
        assert gen.tasks_data is not gen.alasio.tasks_data
        assert list(gen.alasio.tasks_data) == []

    def test_the_tasks_of_two_mods_stay_apart(self, fs):
        make_cross(fs, NAVS, TASKS, CrossNavGenerator)
        # a second mod over the same root, with other task names
        replace_tasks(fs, TASKS_OTHER)
        gen = build_over_existing(fs)
        assert list(gen.tasks_data) == ['Harvest', 'GemsHarvest']
        assert list(gen.alasio.tasks_data) == []
