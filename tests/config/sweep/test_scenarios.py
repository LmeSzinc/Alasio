"""
The scenarios a stored config row goes through when a mod changes, one whole pass
each.

Every test here is a pass over a real (in-memory) config table: it stores the rows
a user's database would hold, runs the sweep, and asserts the counts, the bytes
that are left, the events and the lines a user reads. The matrix is no change, a
row whose model changed, one arg whose rule changed, a group the mod dropped, an
arg the model dropped, a default that moved, bytes that cannot be read, and a row
the model cannot express.
"""

import pytest
from msgspec import Struct, defstruct
from msgspec.msgpack import encode as msgpack_encode

from alasio.config.sweep.core import ConfigSweep
from alasio.config.sweep.model import ConfigSweepResult
from alasio.logger import logger
from tests.config.sweep.stubs import CONFIG_NAME, EMPTY_ROW, GARBAGE, StubGroupRef, StubMod, StubTaskRef, SweepTestBase

pytestmark = [
    pytest.mark.parallel,
]


class Group(Struct, omit_defaults=True, dict=True):
    """The shape of a generated group: every arg has a default, defaults are omitted"""
    Enable: bool = False
    Count: int = 0
    Name: str = 'default'


class OtherGroup(Struct, omit_defaults=True, dict=True):
    """A second model of the same storage key"""
    Enable: bool = False


class GroupCount5(Struct, omit_defaults=True, dict=True):
    """The same group after one default moved from 0 to 5"""
    Enable: bool = False
    Count: int = 5
    Name: str = 'default'


class StrictGroup(Struct, omit_defaults=True, forbid_unknown_fields=True):
    """A model that rejects an entry it does not declare"""
    Enable: bool = False


class RequiredGroup(Struct, omit_defaults=True):
    """A model a stored row can fail to satisfy at all"""
    Must: int


# A model with more args than the repair library has rounds: it gives up and
# answers the default row instead of the 101st replacement
BigGroup = defstruct(
    'BigGroup', [(f'F{i}', int, 0) for i in range(101)], omit_defaults=True, dict=True)


class ScenarioBase(SweepTestBase):
    """One pass over a config whose index declares a single group"""

    def run_pass(self, model, value=None, compact=True, clean=True):
        """
        Store one row (when given) and run a whole pass over it.

        Args:
            model (type): msgspec Struct class of the group.
            value (bytes): Value to store first, None to leave the table empty.
            compact (bool): True to also rewrite a valid row stored the old way.
            clean (bool): True to delete the rows the index no longer declares.

        Returns:
            ConfigSweep: The pass, holding its counts and events.
        """
        if value is not None:
            self.put('Main', 'Group', value)
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index, models={('model.py', 'Group'): model})
        return ConfigSweep(mod, CONFIG_NAME, clean=clean, compact=compact).run()

    def lines(self, passed):
        """Every line the events of the pass write, as one string"""
        with logger.mock_capture_writer() as capture:
            for event in passed.events:
                event.log(CONFIG_NAME)
        return capture.concat()


