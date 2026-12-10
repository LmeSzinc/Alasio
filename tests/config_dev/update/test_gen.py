import pytest

from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.update.gen import GenUpdateIndex, parse_update_funcs
from alasio.ext.file.jsonfile import json_dumps_custom_indent
from alasio.testing.filesystem import fs  # noqa: F401
from tests.config_dev.gen.helpers import make_cross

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
def update_farming(Farming_Campaign: dict, Farming_StopCondition: dict) -> None:
    Farming_Campaign['Name'] = 'x'
    Farming_StopCondition.pop('Count', None)


def helper(value):
    return value
"""


class TestParseUpdateFuncs:
    """
    Only `update*` functions are update functions, an argument is named after
    the row it receives.
    """

    def test_update_functions_only(self):
        funcs = parse_update_funcs(SOURCE, file='v1.py')
        assert [func.name for func in funcs] == ['update_farming']

    @pytest.mark.parametrize('name', ['update', 'update_', 'update_farming'])
    def test_a_name_starting_with_update_is_a_function(self, name):
        """The bare name counts: a version with one function may name it `update`"""
        funcs = parse_update_funcs(
            f'def {name}(Farming_Campaign: dict) -> None:\n    pass\n', file='v1.py')
        assert [func.name for func in funcs] == [name]
        assert funcs[0].args == {'Farming_Campaign': ('Farming', 'Campaign')}

    def test_the_bare_name_keeps_the_contract(self):
        with pytest.raises(DefinitionError) as excinfo:
            parse_update_funcs('def update(emotion: dict) -> None:\n    pass\n', file='v1.py')
        assert excinfo.value.keys == ['update', 'emotion']

    def test_args_mapping(self):
        funcs = parse_update_funcs(SOURCE, file='v1.py')
        assert funcs[0].args == {'Farming_Campaign': ('Farming', 'Campaign'),
                                 'Farming_StopCondition': ('Farming', 'StopCondition')}

    @pytest.mark.parametrize('source, message', [
        (
            'def update_nothing() -> None:\n    pass\n',
            'must declare at least one row argument',
        ),
        (
            "def update_x(Main_Emotion: dict, /) -> None:\n    pass\n",
            'must not have positional-only arguments',
        ),
        (
            'def update_x(*args) -> None:\n    pass\n',
            'must not have *args',
        ),
        (
            'def update_x(**kwargs) -> None:\n    pass\n',
            'must not have **kwargs',
        ),
        (
            "def update_x(*, Main_Emotion: dict) -> None:\n    pass\n",
            'must not have keyword-only arguments',
        ),
        (
            "def update_x(Main_Emotion) -> None:\n    pass\n",
            'must be annotated as dict',
        ),
        (
            "def update_x(Main_Emotion: str) -> None:\n    pass\n",
            'must be annotated as dict',
        ),
        (
            "def update_x(emotion: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "def update_x(main_Emotion: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "def update_x(Main_Emotion_Extra: dict) -> None:\n    pass\n",
            'must be named after its row as "Task_Group"',
        ),
        (
            "async def update_x(Main_Emotion: dict) -> None:\n    pass\n",
            'must not be async',
        ),
        (
            "def update_x(Main_Emotion: dict) -> None:\n    pass\n"
            "def update_x(Main_Fleet: dict) -> None:\n    pass\n",
            'Duplicate update function "update_x"',
        ),
        (
            'def update_x(:\n',
            'SyntaxError in update file',
        ),
    ])
    def test_invalid_function_is_reported(self, source, message):
        with pytest.raises(DefinitionError) as excinfo:
            parse_update_funcs(source, file='v1.py')
        error = excinfo.value
        assert message in error.msg
        assert error.file == 'v1.py'

    def test_the_error_points_at_the_argument(self):
        with pytest.raises(DefinitionError) as excinfo:
            parse_update_funcs("def update_x(emotion: dict) -> None:\n    pass\n", file='v1.py')
        assert excinfo.value.keys == ['update_x', 'emotion']

    def test_a_function_outside_the_prefix_is_ignored(self):
        funcs = parse_update_funcs(
            'def update_x(Farming_Campaign: dict) -> None:\n    pass\n'
            'def helper(value):\n    return value\n'
            'def refresh(not_a_row) -> str:\n    return ""\n',
            file='v1.py')
        assert [func.name for func in funcs] == ['update_x']

    @pytest.mark.parametrize('name', ['_update', '_update_x', '_helper'])
    def test_a_private_function_is_not_an_update_function(self, name):
        """A name that starts with "_" is never an update function"""
        funcs = parse_update_funcs(
            'def update_x(Farming_Campaign: dict) -> None:\n    pass\n'
            f'def {name}(Farming_Campaign: dict) -> None:\n    pass\n',
            file='v1.py')
        assert [func.name for func in funcs] == ['update_x']

    def test_a_file_without_an_update_function_is_rejected(self):
        """A version file ships as a migration, it must migrate something"""
        with pytest.raises(DefinitionError) as excinfo:
            parse_update_funcs(
                'def helper(value):\n    return value\n'
                'def refresh() -> None:\n    pass\n',
                file='v1.py')
        error = excinfo.value
        assert error.msg == (
            'No update function: a version file must declare a module-level function whose '
            'name starts with "update" and takes at least one row argument')
        assert error.file == 'v1.py'

    def test_a_file_with_only_private_functions_is_rejected(self):
        """`_update` looks like an update function, it is not one"""
        with pytest.raises(DefinitionError) as excinfo:
            parse_update_funcs(
                'def _update(Farming_Campaign: dict) -> None:\n    pass\n'
                'def _update_x(Farming_Campaign: dict) -> None:\n    pass\n',
                file='v1.py')
        assert 'No update function' in excinfo.value.msg


class TestDictGroupOwners:
    """
    The reverse index of `dict_intask_group`, cached on the generator.
    """

    @pytest.fixture
    def gen(self, fs):
        return make_cross(fs, NAVS, TASKS, GenUpdateIndex)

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
        }, GenUpdateIndex)

        assert gen.dict_group_owners['Campaign'] == {'Farming', 'GemsFarming'}


class TestGenUpdateIndex:
    """
    update.index.json is built from the `_update` folder of the mod.
    """

    @pytest.fixture
    def gen(self, fs):
        return make_cross(fs, NAVS, TASKS, GenUpdateIndex)

    def write(self, fs, gen, version, source=SOURCE):
        fs.create_file(f'{gen.update_folder}/v{version}.py', contents=source)

    def render(self, gen):
        return json_dumps_custom_indent(gen.update_index_data).decode()

    def test_no_update_folder(self, fs, gen):
        assert gen.update_index_data == {}

    def test_one_version_one_function_is_inline(self, fs, gen):
        """A version with a single function keeps it on the line of the key"""
        self.write(fs, gen, 1)
        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [{"name": "update_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  }
}"""

    def test_a_bare_update_function_is_written(self, fs, gen):
        """A version named `update` reaches the index like a suffixed one"""
        self.write(fs, gen, 1, source="""\
def update(Farming_Campaign: dict) -> None:
    Farming_Campaign['Name'] = 'x'
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [{"name": "update", "args": {"Farming_Campaign": ["Farming", "Campaign"]}}]
  }
}"""

    def test_two_functions_keep_one_line_each(self, fs, gen):
        """A version with several functions lists them one per line"""
        self.write(fs, gen, 1, source=SOURCE + """\

def update_stop(Farming_StopCondition: dict) -> None:
    Farming_StopCondition['Count'] = 0
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [
      {"name": "update_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}},
      {"name": "update_stop", "args": {"Farming_StopCondition": ["Farming", "StopCondition"]}}
    ]
  }
}"""

    def test_two_versions(self, fs, gen):
        self.write(fs, gen, 1)
        self.write(fs, gen, 2, source="""\
def update_gems(GemsFarming_GemsCampaign: dict) -> None:
    GemsFarming_GemsCampaign['Name'] = 'y'
""")
        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [{"name": "update_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  },
  "2": {
    "file": "_update/v2.py",
    "func": [{"name": "update_gems", "args": {"GemsFarming_GemsCampaign": ["GemsFarming", "GemsCampaign"]}}]
  }
}"""

    def test_a_version_file_without_update_function_is_rejected(self, fs, gen):
        """A file in the update folder that migrates nothing stops the generation"""
        self.write(fs, gen, 1, source='def helper(value):\n    return value\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.update_index_data
        assert 'No update function' in excinfo.value.msg
        assert excinfo.value.file.endswith('_update/v1.py')

    def test_a_version_file_with_only_a_private_function_is_rejected(self, fs, gen):
        """`_update` is a helper name, not an update function"""
        self.write(fs, gen, 1, source='def _update(Farming_Campaign: dict) -> None:\n    pass\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.update_index_data
        assert 'No update function' in excinfo.value.msg

    def test_a_broken_chain_is_rejected(self, fs, gen):
        self.write(fs, gen, 1)
        self.write(fs, gen, 3)
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.update_index_data
        assert 'missing "v2.py"' in excinfo.value.msg

    def test_a_group_of_another_task_is_rejected(self, fs, gen):
        # GemsCampaign is declared by GemsFarming: a row named here is never read
        self.write(fs, gen, 1, source='def update_x(Farming_GemsCampaign: dict) -> None:\n    pass\n')
        with pytest.raises(DefinitionError) as excinfo:
            _ = gen.update_index_data
        assert excinfo.value.msg == (
            'Argument "Farming_GemsCampaign" of "update_x" refers to "Farming.GemsCampaign", '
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
        self.write(fs, gen, 1, source='def update_x(Farming_Retired: dict) -> None:\n    pass\n')
        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [{"name": "update_x", "args": {"Farming_Retired": ["Farming", "Retired"]}}]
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
        }, GenUpdateIndex)
        self.write(fs, gen, 1)

        assert self.render(gen) == """\
{
  "1": {
    "file": "_update/v1.py",
    "func": [{"name": "update_farming", "args": {"Farming_Campaign": ["Farming", "Campaign"], "Farming_StopCondition": ["Farming", "StopCondition"]}}]
  }
}"""
