import pytest

from alasio.config_dev.migrate.gen import GenMigrateIndex, parse_migrate_funcs
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.file.jsonfile import json_dumps_custom_indent
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import make_cross

pytestmark = [
    pytest.mark.parallel,
]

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

SOURCE = """\
def migrate_farming(Farming_Campaign: dict, Farming_StopCondition: dict) -> None:
    Farming_Campaign['Name'] = 'x'
    Farming_StopCondition.pop('Count', None)


def helper(value):
    return value
"""


class TestParseMigrateFuncs:
    """
    Only `migrate*` functions are migration functions, an argument is named after
    the row it receives.
    """

    def test_migrate_functions_only(self):
        funcs = parse_migrate_funcs(SOURCE, file='v1.py')
        assert [func.name for func in funcs] == ['migrate_farming']

    @pytest.mark.parametrize('name', ['migrate', 'migrate_', 'migrate_farming'])
    def test_a_name_starting_with_migrate_is_a_function(self, name):
        """The bare name counts: a version with one function may name it `migrate`"""
        funcs = parse_migrate_funcs(
            f'def {name}(Farming_Campaign: dict) -> None:\n    pass\n', file='v1.py')
        assert [func.name for func in funcs] == [name]
        assert funcs[0].args == {'Farming_Campaign': ('Farming', 'Campaign')}

    def test_the_bare_name_keeps_the_contract(self):
        with pytest.raises(DefinitionError) as excinfo:
            parse_migrate_funcs('def migrate(emotion: dict) -> None:\n    pass\n', file='v1.py')
        assert excinfo.value.keys == ['migrate', 'emotion']

    def test_args_mapping(self):
        funcs = parse_migrate_funcs(SOURCE, file='v1.py')
        assert funcs[0].args == {'Farming_Campaign': ('Farming', 'Campaign'),
                                 'Farming_StopCondition': ('Farming', 'StopCondition')}

    @pytest.mark.parametrize('source, message', [
        (
            'def migrate_nothing() -> None:\n    pass\n',
            'must declare at least one row argument',
        ),
        (
            "def migrate_x(Main_Emotion: dict, /) -> None:\n    pass\n",
            'must not have positional-only arguments',
        ),
        (
            'def migrate_x(*args) -> None:\n    pass\n',
            'must not have *args',
        ),
        (
            'def migrate_x(**kwargs) -> None:\n    pass\n',
            'must not have **kwargs',
        ),
        (
            "def migrate_x(*, Main_Emotion: dict) -> None:\n    pass\n",
            'must not have keyword-only arguments',
        ),
        (
            "def migrate_x(Main_Emotion) -> None:\n    pass\n",
            'must be annotated as dict',
        ),
        (
            "def migrate_x(Main_Emotion: str) -> None:\n    pass\n",
            'must be annotated as dict',
        ),
        (
            "def migrate_x(emotion: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "def migrate_x(main_Emotion: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "def migrate_x(Main_Emotion_Extra: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "async def migrate_x(Main_Emotion: dict) -> None:\n    pass\n",
            'must not be async',
        ),
        (
            "def migrate_x(Main_Emotion: dict) -> None:\n    pass\n"
            "def migrate_x(Main_Fleet: dict) -> None:\n    pass\n",
            'Duplicate migration function "migrate_x"',
        ),
        (
            'def migrate_x(:\n',
            'SyntaxError in migration file',
        ),
    ])
    def test_invalid_function_is_reported(self, source, message):
        with pytest.raises(DefinitionError) as excinfo:
            parse_migrate_funcs(source, file='v1.py')
        error = excinfo.value
        assert message in error.msg
        assert error.file == 'v1.py'

    def test_the_error_points_at_the_argument(self):
        with pytest.raises(DefinitionError) as excinfo:
            parse_migrate_funcs("def migrate_x(emotion: dict) -> None:\n    pass\n", file='v1.py')
        assert excinfo.value.keys == ['migrate_x', 'emotion']

    def test_a_function_outside_the_prefix_is_ignored(self):
        funcs = parse_migrate_funcs(
            'def migrate_x(Farming_Campaign: dict) -> None:\n    pass\n'
            'def helper(value):\n    return value\n'
            'def refresh(not_a_row) -> str:\n    return ""\n',
            file='v1.py')
        assert [func.name for func in funcs] == ['migrate_x']

    @pytest.mark.parametrize('name', ['_migrate', '_migrate_x', '_helper'])
    def test_a_private_function_is_not_an_migrate_function(self, name):
        """A name that starts with "_" is never a migration function"""
        funcs = parse_migrate_funcs(
            'def migrate_x(Farming_Campaign: dict) -> None:\n    pass\n'
            f'def {name}(Farming_Campaign: dict) -> None:\n    pass\n',
            file='v1.py')
        assert [func.name for func in funcs] == ['migrate_x']

    def test_a_file_without_an_migrate_function_is_rejected(self):
        """A version file ships as a migration, it must migrate something"""
        with pytest.raises(DefinitionError) as excinfo:
            parse_migrate_funcs(
                'def helper(value):\n    return value\n'
                'def refresh() -> None:\n    pass\n',
                file='v1.py')
        error = excinfo.value
        assert error.msg == (
            'No migration function: a version file must declare a module-level function whose '
            'name starts with "migrate" and takes at least one row argument')
        assert error.file == 'v1.py'

    def test_a_file_with_only_private_functions_is_rejected(self):
        """`_migrate` looks like a migration function, it is not one"""
        with pytest.raises(DefinitionError) as excinfo:
            parse_migrate_funcs(
                'def _migrate(Farming_Campaign: dict) -> None:\n    pass\n'
                'def _migrate_x(Farming_Campaign: dict) -> None:\n    pass\n',
                file='v1.py')
        assert 'No migration function' in excinfo.value.msg


class TestDictGroupOwners:
    """
    The reverse index of `dict_intask_group`, cached on the generator.
    """

    @pytest.fixture
    def gen(self, fs):
        return make_cross(fs, NAVS, TASKS, GenMigrateIndex)

    def test_every_group_maps_to_the_tasks_declaring_it(self, gen):
        assert gen.dict_group_owners == {
            'Campaign': {'Farming'},
            'StopCondition': {'Farming'},
            'GemsCampaign': {'GemsFarming'},
        }

    def test_the_value_is_a_set_of_task_names(self, gen):
        assert all(isinstance(owners, set) for owners in gen.dict_group_owners.values())
        assert all(
            isinstance(task, str)
            for owners in gen.dict_group_owners.values() for task in owners)

    def test_the_answer_is_cached(self, gen):
        assert gen.dict_group_owners is gen.dict_group_owners

    def test_a_group_of_two_tasks_keeps_both(self, fs):
        gen = make_cross(fs, NAVS, {
            'main': """\
Farming:
  groups:
    Campaign:
""",
            'gems': """\
GemsFarming:
  groups:
    Campaign:
""",
        }, GenMigrateIndex)

        assert gen.dict_group_owners['Campaign'] == {'Farming', 'GemsFarming'}


class TestGenMigrateIndex:
    """
    migrate.index.json is built from the `_migrate` folder of the mod.
    """

    @pytest.fixture
    def gen(self, fs):
        return make_cross(fs, NAVS, TASKS, GenMigrateIndex)

    def write(self, fs, gen, version, source=SOURCE):
        fs.create_file(f'{gen.migrate_folder}/v{version}.py', contents=source)

    def render(self, gen):
        return json_dumps_custom_indent(gen.migrate_index_data).decode()

    def test_no_migrate_folder(self, fs, gen):
        assert gen.migrate_index_data == {}

    def test_one_version_one_function_is_inline(self, fs, gen):
        """A version with a single function keeps it on the line of the key"""
        self.write(fs, gen, 1)
        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  }
}"""

    def test_a_bare_migrate_function_is_written(self, fs, gen):
        """A version named `migrate` reaches the index like a suffixed one"""
        self.write(fs, gen, 1, source="""\
