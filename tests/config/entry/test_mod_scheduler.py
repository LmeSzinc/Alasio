import pytest

from alasio.config.const import DataInconsistent
from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.config.entry.mod_scheduler import ModScheduler
from alasio.config.entry.model import ModelConfigRef, ModelGroupRef, ModelTaskRef
from alasio.ext import env
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

entry = ModEntry(env.ALASIO_ROOT.joinpath('ExampleMod'))
# Building the mod needs the project root of the mod, and the tests read files
# relative to it
if not env.PROJECT_ROOT:
    env.set_project_root(entry.root)
env.ALASIO_ROOT.chdir_here()

# A model file of the example mod, so the refs of the tests look like real ones
FILE = 'module/config/main/main_model.py'


def group_ref(task, cls='Group', file=FILE):
    """A group reference of a task index"""
    return ModelGroupRef(file=file, cls=cls, task=task)


def task_ref(**groups):
    """A task entry of a task index, holding the given groups"""
    return ModelTaskRef(group=groups, config=ModelConfigRef(task=[], group=[]))


class IndexMod(ModScheduler):
    """
    A mod whose task index is the one under test.

    list_repair_refs() only reads task_index_data(), so an index is the whole
    input: no entry, no project root, no models.
    """

    def __init__(self, index):
        """
        Args:
            index (dict[str, ModelTaskRef]): Task index
        """
        self._index = index

    def task_index_data(self):
        return self._index


def listed(mod, **kwargs):
    """The (group, task, cls) triples of the result, in list order"""
    return [(group, ref.task, ref.cls) for group, ref in mod.list_repair_refs(**kwargs)]


class TestListRepairRefs:
    """Which rows one pass covers, and in what order"""

    def test_global_bind_groups_come_first(self):
        """A group bound to every task is listed before the groups of any task"""
        mod = IndexMod({
            '_global_bind': task_ref(Shared=group_ref('_global_bind')),
            'Main': task_ref(Main=group_ref('Main')),
        })
        assert listed(mod) == [('Shared', '_global_bind', 'Group'), ('Main', 'Main', 'Group')]

    def test_every_task_is_covered_in_index_order(self):
        """One call is the whole config, not the groups of one task"""
        mod = IndexMod({
            '_global_bind': task_ref(Shared=group_ref('_global_bind')),
            'Main': task_ref(Main=group_ref('Main')),
            'Alas': task_ref(Alas=group_ref('Alas')),
            'Gems': task_ref(Gems=group_ref('Gems')),
        })
        assert listed(mod) == [
            ('Shared', '_global_bind', 'Group'),
            ('Main', 'Main', 'Group'),
            ('Alas', 'Alas', 'Group'),
            ('Gems', 'Gems', 'Group'),
        ]

    def test_a_row_is_listed_under_the_task_that_owns_it(self):
        """A cross task reference reads the row of the owner, under the owner task"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='One')),
        })
        group, ref = mod.list_repair_refs()[0]
        assert (group, ref.task, ref.cls) == ('Shared', 'Main', 'One')

    def test_a_mod_without_tasks_lists_nothing(self):
        assert IndexMod({}).list_repair_refs() == []

    def test_a_mod_without_global_bind_still_lists_its_tasks(self):
        mod = IndexMod({'Main': task_ref(Main=group_ref('Main'))})
        assert listed(mod) == [('Main', 'Main', 'Group')]

    def test_the_result_is_a_list(self):
        """The caller gets a snapshot, it can walk the result more than once"""
        refs = IndexMod({'Main': task_ref(Main=group_ref('Main'))}).list_repair_refs()
        assert isinstance(refs, list)
        assert [(group, ref.task) for group, ref in refs] == [('Main', 'Main')]
        assert [(group, ref.task) for group, ref in refs] == [('Main', 'Main')]


class TestDuplicateDeclarations:
    """One row reached more than once: _global_bind and cross task references"""

    def test_global_bind_and_its_task_are_one_row(self):
        """The declaration of _global_bind is the declaration of the owner task"""
        mod = IndexMod({
            '_global_bind': task_ref(Emulator=group_ref('Device', cls='Emulator')),
            'Device': task_ref(Emulator=group_ref('Device', cls='Emulator')),
            'Main': task_ref(Main=group_ref('Main')),
        })
        with logger.mock_capture_writer() as capture:
            result = listed(mod)
        assert result == [('Emulator', 'Device', 'Emulator'), ('Main', 'Main', 'Group')]
        assert capture.concat() == ''

    def test_three_declarations_are_one_row(self):
        """A row declared by its owner and by two cross task references"""
        mod = IndexMod({
            'OpsiGeneral': task_ref(OpsiGeneral=group_ref('OpsiGeneral')),
            'OpsiDaily': task_ref(OpsiGeneral=group_ref('OpsiGeneral')),
            'OpsiExplore': task_ref(OpsiGeneral=group_ref('OpsiGeneral')),
        })
        with logger.mock_capture_writer() as capture:
            result = listed(mod)
        assert result == [('OpsiGeneral', 'OpsiGeneral', 'Group')]
        assert capture.concat() == ''

    def test_the_first_declaration_is_the_one_kept(self):
        """The ref of a row is the one of its first declaration"""
        mod = IndexMod({
            '_global_bind': task_ref(Shared=group_ref('_global_bind')),
            'Main': task_ref(Shared=group_ref('_global_bind')),
        })
        assert listed(mod) == [('Shared', '_global_bind', 'Group')]

    def test_two_files_with_the_same_class_are_a_conflict(self):
        """A model is a (file, class) pair: the same class name is not the same model"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One', file='one.py')),
            'Alas': task_ref(Shared=group_ref('Main', cls='One', file='two.py')),
        })
        with logger.mock_capture_writer() as capture:
            result = listed(mod)
        assert result == []
        assert capture.concat() == (
            'WARNING | DataInconsistent: "Shared" of task "Main" is declared with different '
            'models "one.py:One" and "two.py:One"\n')