class CountingMod(StubMod):
    """A stub mod that records the models a pass resolves"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resolved = []

    def get_group_model(self, file, cls):
        self.resolved.append((file, cls))
        return super().get_group_model(file, cls)


class TestNoChange(ScenarioBase):
    """Nothing about the mod moved, so a pass has nothing to do"""

    def test_a_row_in_the_written_form_is_left_alone(self):
        stored = msgpack_encode(Group(Enable=True, Count=7))
        passed = self.run_pass(Group, stored)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked) == (1, 1)
        assert (result.validated, result.compacted, result.removed) == (0, 0, 0)
        assert (result.failed, result.skipped, result.replanned) == (0, 0, 0)
        assert result.events == ()
        assert self.get('Main', 'Group') == stored
        # A row that needs nothing is a count, not a log line
        assert self.lines(passed) == ''

    def test_a_pass_over_a_clean_config_opens_no_transaction(self):
        stored = msgpack_encode(Group(Enable=True))
        self.put('Main', 'Group', stored)
        statements, conn = self.start_trace()
        try:
            self.run_pass(Group)
        finally:
            conn.set_trace_callback(None)
        # One scan, and that is all: no BEGIN, no UPDATE
        assert len(statements) == 1
        assert statements[0].startswith('SELECT ')

    def test_a_row_that_was_never_written_is_not_created(self):
        """A missing row already reads as every arg at its default"""
        passed = self.run_pass(Group)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked, result.validated) == (0, 0, 0)
        assert self.get('Main', 'Group') is None
        assert self.lines(passed) == ''

    def test_a_group_without_a_row_never_resolves_its_model(self):
        """A group the database does not record has nothing to validate"""
        index = {'Main': StubTaskRef({
            'Group': StubGroupRef('Main'),
            'Other': StubGroupRef('Main', cls='Other'),
            'Third': StubGroupRef('Main', cls='Third'),
        })}
        mod = CountingMod(index, models={
            ('model.py', 'Group'): Group,
            ('model.py', 'Other'): Group,
            ('model.py', 'Third'): Group,
        })
        self.put('Main', 'Other', msgpack_encode(Group(Enable=True)))

        passed = ConfigSweep(mod, CONFIG_NAME).run()

        assert passed.checked == 1
        # The two groups without a row never had their model loaded
        assert mod.resolved == [('model.py', 'Other')]
        assert self.get('Main', 'Group') is None
        assert self.get('Main', 'Third') is None

    def test_an_empty_row_of_a_default_model_is_left_alone(self):
        """A group reset writes the empty map, and it reads as the default row"""
        passed = self.run_pass(Group, EMPTY_ROW)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.compacted, result.validated, result.events) == (0, 0, ())
        assert self.get('Main', 'Group') == EMPTY_ROW

    def test_an_empty_row_never_resolves_its_model(self):
        """A reset row is the default row: it passes the pass without a model"""
        self.put('Main', 'Group', EMPTY_ROW)
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = CountingMod(index, models={('model.py', 'Group'): Group})

        passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked) == (1, 1)
        assert (result.validated, result.compacted, result.failed) == (0, 0, 0)
        assert mod.resolved == []
        assert self.get('Main', 'Group') == EMPTY_ROW

    def test_an_empty_row_of_a_required_model_is_left_alone(self):
        """An empty row holds no entry, so there is nothing a model could reject"""
        passed = self.run_pass(RequiredGroup, EMPTY_ROW)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.checked, result.failed, result.validated) == (1, 0, 0)
        assert result.events == ()
        assert self.get('Main', 'Group') == EMPTY_ROW

    def test_a_second_pass_writes_nothing(self):
        """Sweep is a fixed point: a row it wrote needs no second write"""
        self.run_pass(Group, msgpack_encode({'Enable': 'yes', 'Count': 7}))
        statements, conn = self.start_trace()
        try:
            second = self.run_pass(Group)
        finally:
            conn.set_trace_callback(None)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, second)
        assert (result.validated, result.compacted, result.events) == (0, 0, ())
        assert not any(statement.startswith('BEGIN') for statement in statements)


class TestGroupModelChanged(ScenarioBase):
    """Scenario 1: the model of the whole group changed"""

    def test_broken_args_fall_back_and_the_rest_survive(self):
        passed = self.run_pass(Group, msgpack_encode({'Enable': 'yes', 'Count': 7, 'Name': 'keep'}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked, result.validated) == (1, 1, 1)
        assert (result.compacted, result.failed, result.skipped) == (0, 0, 0)
        assert self.get('Main', 'Group') == msgpack_encode(Group(Count=7, Name='keep'))
        event, = result.events
        assert [error.loc for error in event.errors] == [('Enable',)]
        assert event.new == msgpack_encode(Group(Count=7, Name='keep'))
        # What a page showed for the two surviving args is unchanged, so there is
        # no edit to replay
        assert event.set_events == ()
        assert self.lines(passed) == """\
WARNING | Config data validated at ":memory:" Main.Group: Expected `bool`, got `str` - at `$.Enable`
"""

    def test_every_arg_renamed_leaves_the_empty_row(self):
        """No arg the model declares is left, and no arg is an error either"""
        passed = self.run_pass(Group, msgpack_encode({'Alpha': 1, 'Beta': 2}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted) == (0, 1)
        assert self.get('Main', 'Group') == EMPTY_ROW
        event, = result.events
        assert event.errors == ()
        assert event.set_events == ()
        assert self.lines(passed) == """\
INFO | Config data compacted at ":memory:" Main.Group
"""

    def test_more_broken_args_than_the_library_can_repair_reset_the_whole_row(self):
        """Past its round limit msgspecerror answers the default row, and that is
        what gets stored: the library's answer, not a partial patch"""
        stored = msgpack_encode({f'F{i}': 'x' for i in range(101)})
        passed = self.run_pass(BigGroup, stored)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted, result.failed) == (1, 0, 0)
        assert self.get('Main', 'Group') == msgpack_encode(BigGroup())
        event, = result.events
        # The 100 replacements it walked plus the root error that gave up
        assert len(event.errors) == 101
        assert [error.loc for error in event.errors[-1:]] == [()]
        assert event.errors[-1].type.name == 'INPUT_REJECTED'
        assert event.errors[-1].msg == 'Input rejected: too many repair cycles'
        # Every reason is on the line: a summary would hide the one that matters
        line, = self.lines(passed).splitlines()
        assert line.startswith('WARNING | Config data validated at ":memory:" Main.Group: ')
        assert line.endswith('Input rejected: too many repair cycles')
        assert line.count('Expected `int`, got `str`') == 100
        assert '(+' not in line