def migrate(Farming_Campaign: dict) -> None:
    Farming_Campaign['Name'] = 'x'
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate", "args": {"Farming_Campaign": ["Farming", "Campaign"]}}]
  }
}"""

    def test_two_functions_keep_one_line_each(self, fs, gen):
        """A version with several functions lists them one per line"""
        self.write(fs, gen, 1, source=SOURCE + """\

def migrate_stop(Farming_StopCondition: dict) -> None:
    Farming_StopCondition['Count'] = 0
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [
      {"name": "migrate_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}},
      {"name": "migrate_stop", "args": {"Farming_StopCondition": ["Farming", "StopCondition"]}}
    ]
  }
}"""

    def test_two_versions(self, fs, gen):
        self.write(fs, gen, 1)
        self.write(fs, gen, 2, source="""\
def migrate_gems(GemsFarming_GemsCampaign: dict) -> None:
    GemsFarming_GemsCampaign['Name'] = 'y'
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  },
  "2": {
    "file": "_migrate/v2.py",
    "func": [{"name": "migrate_gems", "args": {"GemsFarming_GemsCampaign": ["GemsFarming", "GemsCampaign"]}}]
  }
}"""

    def test_a_version_file_without_migrate_function_is_rejected(self, fs, gen):
        """A file in the migration folder that migrates nothing stops the generation"""
        self.write(fs, gen, 1, source='def helper(value):\n    return value\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data
        assert 'No migration function' in excinfo.value.msg
        assert excinfo.value.file.endswith('_migrate/v1.py')

    def test_a_version_file_with_only_a_private_function_is_rejected(self, fs, gen):
        """`_migrate` is a helper name, not a migration function"""
        self.write(fs, gen, 1, source='def _migrate(Farming_Campaign: dict) -> None:\n    pass\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data
        assert 'No migration function' in excinfo.value.msg

    def test_a_broken_chain_is_rejected(self, fs, gen):
        self.write(fs, gen, 1)
        self.write(fs, gen, 3)
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data
        assert 'missing "v2.py"' in excinfo.value.msg

    def test_a_group_of_another_task_is_rejected(self, fs, gen):
        # GemsCampaign is declared by GemsFarming: a row named here is never read
        self.write(fs, gen, 1, source='def migrate_x(Farming_GemsCampaign: dict) -> None:\n    pass\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.migrate_index_data
        assert excinfo.value.msg == (
            'Argument "Farming_GemsCampaign" of "migrate_x" refers to "Farming.GemsCampaign", '
            'which is a group of "GemsFarming", not of "Farming"')

    def test_a_group_no_task_declares_any_more_is_accepted(self, fs, gen):
        """
        A version file keeps the group names of the release that shipped it, and
        a release after it may remove the group.

        The key then writes a row no reader can reach, which the repair deletes as
        a leftover: it is not an error of the file, and generation must not stop.
        A typo looks the same here and is caught by the chain test of the mod, where
        the row has no model.
        """
        self.write(fs, gen, 1, source='def migrate_x(Farming_Retired: dict) -> None:\n    pass\n')
        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_x", "args": {"Farming_Retired": ["Farming", "Retired"]}}]
  }
}"""

    def test_a_group_a_later_release_removed_is_accepted(self, fs):
        """The release that ships the file may also be the one that removes the group"""
        gen = make_cross(fs, NAVS, {
            'main': """\
Farming:
  groups:
    StopCondition:
""",
        }, GenMigrateIndex)
        self.write(fs, gen, 1)

        assert self.render(gen) == """\
{
  "1": {
    "file": "_migrate/v1.py",
    "func": [{"name": "migrate_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  }
}"""