class TestConflicts:
    """One row declared with two models: there is no right model to repair it with"""

    def test_a_row_with_two_models_is_not_listed(self):
        """The row is left out, the rest of the config is still listed"""
        mod = IndexMod({
            'Main': task_ref(Model=group_ref('Main'), Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='Two')),
        })
        with logger.mock_capture_writer() as capture:
            result = listed(mod)
        assert result == [('Model', 'Main', 'Group')]
        assert capture.concat() == (
            'WARNING | DataInconsistent: "Shared" of task "Main" is declared with different models '
            '"module/config/main/main_model.py:One" and "module/config/main/main_model.py:Two"\n')

    def test_a_conflicting_row_is_reported_once(self):
        """The third declaration, same as the first, does not report it again"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='Two')),
            'Gems': task_ref(Shared=group_ref('Main', cls='One')),
        })
        with logger.mock_capture_writer() as capture:
            result = listed(mod)
        assert result == []
        assert capture.concat().count('DataInconsistent') == 1

    def test_a_conflicting_row_does_not_come_back(self):
        """Once dropped, a later declaration with the first model keeps it out"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='Two')),
            'Gems': task_ref(Shared=group_ref('Main', cls='One')),
        })
        assert mod.list_repair_refs() == []

    def test_a_conflicting_row_can_raise(self):
        """The generator rejects the index instead of writing a row it cannot answer"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='Two')),
        })
        with pytest.raises(DataInconsistent) as e:
            mod.list_repair_refs(raise_on_conflict=True)
        assert str(e.value) == (
            '"Shared" of task "Main" is declared with different models '
            '"module/config/main/main_model.py:One" and "module/config/main/main_model.py:Two"')

    def test_a_conflict_before_the_last_task_still_raises(self):
        """The whole index is walked, a conflict is not masked by a later task"""
        mod = IndexMod({
            'Main': task_ref(Shared=group_ref('Main', cls='One')),
            'Alas': task_ref(Shared=group_ref('Main', cls='Two')),
        })
        with logger.mock_capture_writer() as capture:
            with pytest.raises(DataInconsistent):
                mod.list_repair_refs(raise_on_conflict=True)
        assert capture.concat() == ''


@pytest.fixture(scope='module')
def mod():
    """The index of ExampleMod, the one the repair pass runs on"""
    return Mod(entry)


@pytest.fixture(scope='module')
def refs(mod):
    """The refs of that index, built once for the module"""
    with logger.mock_capture_writer() as capture:
        refs = mod.list_repair_refs()
    # No conflict in a generated index, nothing to report
    assert capture.concat() == ''
    return refs


class TestExampleMod:
    """The index of ExampleMod, the one the repair pass runs on"""

    def test_every_declared_row_is_listed_once(self, mod, refs):
        """The result is the index, deduplicated, in declaration order"""
        index = mod.task_index_data()
        declared = [
            (ref.task, group)
            for task in (index.get('_global_bind'), *index.values())
            if task is not None
            for group, ref in task.group.items()
        ]
        assert [(ref.task, group) for group, ref in refs] == list(dict.fromkeys(declared))
        assert len(refs) == 63

    def test_the_global_bind_is_listed_first(self, mod, refs):
        global_bind = mod.task_index_data()['_global_bind'].group
        assert [group for group, _ in refs[:len(global_bind)]] == list(global_bind)

    def test_no_row_is_declared_with_two_models(self, mod, refs):
        """The generated index is consistent, so the check can be strict"""
        mod.list_repair_refs(raise_on_conflict=True)

    def test_the_refs_are_the_structs_of_the_index(self, refs):
        """task_index_data() is decoded with msgspec, there is nothing to adapt"""
        assert all(isinstance(ref, ModelGroupRef) for _, ref in refs)