class TestArgRuleChanged(ScenarioBase):
    """Scenario 2: the validation rule of a single arg changed"""

    def test_the_broken_arg_falls_back_and_the_rest_survive(self):
        passed = self.run_pass(Group, msgpack_encode({'Count': 'x', 'Name': 'keep'}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted, result.failed) == (1, 0, 0)
        assert self.get('Main', 'Group') == msgpack_encode(Group(Name='keep'))
        event, = result.events
        assert [error.loc for error in event.errors] == [('Count',)]
        assert event.set_events == ()
        assert self.lines(passed) == """\
WARNING | Config data validated at ":memory:" Main.Group: Expected `int`, got `str` - at `$.Count`
"""

    def test_an_arg_without_a_default_leaves_the_row_broken(self):
        """There is no value the library can build, so nothing is written"""
        stored = msgpack_encode({'Must': 'x'})
        self.put('Main', 'Group', stored)
        statements, conn = self.start_trace()
        try:
            passed = self.run_pass(RequiredGroup)
        finally:
            conn.set_trace_callback(None)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.checked, result.failed, result.validated) == (1, 1, 0)
        assert self.get('Main', 'Group') == stored
        # A row with nothing to write needs no lock
        assert not any(statement.startswith('BEGIN') for statement in statements)
        assert self.lines(passed) == """\
WARNING | Config data validation failed at ":memory:" Main.Group: Expected `int`, got `str` - at `$.Must`
"""


class TestGroupRemoved(ScenarioBase):
    """Scenario 3: the group no longer exists in the mod"""

    def test_a_group_the_mod_no_longer_declares_is_removed(self):
        self.put('Main', 'Group', msgpack_encode(Group(Enable=True)))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True, 'Count': 2}))
        self.put('Other', 'Group', msgpack_encode(Group()))
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index, models={('model.py', 'Group'): Group})

        passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked) == (3, 1)
        assert (result.validated, result.removed, result.failed) == (0, 2, 0)
        assert (result.compacted, result.skipped) == (0, 0)
        assert self.get('Main', 'Group') == msgpack_encode(Group(Enable=True))
        assert self.get('Main', 'Gone') is None
        assert self.get('Other', 'Group') is None
        assert [(event.task, event.group, event.removed) for event in result.events] == [
            ('Main', 'Gone', True), ('Other', 'Group', True)]
        # A group the mod stopped declaring is an update, not a fault
        assert self.lines(passed) == """\
INFO | Config data removed at ":memory:" Main.Gone
INFO | Config data removed at ":memory:" Other.Group
"""

    def test_a_leftover_written_after_the_scan_is_still_removed(self):
        """A leftover is unreachable because of its key, not because of its value"""
        self.put('Main', 'Group', msgpack_encode(Group()))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index, models={('model.py', 'Group'): Group})
        sweep = ConfigSweep(mod, CONFIG_NAME)
        sweep.prepare()
        self.put('Main', 'Gone', msgpack_encode({'Enable': False}))

        result = ConfigSweepResult.from_pass(CONFIG_NAME, sweep.run())

        assert (result.removed, result.skipped) == (1, 0)
        assert self.get('Main', 'Gone') is None

    def test_an_index_without_a_task_still_cleans_up(self):
        """A mod without a task is not an error: the row no ref names is a leftover"""
        index = {'_global_bind': StubTaskRef({'Group': StubGroupRef('_global_bind')})}
        mod = StubMod(index)
        self.put('Main', 'Group', msgpack_encode(Group()))

        result = ConfigSweepResult.from_pass(CONFIG_NAME, ConfigSweep(mod, CONFIG_NAME).run())

        # The row is keyed under Main, while the ref names _global_bind: no ref
        # answers for it, so it is removed like any other leftover
        assert result.removed == 1
        removed, = result.events
        assert (removed.task, removed.group, removed.removed) == ('Main', 'Group', True)
        assert self.get('Main', 'Group') is None


class TestArgRemoved(ScenarioBase):
    """Scenario 4: the model dropped an arg, the group is still there"""

    def test_the_entry_is_dropped_and_no_edit_is_reported(self):
        passed = self.run_pass(Group, msgpack_encode({'Enable': True, 'Legacy': 9}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted) == (0, 1)
        assert self.get('Main', 'Group') == msgpack_encode(Group(Enable=True))
        event, = result.events
        assert event.errors == ()
        # Nothing a page displayed changed: a key the model ignores was never
        # shown, so there is no edit to replay
        assert event.set_events == ()
        assert self.lines(passed) == """\
INFO | Config data compacted at ":memory:" Main.Group
"""

    def test_a_strict_model_drops_the_entry_and_keeps_the_rest(self):
        """The library reports the unknown entry and answers the row without it"""
        passed = self.run_pass(StrictGroup, msgpack_encode({'Enable': True, 'Legacy': 1}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        # An arg the model does not declare changes no value a reader sees, so the
        # rewrite is a compaction and not a validation
        assert (result.validated, result.compacted) == (0, 1)
        assert self.get('Main', 'Group') == msgpack_encode(StrictGroup(Enable=True))
        event, = result.events
        assert event.is_validation is False
        assert [error.loc for error in event.errors] == [('Legacy',)]
        # The level says nothing a user has to act on, the reason says what went
        assert self.lines(passed) == """\
INFO | Config data compacted at ":memory:" Main.Group: Object contains unknown field `Legacy`
"""


class TestDefaultChanged(ScenarioBase):
    """Scenario 5: a default moved, and a stored row may restate it"""

    def test_a_stored_value_equal_to_the_new_default_is_dropped(self):
        """The key is one no writer produces any more, and dropping it changes
        nothing a reader sees: the model answers the same value"""
        passed = self.run_pass(GroupCount5, msgpack_encode({'Count': 5}))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted) == (0, 1)
        assert self.get('Main', 'Group') == EMPTY_ROW
        event, = result.events
        assert event.set_events == ()
        assert self.lines(passed) == """\
INFO | Config data compacted at ":memory:" Main.Group
"""

    def test_a_value_that_differs_from_the_default_is_kept(self):
        """A value the user set is not the default, whatever the default was"""
        stored = msgpack_encode({'Count': 0})
        passed = self.run_pass(GroupCount5, stored)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted, result.events) == (0, 0, ())
        assert self.get('Main', 'Group') == stored
        assert self.lines(passed) == ''


class TestBrokenBytes(ScenarioBase):
    """Scenario 6: the stored bytes are not something the reader can decode"""

    @pytest.mark.parametrize('stored, message', [
        (GARBAGE, 'MessagePack data is malformed: trailing characters (byte 1)'),
        (b'', 'Input data was truncated'),
        # An older version wrote JSON into a column that now holds msgpack
        (b'{"Enable": true}', 'MessagePack data is malformed: trailing characters (byte 1)'),
        # Decodes, but not into the map a group is
        (msgpack_encode([1, 2]), 'Expected `object`, got `array`'),
    ])
    def test_a_row_that_cannot_be_read_becomes_the_default_row(self, stored, message):
        passed = self.run_pass(Group, stored)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted, result.failed) == (1, 0, 0)
        assert self.get('Main', 'Group') == EMPTY_ROW
        event, = result.events
        assert [error.loc for error in event.errors] == [()]
        assert event.set_events == ()
        # A root error names no path: there is nowhere under the row to point at
        assert self.lines(passed) == f"""\
WARNING | Config data validated at ":memory:" Main.Group: {message}
"""

    def test_a_row_with_invalid_utf8_keeps_the_args_it_could_read(self):
        """The library repairs the bytes in place, it does not drop the row"""
        passed = self.run_pass(Group, b'\x81\xa4Name\xa2\xff\xfe')
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.validated, result.compacted) == (1, 0)
        assert self.get('Main', 'Group') == msgpack_encode({'Name': '\ufffd\ufffd'})
        event, = result.events
        error, = event.errors
        assert error.type.name == 'UNICODE_DECODE_ERROR'
        # msgspec 0.23 reports invalid UTF-8 as a fixed DecodeError text, earlier
        # versions surface the codec's UnicodeDecodeError message
        assert error.msg in (
            'Invalid UTF-8 encoded string',
            "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte",
        )
        assert [(edit.arg, edit.value) for edit in event.set_events] == [
            ('Name', '\ufffd\ufffd')]
        assert self.lines(passed) == f"""\
WARNING | Config data validated at ":memory:" Main.Group: {error.msg}
"""


class TestModelCannotExpress(ScenarioBase):
    """Scenario 7: the pass has no model to write the row with"""

    def test_a_group_whose_model_cannot_be_loaded_is_an_error_not_a_leftover(self):
        """The index declares the group, so the row stays and the index is wrong"""
        stored = msgpack_encode({'Enable': True})
        self.put('Main', 'Group', stored)
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index)

        passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked) == (1, 0)
        assert (result.failed, result.removed, result.validated) == (1, 0, 0)
        assert self.get('Main', 'Group') == stored
        assert self.lines(passed) == """\
WARNING | Config data validation failed at ":memory:" Main.Group: DataInconsistent: no model for group "Group" in "model.py"
"""

    def test_a_group_whose_model_cannot_be_loaded_is_an_error_for_a_snapshot_too(self):
        """A worker sees the same index and reports the same failure"""
        stored = msgpack_encode({'Enable': True})
        self.put('Main', 'Group', stored)
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index)

        passed = ConfigSweep(mod, CONFIG_NAME, clean=False).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.checked, result.failed) == (0, 1)
        assert result.removed == 0
        assert self.get('Main', 'Group') == stored
        assert self.lines(passed) == """\
WARNING | Config data validation failed at ":memory:" Main.Group: DataInconsistent: no model for group "Group" in "model.py"
"""

    def test_a_key_declared_with_two_models_is_a_failure_that_is_not_removed(self):
        """Writing it with either model would fight the reader of the other"""
        stored = msgpack_encode({'Enable': True})
        self.put('Main', 'Group', stored)
        index = {
            'Main': StubTaskRef({'Group': StubGroupRef('Main', cls='Group')}),
            'Alas': StubTaskRef({'Group': StubGroupRef('Main', cls='OtherGroup')}),
        }
        mod = StubMod(index, models={
            ('model.py', 'Group'): Group, ('model.py', 'OtherGroup'): OtherGroup})

        with logger.mock_capture_writer() as capture:
            passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.checked, result.failed, result.removed) == (0, 1, 0)
        assert result.events[0].error_text() == (
            'DataInconsistent: the row is declared with different models')
        assert self.get('Main', 'Group') == stored
        assert capture.concat() == """\
WARNING | DataInconsistent: "Group" of task "Main" is declared with different models "model.py:Group" and "model.py:OtherGroup"
"""

    def test_a_conflicting_key_that_holds_a_reset_row_is_not_a_failure(self):
        """An empty map holds no setting to fail on"""
        self.put('Main', 'Group', EMPTY_ROW)
        index = {
            'Main': StubTaskRef({'Group': StubGroupRef('Main', cls='Group')}),
            'Alas': StubTaskRef({'Group': StubGroupRef('Main', cls='OtherGroup')}),
        }
        mod = StubMod(index, models={
            ('model.py', 'Group'): Group, ('model.py', 'OtherGroup'): OtherGroup})

        with logger.mock_capture_writer():
            passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.checked, result.failed, result.removed) == (1, 0, 0)
        assert result.events == ()
        assert self.get('Main', 'Group') == EMPTY_ROW

    def test_a_model_that_cannot_be_default_built_leaves_the_row(self):
        """The library answers NODEFAULT: there is no value to store"""
        stored = msgpack_encode({'Must': 'x'})
        passed = self.run_pass(RequiredGroup, stored)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.failed, result.validated, result.compacted) == (1, 0, 0)
        assert self.get('Main', 'Group') == stored
        assert result.events[0].new is None


class TestWholeConfig(ScenarioBase):
    """Several rows of one config in one pass, validated and cleaned together"""

    def test_every_scenario_of_one_database_is_settled_in_one_pass(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes', 'Count': 7}))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        self.put('Main', 'Broken', GARBAGE)
        index = {'Main': StubTaskRef({
            'Group': StubGroupRef('Main'),
            'Broken': StubGroupRef('Main', cls='Broken'),
        })}
        mod = StubMod(index, models={('model.py', 'Group'): Group, ('model.py', 'Broken'): Group})

        passed = ConfigSweep(mod, CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, passed)
        assert (result.scanned, result.checked) == (3, 2)
        assert (result.validated, result.removed, result.failed) == (2, 1, 0)
        assert self.get('Main', 'Group') == msgpack_encode(Group(Count=7))
        assert self.get('Main', 'Broken') == EMPTY_ROW
        assert self.get('Main', 'Gone') is None
        # The scan saw them in table order, and so does the log
        assert self.lines(passed) == """\
WARNING | Config data validated at ":memory:" Main.Group: Expected `bool`, got `str` - at `$.Enable`
WARNING | Config data validated at ":memory:" Main.Broken: MessagePack data is malformed: trailing characters (byte 1)
INFO | Config data removed at ":memory:" Main.Gone
"""
