"""
Tests for the sweep algorithm: what a row is planned to become, which rows a
pass covers, and how a plan is settled inside its write transaction.
"""
import datetime as d
import typing as t

import pytest
from msgspec import NODEFAULT, Struct, field
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspec.structs import replace
from msgspecerror import ErrorType, load_msgpack_with_default

from alasio.config.sweep import core as sweep_core
from alasio.config.sweep.core import ConfigSweep, delete_value, plan_group_validate, read_value, write_value
from alasio.config.sweep.model import ConfigSweepResult
from alasio.logger import logger
from tests.config.sweep.stubs import (
    CONFIG_NAME, EMPTY_ROW, GARBAGE, NOW, StubGroupRef, StubMod, StubTaskRef, SweepTestBase
)

pytestmark = [
    pytest.mark.parallel,
]


class Nested(Struct, frozen=True):
    Value: int = 0
    Flag: bool = False


class Sample(Struct):
    Enable: bool = False
    Count: int = 0
    Name: str = 'default'
    Items: t.Tuple[int, ...] = ()
    Inner: Nested = field(default_factory=Nested)
    Filter: t.Dict[str, int] = {}


class Strict(Struct, forbid_unknown_fields=True):
    Enable: bool = False


class Required(Struct):
    Must: int


class Timed(Struct):
    Enable: bool = False
    NextRun: d.datetime = NOW


class StrictInner(Struct, frozen=True, forbid_unknown_fields=True):
    Value: int = 0
    Flag: bool = False


class WithStrictInner(Struct):
    Enable: bool = False
    Count: int = 0
    Inner: StrictInner = field(default_factory=StrictInner)


class Compact(Struct, omit_defaults=True, dict=True):
    """The shape of a generated group model: a default is not stored"""
    Enable: bool = False
    Count: int = 0
    Name: str = 'default'


class CompactCount5(Struct, omit_defaults=True, dict=True):
    """Compact with a default its users may already hold in the database"""
    Enable: bool = False
    Count: int = 5


class Aliased(Struct, omit_defaults=True, dict=True):
    """A field a model stores under another name than its attribute"""
    Enable: bool = False
    Filter: t.Dict[str, int] = field(default={}, name='stored_filter')


class StoredNested(Struct, omit_defaults=True, dict=True):
    """A model whose only stored entry is a nested struct"""
    Inner: Nested = field(default_factory=Nested)


class Unencodable(Struct):
    """A model whose validated value holds a field msgpack cannot write"""
    Value: t.Any = object()


class TestPlanGroupValidate:
    """The repair algorithm is msgspecerror's, a plan only decides what to store of it"""

    @pytest.mark.parametrize('stored', [
        # Every field at its default
        EMPTY_ROW,
        # A user value the model accepts
        msgpack_encode({'Enable': True}),
        # A key the model does not forbid is not an error for msgspec
        msgpack_encode({'Enable': True, 'Legacy': 1}),
        # The value is a valid row as it is
        msgpack_encode({'Enable': False, 'Count': 0}),
    ])
    def test_clean_row_is_not_written(self, stored):
        """The validation path writes a row only when a reader would reject it"""
        assert plan_group_validate('Main', 'Group', Sample, stored, compact=False) is None

    @pytest.mark.parametrize('stored', [
        # A value the model accepts, plus an entry it dropped from its model
        msgpack_encode({'Enable': True, 'Legacy': 1}),
        # The same value stored differently: an entry restating a default
        msgpack_encode({'Enable': True, 'Count': 0, 'Name': 'default'}),
    ])
    def test_valid_row_stored_the_way_no_writer_writes_it_is_compacted(self, stored):
        """No error, but the bytes differ from what this model writes"""
        plan = plan_group_validate('Main', 'Group', Compact, stored)
        assert plan.errors == ()
        assert plan.new != stored
        # No value a reader sees moves: what was dropped was unreadable or
        # restated a default, so there is nothing for a page to replay
        assert plan.set_events == ()
        # And the rewrite is a fixed point: the row it writes needs no second one
        assert plan_group_validate('Main', 'Group', Compact, plan.new) is None

    def test_row_already_in_the_written_form_is_not_compacted(self):
        stored = msgpack_encode(Sample(Enable=True, Count=7))
        assert plan_group_validate('Main', 'Group', Sample, stored) is None

    @pytest.mark.parametrize('model', [Sample, Compact])
    def test_empty_row_of_a_default_model_is_not_recompacted(self, model):
        """A reset writes the empty map, and it reads as the default row"""
        assert plan_group_validate('Main', 'Group', model, EMPTY_ROW) is None

    def test_the_empty_row_is_answered_without_the_library(self, monkeypatch):
        """An empty row is the terminal form: nothing to validate, nothing to write"""
        def fail(*args, **kwargs):
            raise AssertionError('the empty row must not be validated')

        monkeypatch.setattr(sweep_core, 'load_msgpack_with_default', fail)
        assert plan_group_validate('Main', 'Group', Sample, EMPTY_ROW) is None

    def test_stored_value_equal_to_the_default_is_dropped(self):
        """The entry restates the default, which no writer stores"""
        plan = plan_group_validate('Main', 'Group', CompactCount5, msgpack_encode({'Count': 5}))
        assert plan.errors == ()
        assert plan.new == EMPTY_ROW

    def test_value_that_differs_from_the_default_is_kept(self):
        """A value the user set is not the default, whatever the default was"""
        stored = msgpack_encode({'Count': 0})
        assert plan_group_validate('Main', 'Group', CompactCount5, stored) is None

    @pytest.mark.parametrize('stored, validated, loc', [
        # A wrong type: msgspecerror drops the entry, so the field falls back to
        # its default and every other value of the row survives
        (msgpack_encode({'Enable': 'yes', 'Count': 7, 'Name': 'keep'}),
         Sample(Count=7, Name='keep'),
         ('Enable',)),
        # A broken element of a tuple
        (msgpack_encode({'Items': [1, 'x', 3]}),
         Sample(Items=(1, 3)),
         ('Items', 1)),
        # A broken field of a nested struct, its other field survives
        (msgpack_encode({'Inner': {'Value': 'x', 'Flag': True}}),
         Sample(Inner=Nested(Value=0, Flag=True)),
         ('Inner', 'Value')),
        # A broken value of a dict, the other entry survives, and the key the
        # library resolved is the one that is reported
        (msgpack_encode({'Filter': {'a': 1, 'b': 'x'}}),
         Sample(Filter={'a': 1}),
         ('Filter', 'b')),
    ])
    def test_validated_row_is_the_object_msgspecerror_returned(self, stored, validated, loc):
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert [error.loc for error in plan.errors] == [loc]
        # What is written is the value msgspecerror validated, and it reads back
        # without an error, so the read path takes the fast path from now on
        obj, errors = load_msgpack_with_default(plan.new, Sample)
        assert errors == []
        assert obj == validated

    def test_two_broken_fields_are_both_reported(self):
        stored = msgpack_encode({'Enable': 'yes', 'Count': 'x'})
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert plan.new == msgpack_encode(Sample())
        assert {error.loc for error in plan.errors} == {('Enable',), ('Count',)}

    @pytest.mark.parametrize('stored', [
        GARBAGE,
        b'',
        b'\xc1',
        # Valid msgpack, but the map the model needs is not there
        msgpack_encode(123),
        msgpack_encode([1, 2, 3]),
        # A map whose keys are not strings
        msgpack_encode({1: 'a'}),
    ])
    def test_unreadable_row_is_written_as_the_model_default(self, stored):
        """Nothing in the payload can be read back, so only defaults are left"""
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert plan.errors != ()
        obj, errors = load_msgpack_with_default(plan.new, Sample)
        assert errors == []
        assert obj == Sample()

    def test_row_with_invalid_utf8_keeps_the_values_it_could_read(self):
        """The unicode repair of msgspecerror keeps every other value"""
        stored = b'\x83\xa6Enable\xc3\xa5Count\x05\xa4Name\xa2\xff\xfe'
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert plan.errors != ()
        obj, errors = load_msgpack_with_default(plan.new, Sample)
        assert errors == []
        assert obj == Sample(Enable=True, Count=5, Name='\ufffd\ufffd')

    @pytest.mark.parametrize('stored', [
        # A TEXT value of the blob column, empty or not
        'not a blob',
        '',
        # What a json writer would have stored
        '{"Enable": true}',
    ])
    def test_text_row_is_written_as_the_model_default(self, stored):
        """A value no decoder reads is a root error, so the row is replaced

        The library answers a TEXT payload with the root default, the same way
        it answers bytes that are not msgpack. Writing that answer back is what
        takes the error out of the database: a row left as it is would report
        the same failure on every pass.
        """
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert plan.new == msgpack_encode(Sample())
        assert [error.type.name for error in plan.errors] == ['INPUT_REJECTED']
        assert [error.loc for error in plan.errors] == [()]

    def test_text_row_of_a_required_model_is_not_written(self):
        """There is no default to answer with, so the row has no value to be"""
        plan = plan_group_validate('Main', 'Group', Required, 'not a blob')
        assert plan.new is None
        assert [error.type.name for error in plan.errors] == ['INPUT_REJECTED']

    def test_a_text_row_is_judged_like_bytes_no_decoder_reads(self):
        """The type of a value is judged, not the exception a decoder raises

        Only a bytes-like payload is decoded to read the entries of the old row,
        so the decoder's TypeError never decides this: a TEXT value goes through
        the same root error, and the same write, as bytes that are not msgpack.
        """
        assert TypeError not in sweep_core.DECODE_ERRORS
        text = plan_group_validate('Main', 'Group', Sample, 'not a blob')
        garbage = plan_group_validate('Main', 'Group', Sample, GARBAGE)
        assert text.new == garbage.new == msgpack_encode(Sample())
        # Neither old row held an entry a page was showing, so both report the
        # entries of the written row and nothing else
        assert text.set_events == garbage.set_events
        assert [event.arg for event in text.set_events] == list(msgpack_decode(text.new))

    @pytest.mark.parametrize('stored, reason', [
        # The model needs a field the row cannot give
        (msgpack_encode({'Other': 1}), 'MISSING_FIELD'),
        # The payload is not a row at all
        (GARBAGE, 'MSGPACK_MALFORMED'),
    ])
    def test_row_of_a_required_model_is_not_written(self, stored, reason):
        """msgspecerror answers NODEFAULT, there is no value to store"""
        plan = plan_group_validate('Main', 'Group', Required, stored)
        assert plan.new is None
        # The reason is the library's: the row cannot satisfy the model
        assert reason in [error.type.name for error in plan.errors]

    def test_the_empty_row_of_a_required_model_is_not_validated(self):
        """An empty row is the same setting as no row, and no row is not validated"""
        assert plan_group_validate('Main', 'Group', Required, EMPTY_ROW) is None

    def test_a_validated_row_the_encoder_cannot_write_is_reported(self):
        """A field the encoder has no rule for keeps the row as it is"""
        plan = plan_group_validate('Main', 'Group', Unencodable, GARBAGE)
        assert plan.new is None
        # The reason of the library stays first, the encoder's follows it
        assert plan.errors[0].type.name == 'MSGPACK_MALFORMED'
        assert plan.errors[-1].msg.startswith('the validated row cannot be encoded: ')
        assert 'Encoding objects of type object is unsupported' in plan.errors[-1].msg

    def test_the_library_answering_no_result_without_an_error_writes_nothing(self, monkeypatch):
        """NODEFAULT means there is no value, even without a reported error"""
        monkeypatch.setattr(
            sweep_core, 'load_msgpack_with_default', lambda old, model: (NODEFAULT, []))
        assert plan_group_validate('Main', 'Group', Sample, GARBAGE) is None


class TestWhatTheLibraryAnsweredIsStored:
    """
    A row is stored as the object load_msgpack_with_default() returned.

    Deciding what a broken row is worth is the library's job: it walks the
    error path, drops the entry it cannot keep and re-validates until the model
    accepts the row. This module never computes a second answer, so what the
    tests below assert is the answer of the library, not a policy of the plan.
    """

    def test_converted_field_is_written(self):
        later = NOW + d.timedelta(hours=1)
        stored = msgpack_encode({'Enable': 'yes', 'NextRun': later})
        plan = plan_group_validate('Main', 'Group', Timed, stored)
        assert plan.new == msgpack_encode(Timed(NextRun=later))

    @pytest.mark.parametrize('stored', [
        # Only an unknown field
        msgpack_encode({'Enable': False, 'Legacy': 1}),
        # An unknown field next to a value the row holds
        msgpack_encode({'Enable': True, 'Legacy': 1}),
        # The same two entries in the other order, and next to a broken value:
        # the answer of the library does not depend on either
        msgpack_encode({'Legacy': 1, 'Enable': True}),
        msgpack_encode({'Legacy': 1, 'Enable': 'yes'}),
    ])
    def test_row_of_a_strict_model_keeps_no_unknown_field(self, stored):
        """A key the model forbids is gone from the row it is written to.

        msgspecerror deletes the key it cannot keep and re-validates, so a
        newer version keeps the values of the row around it; an earlier one
        gave up on the whole struct and answered its default object. Either
        answer is a row the model accepts, and the error names the key, which
        is what the plan stores.
        """
        plan = plan_group_validate('Main', 'Group', Strict, stored)
        _, errors = load_msgpack_with_default(plan.new, Strict)
        assert errors == []
        assert 'Legacy' not in msgpack_decode(plan.new)
        # Only the unknown field is reported, the value the row holds next to it
        # is not a second error whatever repair the library chose
        assert plan.errors[0].loc == ('Legacy',)

    @pytest.mark.parametrize('stored', [
        # A strict struct inside a loose one
        msgpack_encode({'Enable': True, 'Count': 5, 'Inner': {'Value': 1, 'Flag': True, 'Legacy': 9}}),
        msgpack_encode({'Inner': {'Value': 1, 'Flag': True, 'Legacy': 9}}),
        msgpack_encode({'Inner': {'Legacy': 9}}),
    ])
    def test_nested_strict_struct_keeps_no_unknown_field(self, stored):
        plan = plan_group_validate('Main', 'Group', WithStrictInner, stored)
        _, errors = load_msgpack_with_default(plan.new, WithStrictInner)
        assert errors == []
        assert 'Legacy' not in msgpack_decode(plan.new)['Inner']
        assert plan.errors[0].loc == ('Inner', 'Legacy')

    def test_broken_leaf_of_a_struct_keeps_its_siblings(self):
        """The library repairs entry by entry when it can, and here it can"""
        stored = msgpack_encode({'Inner': {'Value': 'x', 'Flag': True}})
        plan = plan_group_validate('Main', 'Group', WithStrictInner, stored)
        obj, errors = load_msgpack_with_default(plan.new, WithStrictInner)
        assert errors == []
        assert obj == WithStrictInner(Inner=StrictInner(Flag=True))


class TestTheLibraryContractThePassReliesOn:
    """
    What the pass needs from the library for a value it cannot read at all.

    Every stored row is handed to load_msgpack_with_default() as it is stored, so
    a payload the decoder refuses has to come back as a verdict, not as an
    exception: a row is judged by the library, and the pass keeps no type rule of
    its own. msgspecerror raised a bare TypeError for a str before 0.23.0.1 and
    answers the root default plus a root INPUT_REJECTED since.
    """

    def test_a_text_payload_is_answered_with_the_root_default(self):
        """A str is a value no msgpack decoder reads, not a caller error"""
        obj, errors = load_msgpack_with_default('not a blob', Sample)
        assert obj == Sample()
        assert len(errors) == 1
        error, = errors
        # The verdict and the root location are what this project reads; the
        # message is msgspec's own refusal of the value
        assert error.type is ErrorType.INPUT_REJECTED
        assert error.loc == ()

    def test_a_text_payload_does_not_raise(self):
        """A caller without a guard of its own still gets an answer"""
        for payload in ('', 'not a blob', '{"Enable": true}'):
            obj, errors = load_msgpack_with_default(payload, Sample)
            assert obj == Sample()
            assert [error.type for error in errors] == [ErrorType.INPUT_REJECTED]


class TestErrorLocations:
    """An event carries the locations msgspecerror reported, untouched"""

    @pytest.mark.parametrize('model, stored, loc', [
        # A field of the row itself
        (Sample, msgpack_encode({'Enable': 'yes'}), ('Enable',)),
        # A field of a nested struct, the whole path is reported
        (Sample, msgpack_encode({'Inner': {'Value': 'x'}}), ('Inner', 'Value')),
        # An element of a sequence
        (Sample, msgpack_encode({'Items': [1, 'x']}), ('Items', 1)),
        # A value of a dict: the text of the error says `$.Filter[...]`, the
        # location names the real key
        (Sample, msgpack_encode({'Filter': {'b': 'x'}}), ('Filter', 'b')),
        # A key the model rejects
        (Strict, msgpack_encode({'Enable': False, 'Legacy': 1}), ('Legacy',)),
    ])
    def test_error_loc_is_the_one_the_library_reported(self, model, stored, loc):
        plan = plan_group_validate('Main', 'Group', model, stored)
        assert [error.loc for error in plan.errors] == [loc]

    @pytest.mark.parametrize('stored, loc', [
        # The payload itself is broken, there is no entry to point at
        (b'\xc1', ()),
        # An entry the library could not name, because its key is not a str: the
        # location keeps the placeholder instead of inventing a name
        (msgpack_encode({1: 'a'}), ('...key',)),
    ])
    def test_row_without_a_named_entry(self, stored, loc):
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        assert [error.loc for error in plan.errors] == [loc]

    def test_the_load_path_collects_no_value(self):
        """The event describes a row; the offending value is user data"""
        stored = msgpack_encode({'Filter': {'a': 1, 'b': 'x'}})
        plan = plan_group_validate('Main', 'Group', Sample, stored)
        error, = plan.errors
        assert error.loc == ('Filter', 'b')
        # msgspecerror only collects the value while walking a row for its own
        # caller; the validation path never asks for that walk
        assert error.error_value_resolved is False


class TestRowPrimitives(SweepTestBase):
    """The sql of a row compares the bytes it read, never just the key"""

    def test_read_value_of_an_existing_row(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': True}))
        with self.table().immediate_transaction() as c:
            assert read_value(c, 'Main', 'Group') == msgpack_encode({'Enable': True})
            assert read_value(c, 'Main', 'NoSuchGroup') is None

    def test_write_value_of_the_bytes_it_read(self):
        self.put('Main', 'Group', GARBAGE)
        with self.table().immediate_transaction() as c:
            value = read_value(c, 'Main', 'Group')
            assert write_value(c, 'Main', 'Group', value, EMPTY_ROW) is True
        assert self.get('Main', 'Group') == EMPTY_ROW

    def test_write_value_of_stale_bytes_matches_nothing(self):
        """A value somebody else wrote is never overwritten blindly"""
        self.put('Main', 'Group', msgpack_encode({'Enable': False}))
        stale = msgpack_encode({'Enable': True})
        with self.table().immediate_transaction() as c:
            assert write_value(c, 'Main', 'Group', stale, EMPTY_ROW) is False
        assert self.get('Main', 'Group') == msgpack_encode({'Enable': False})

    def test_write_value_of_a_missing_row_matches_nothing(self):
        with self.table().immediate_transaction() as c:
            assert write_value(c, 'Main', 'Group', GARBAGE, EMPTY_ROW) is False
        assert self.get('Main', 'Group') is None

    def test_delete_value_of_the_row_under_the_lock(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': True}))
        with self.table().immediate_transaction() as c:
            assert read_value(c, 'Main', 'Group') is not None
            assert delete_value(c, 'Main', 'Group') is True
        assert self.get('Main', 'Group') is None

    def test_delete_value_of_a_missing_row_matches_nothing(self):
        with self.table().immediate_transaction() as c:
            assert delete_value(c, 'Main', 'Group') is False

    def test_delete_value_ignores_the_value(self):
        """The key is the identity of a row: a leftover is deleted as it is"""
        self.put('Main', 'Gone', msgpack_encode({'Enable': False}))
        with self.table().immediate_transaction() as c:
            assert delete_value(c, 'Main', 'Gone') is True
        assert self.get('Main', 'Gone') is None


class PassTestBase(SweepTestBase):
    """One pass over a config that declares a single group"""

    def mod(self, model=Sample):
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        return StubMod(index, models={('model.py', 'Group'): model})

    def run_pass(self, model=Sample, clean=False, compact=False):
        """A pass of the sweep path: a test that wants compaction asks for it"""
        return ConfigSweep(self.mod(model), CONFIG_NAME, clean=clean, compact=compact).run()

    def set_events(self, passed):
        """Every edit the pass produced, taken off the events that carry them"""
        return [edit for event in passed.events for edit in event.set_events]

    def prepared(self, model=Sample, compact=False):
        """A pass that has scanned but not settled: a test can write between the two"""
        sweep = ConfigSweep(self.mod(model), CONFIG_NAME, clean=False, compact=compact)
        sweep.prepare()
        return sweep


class TestSettle(PassTestBase):
    """The write phase: one transaction that re-reads and re-plans every row"""

    def test_row_unchanged_since_the_scan_is_written(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        report = self.run_pass()
        assert (report.scanned, report.checked) == (1, 1)
        assert (report.validated, report.skipped, report.failed, report.replanned) == (1, 0, 0, 0)
        assert self.get('Main', 'Group') == msgpack_encode(Sample())
        assert [(event.task, event.group, event.new) for event in report.events] == [
            ('Main', 'Group', msgpack_encode(Sample()))]

    def test_an_entry_the_library_dropped_is_not_an_edit(self):
        """The page already showed the default the row now falls back to"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes', 'Count': 7}))
        report = self.run_pass(model=Compact)
        # Enable was unreadable, so no reader ever had a value for it beyond the
        # default: the row now stores what they already saw
        assert self.set_events(report) == []
        assert self.get('Main', 'Group') == msgpack_encode(Compact(Count=7))

    def test_the_arg_the_library_rebuilt_is_reported(self):
        """A nested struct the model rejects is written back without the entry"""
        self.put('Main', 'Group', msgpack_encode({
            'Enable': True, 'Count': 5, 'Inner': {'Value': 1, 'Flag': True, 'Legacy': 9}}))
        # A nested entry the model does not declare is a compaction, so the row
        # is only planned by a caller that asked for one
        report = self.run_pass(model=WithStrictInner, compact=True)
        stored = msgpack_decode(self.get('Main', 'Group'))
        # the row written holds no key the model forbids, whatever the library kept
        assert 'Legacy' not in stored['Inner']
        # The entry the row holds changed, so it is reported with the value the
        # row now has
        assert [(event.arg, event.value) for event in self.set_events(report)] == [
            ('Inner', {'Value': 1, 'Flag': True}),
        ]

    def test_set_event_carries_the_value_the_row_holds(self):
        """A nested arg is reported as the map a row stores, not as an object"""
        self.put('Main', 'Group', msgpack_encode({'Inner': {'Value': 'x', 'Flag': True}}))
        report = self.run_pass(model=StoredNested)
        event, = self.set_events(report)
        assert event.arg == 'Inner'
        # The value is exactly the entry the written row holds
        assert event.value == {'Value': 0, 'Flag': True}
        assert msgpack_decode(self.get('Main', 'Group')) == {'Inner': event.value}

    def test_row_changed_to_a_valid_value_needs_no_write(self):
        """Somebody wrote the row between the scan and the lock, and it is fine now"""
        self.put('Main', 'Group', GARBAGE)
        sweep = self.prepared()
        self.put('Main', 'Group', msgpack_encode({'Enable': True}))
        report = sweep.run()
        assert (report.validated, report.skipped, report.failed, report.replanned) == (0, 1, 0, 1)
        assert self.get('Main', 'Group') == msgpack_encode({'Enable': True})
        # Nothing to do is a count, not a fact: no event, no line
        assert report.events == []
        assert self.set_events(report) == []

    def test_row_changed_to_another_broken_value_is_validated_in_place(self):
        """The lock is never released between the read and the write"""
        self.put('Main', 'Group', GARBAGE)
        sweep = self.prepared(model=Compact)
        # A different broken value: the plan of the scan was made from the
        # unreadable row, the value read under the lock keeps its Count
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes', 'Count': 7}))
        report = sweep.run()
        assert (report.validated, report.skipped, report.failed, report.replanned) == (1, 0, 0, 1)
        validated = msgpack_encode(Compact(Count=7))
        assert self.get('Main', 'Group') == validated
        assert [(event.task, event.group, event.new) for event in report.events] == [
            ('Main', 'Group', validated)]
        # The events describe the value that really landed, not the one the scan
        # planned: the entry the library dropped is not an edit, nothing else is
        assert self.set_events(report) == []

    def test_row_changed_to_a_text_value_is_validated(self):
        """A TEXT value found under the lock is replaced like any root error"""
        self.put('Main', 'Group', GARBAGE)
        sweep = self.prepared()
        # Someone stores a TEXT value between the scan and the lock: no model can
        # be applied to it, and the library answers the root default for it, so
        # the plan of the lock writes the default row over it
        self.put('Main', 'Group', 'not a blob')

        report = sweep.run()

        assert (report.failed, report.validated, report.skipped, report.replanned) == (0, 1, 0, 1)
        event, = report.events
        assert event.new == msgpack_encode(Sample())
        assert [error.type.name for error in event.errors] == ['INPUT_REJECTED']
        assert self.get('Main', 'Group') == msgpack_encode(Sample())

    def test_row_deleted_since_the_scan_needs_no_write(self):
        self.put('Main', 'Group', GARBAGE)
        sweep = self.prepared()
        self.table().delete(task='Main', group='Group')
        report = sweep.run()
        assert (report.validated, report.skipped, report.failed, report.replanned) == (0, 1, 0, 0)
        assert report.events == []
        assert self.get('Main', 'Group') is None

    def test_one_transaction_for_the_whole_pass(self):
        """Read, re-validate and write under one BEGIN IMMEDIATE, never two"""
        self.put('Main', 'Group', GARBAGE)
        self.put('Main', 'Other', GARBAGE)
        index = {'Main': StubTaskRef({
            'Group': StubGroupRef('Main'),
            'Other': StubGroupRef('Main', cls='Other')})}
        mod = StubMod(index, models={
            ('model.py', 'Group'): Sample, ('model.py', 'Other'): Sample})
        statements, conn = self.start_trace()
        try:
            report = ConfigSweep(mod, CONFIG_NAME, clean=False).run()
        finally:
            conn.set_trace_callback(None)
        assert report.validated == 2
        # The scan is one plain SELECT before the lock, then the whole pass
        assert statements[0].startswith('SELECT ')
        assert statements[1:] == [
            'BEGIN IMMEDIATE;',
            'SELECT "value" FROM "config" WHERE "task"=\'Main\' AND "group"=\'Group\'',
            'UPDATE "config" SET "value"=x\'' + msgpack_encode(Sample()).hex() + '\' WHERE "task"=\'Main\' '
            f'AND "group"=\'Group\' AND "value"=x\'{GARBAGE.hex()}\'',
            'SELECT "value" FROM "config" WHERE "task"=\'Main\' AND "group"=\'Other\'',
            'UPDATE "config" SET "value"=x\'' + msgpack_encode(Sample()).hex() + '\' WHERE "task"=\'Main\' '
            f'AND "group"=\'Other\' AND "value"=x\'{GARBAGE.hex()}\'',
            'COMMIT',
        ]

    def test_a_row_that_cannot_be_validated_takes_no_lock(self):
        """The scan of a row that cannot be validated is reported, not forced"""
        self.put('Main', 'Group', GARBAGE)
        statements, conn = self.start_trace()
        try:
            report = self.run_pass(model=Required)
        finally:
            conn.set_trace_callback(None)
        assert (report.validated, report.skipped, report.failed) == (0, 0, 1)
        # The library's reason for giving up, untouched
        assert report.events[0].errors != ()
        assert self.get('Main', 'Group') == GARBAGE
        assert not any(statement.startswith('BEGIN') for statement in statements)

    def test_a_row_that_cannot_be_encoded_does_not_stop_the_pass(self):
        """A value the encoder has no rule for is a failure of that row only"""
        self.put('Main', 'Group', GARBAGE)
        self.put('Main', 'Other', GARBAGE)
        index = {'Main': StubTaskRef({
            'Group': StubGroupRef('Main'),
            'Other': StubGroupRef('Main', cls='Other')})}
        mod = StubMod(index, models={
            ('model.py', 'Group'): Unencodable, ('model.py', 'Other'): Sample})

        report = ConfigSweep(mod, CONFIG_NAME, clean=False).run()

        assert (report.scanned, report.checked, report.failed, report.validated) == (2, 2, 1, 1)
        failed, = [event for event in report.events if event.new is None]
        assert (failed.group, failed.new) == ('Group', None)
        assert failed.error_text().startswith('MessagePack data is malformed')
        assert 'cannot be encoded' in failed.error_text()
        # The unwritable row keeps its bytes, the row next to it is validated
        assert self.get('Main', 'Group') == GARBAGE
        assert self.get('Main', 'Other') == msgpack_encode(Sample())

    def test_a_row_the_lock_cannot_plan_is_a_failure(self, monkeypatch):
        """The row changed into bytes the model has no value for at all"""
        self.put('Main', 'Group', GARBAGE)
        sweep = self.prepared()
        plan, = sweep.plans
        # The plan of the scan cannot be applied: the row holds other bytes now
        # and the plan built from them has nothing to write
        self.put('Main', 'Group', b'\xc1')
        unwritable = replace(plan, new=None, set_events=())
        real_plan = sweep_core.plan_group_validate

        def plan_or_none(task, group, model, old, compact=True):
            if old == b'\xc1':
                return unwritable
            return real_plan(task, group, model, old, compact=compact)

        monkeypatch.setattr(sweep_core, 'plan_group_validate', plan_or_none)

        report = sweep.run()

        assert (report.failed, report.skipped, report.replanned, report.validated) == (1, 0, 1, 0)
        assert self.get('Main', 'Group') == b'\xc1'
        event, = report.events
        assert event.new is None
        assert event.errors == plan.errors
        # The row never asked for a write, so the transaction is not its reason
        assert 'rolled back' not in event.error_text()

    def test_a_text_value_is_validated_next_to_the_other_rows(self):
        """A TEXT row becomes the default row, and the pass goes on

        The value left in the column is one no reader could use, so replacing it
        is the only thing that takes the warning out of the database.
        """
        self.put('Main', 'Group', 'not a blob')
        self.put('Main', 'Other', GARBAGE)
        index = {'Main': StubTaskRef({
            'Group': StubGroupRef('Main'),
            'Other': StubGroupRef('Main', cls='Other')})}
        mod = StubMod(index, models={
            ('model.py', 'Group'): Sample, ('model.py', 'Other'): Sample})

        report = ConfigSweep(mod, CONFIG_NAME, clean=False).run()

        assert (report.scanned, report.checked, report.failed, report.validated) == (2, 2, 0, 2)
        assert self.get('Main', 'Group') == msgpack_encode(Sample())
        assert self.get('Main', 'Other') == msgpack_encode(Sample())
        # Both rows are validated, one event each
        assert [(event.group, event.new) for event in report.events] == [
            ('Group', msgpack_encode(Sample())), ('Other', msgpack_encode(Sample()))]


class TestPassIsTheResult(PassTestBase):
    """The pass holds its own outcome; a result is the same state as a wire type"""

    def test_run_returns_the_pass_that_was_run(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME, clean=False)
        assert sweep.run() is sweep
        assert (sweep.scanned, sweep.checked, sweep.validated) == (1, 1, 1)

    def test_a_second_run_counts_nothing_and_writes_nothing(self):
        """A pass runs once: its first run already settled every row"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME, clean=False).run()
        assert (sweep.scanned, sweep.checked, sweep.validated) == (1, 1, 1)
        events = list(sweep.events)

        statements, conn = self.start_trace()
        try:
            assert sweep.run() is sweep
        finally:
            conn.set_trace_callback(None)

        # The prepared pass has no plan left, so the second run writes nothing
        assert (sweep.scanned, sweep.checked, sweep.validated) == (1, 1, 1)
        assert sweep.events == events
        assert statements == []

    def test_the_result_is_a_snapshot_of_the_pass(self):
        """One source of truth: a result only carries what the pass accumulated"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes', 'Count': 7}))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME).run()

        result = ConfigSweepResult.from_pass(CONFIG_NAME, sweep)

        assert (result.scanned, result.checked) == (sweep.scanned, sweep.checked)
        assert (result.validated, result.removed) == (sweep.validated, sweep.removed)
        assert (result.skipped, result.replanned, result.failed) == (
            sweep.skipped, sweep.replanned, sweep.failed)
        # The events of a result are the same rows, without what only the writer
        # needs: the model and the bytes a plan was made from. The bytes to write
        # stay, since they are how a written row is told from a failed one
        assert len(result.events) == len(sweep.events)
        for reported, event in zip(result.events, sweep.events):
            assert (reported.task, reported.group, reported.new) == (
                event.task, event.group, event.new)
            assert reported.errors == event.errors
            assert reported.set_events == event.set_events
            assert (reported.model, reported.old) == (None, None)
        # What the pass keeps accumulating after this call is not the result's
        sweep.events.clear()
        assert len(result.events) == 2

    def test_the_scan_state_is_dropped_after_the_transaction(self):
        """The plans are the input of the transaction, not an outcome of the pass"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME).run()

        assert (sweep.plans, sweep.orphans) == ([], [])
        # What the pass did stays on it
        assert (sweep.validated, sweep.removed) == (1, 1)
        assert [event.group for event in sweep.events] == ['Group', 'Gone']


class TestCompaction(PassTestBase):
    """A valid row stored the way no writer writes it today"""

    def test_deleted_arg_is_dropped(self):
        """The model no longer declares the entry, and no reader can see it"""
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Legacy': 9}))
        report = self.run_pass(model=Compact, compact=True)
        assert (report.validated, report.compacted) == (0, 1)
        assert self.get('Main', 'Group') == msgpack_encode(Compact(Enable=True))
        event, = report.events
        assert event.errors == ()
        assert event.removed is False
        # The effective value of every arg is the same, so a page has nothing
        # to replay
        assert event.set_events == ()
        assert self.set_events(report) == []

    def test_stored_value_equal_to_the_default_is_dropped(self):
        """The entry restates the default, so it is not part of the row"""
        self.put('Main', 'Group', msgpack_encode({'Count': 5}))
        report = self.run_pass(model=CompactCount5, compact=True)
        assert (report.validated, report.compacted) == (0, 1)
        assert self.get('Main', 'Group') == EMPTY_ROW
        # The reader got 5 before and gets 5 from the model now: nothing moved
        assert self.set_events(report) == []

    def test_compaction_is_off_by_default(self):
        """A caller that only validates never pays for the rewrite"""
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Legacy': 9}))
        statements, conn = self.start_trace()
        try:
            report = self.run_pass(model=Compact)
        finally:
            conn.set_trace_callback(None)
        assert (report.validated, report.compacted) == (0, 0)
        assert self.get('Main', 'Group') == msgpack_encode({'Enable': True, 'Legacy': 9})
        assert not any(statement.startswith('BEGIN') for statement in statements)

    def test_second_pass_writes_nothing(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Legacy': 9}))
        first = self.run_pass(model=Compact, compact=True)
        assert first.compacted == 1
        second = self.run_pass(model=Compact, compact=True)
        assert (second.compacted, second.validated, second.events) == (0, 0, [])

    def test_arg_is_named_the_way_the_row_stores_it(self):
        """A field stored under another name is reported under that name"""
        self.put('Main', 'Group', msgpack_encode({'stored_filter': {'a': 1, 'b': 'x'}}))
        report = self.run_pass(model=Aliased)
        stored = msgpack_decode(self.get('Main', 'Group'))
        assert stored == {'stored_filter': {'a': 1}}
        assert [(event.arg, event.value) for event in self.set_events(report)] == [
            ('stored_filter', {'a': 1}),
        ]

    def test_compaction_is_logged_as_info(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Legacy': 9}))
        with logger.mock_capture_writer() as capture:
            report = ConfigSweep(self.mod(model=Compact), CONFIG_NAME, clean=False).run()
            for event in report.events:
                event.log(CONFIG_NAME)
        assert report.compacted == 1
        assert capture.concat() == """\
INFO | Config data compacted at ":memory:" Main.Group
"""


class TestUnknownFieldIsACompaction(PassTestBase):
    """
    An arg the model does not declare is dropped, not validated.

    Only a strict model reports such an arg, and reporting it is what makes the
    row visible to a pass. Every reader answered that arg from the model default
    before the write and does so after it, so the row is counted and logged as a
    compaction: nothing a user could act on happened to it.
    """

    def test_the_plan_drops_the_arg(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Mod': 9}))
        plan = plan_group_validate(
            'Main', 'Group', Strict, self.get('Main', 'Group'), compact=True)
        assert msgpack_decode(plan.new) == {'Enable': True}
        assert plan.is_validation is False
        assert [error.loc for error in plan.errors] == [('Mod',)]

    def test_the_pass_counts_it_as_a_compaction(self):
        """`validated` is the count a user reads: an unknown arg is not part of it"""
        self.put('Main', 'Group', msgpack_encode({'Enable': True, 'Mod': 9}))
        with logger.mock_capture_writer() as capture:
            report = self.run_pass(model=Strict, compact=True)
            for event in report.events:
                event.log(CONFIG_NAME)
        assert (report.validated, report.compacted) == (0, 1)
        assert self.get('Main', 'Group') == msgpack_encode({'Enable': True})
        assert capture.concat() == """\
INFO | Config data compacted at ":memory:" Main.Group: Object contains unknown field `Mod`
"""

    def test_a_caller_that_only_validates_leaves_it_alone(self):
        """Compaction off means a row no reader rejects is not written"""
        stored = msgpack_encode({'Enable': True, 'Mod': 9})
        self.put('Main', 'Group', stored)
        statements, conn = self.start_trace()
        try:
            report = self.run_pass(model=Strict)
        finally:
            conn.set_trace_callback(None)
        assert (report.validated, report.compacted, report.events) == (0, 0, [])
        assert self.get('Main', 'Group') == stored
        assert not any(
            statement.startswith(('BEGIN', 'UPDATE')) for statement in statements)

    def test_an_unknown_arg_next_to_a_rejected_value_is_a_validation(self):
        """One value the model refused makes the whole row a warning, and the
        line names every reason the row carries"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes', 'Mod': 9}))
        with logger.mock_capture_writer() as capture:
            report = self.run_pass(model=Strict)
            for event in report.events:
                event.log(CONFIG_NAME)
        assert (report.validated, report.compacted) == (1, 0)
        event, = report.events
        assert event.is_validation is True
        assert [error.type.name for error in event.errors] == ['TYPE_MISMATCH', 'UNKNOWN_FIELD']
        assert capture.concat() == """\
WARNING | Config data validated at ":memory:" Main.Group: Expected `bool`, got `str` - at `$.Enable`; Object contains unknown field `Mod`
"""
        # The row is written without the arg the model does not declare
        assert self.get('Main', 'Group') == msgpack_encode({'Enable': False})

    def test_a_nested_unknown_arg_is_a_compaction_too(self):
        self.put('Main', 'Group', msgpack_encode({
            'Enable': True, 'Count': 5, 'Inner': {'Value': 1, 'Flag': True, 'Legacy': 9}}))
        plan = plan_group_validate(
            'Main', 'Group', WithStrictInner, self.get('Main', 'Group'))
        assert plan.is_validation is False
        assert [error.loc for error in plan.errors] == [('Inner', 'Legacy')]

    def test_a_loose_model_answers_the_same_row_without_an_error(self):
        """The classification does not depend on the model reporting the arg"""
        self.put('Main', 'Group', msgpack_encode({'Mod': 9}))
        plan = plan_group_validate('Main', 'Group', Sample, self.get('Main', 'Group'))
        assert plan.errors == ()
        assert plan.is_validation is False


class TestSnapshot(PassTestBase):
    """
    A caller that already read the table hands its rows over.

    The worker holds the whole config in memory when it starts a task; asking it
    to let the pass query the table again would read the same bytes twice.
    """

    def snapshot(self):
        return {(row.task, row.group): row.value for row in self.table().select()}

    def test_snapshot_is_planned_without_reading_the_table(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        rows = self.snapshot()
        statements, conn = self.start_trace()
        try:
            report = ConfigSweep(self.mod(), CONFIG_NAME, clean=False).run(rows)
        finally:
            conn.set_trace_callback(None)
        assert (report.scanned, report.checked, report.validated) == (1, 1, 1)
        assert statements == [
            'BEGIN IMMEDIATE;',
            'SELECT "value" FROM "config" WHERE "task"=\'Main\' AND "group"=\'Group\'',
            'UPDATE "config" SET "value"=x\'' + msgpack_encode(Sample()).hex() + '\' WHERE "task"=\'Main\' '
            f'AND "group"=\'Group\' AND "value"=x\'{msgpack_encode({"Enable": "yes"}).hex()}\'',
            'COMMIT',
        ]

    def test_a_snapshot_is_never_cleaned(self):
        """Telling a leftover from a live row is the job of a scan, not of a snapshot"""
        self.put('Main', 'Group', msgpack_encode(Sample()))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        report = ConfigSweep(self.mod(), CONFIG_NAME).run(self.snapshot())
        assert (report.scanned, report.removed) == (2, 0)
        assert self.get('Main', 'Gone') == msgpack_encode({'Enable': True})


class TestCleanupWithValidations(SweepTestBase):
    """A scan validates the declared rows and deletes the leftovers in one lock"""

    def mod(self):
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        return StubMod(index, models={('model.py', 'Group'): Sample})

    def test_leftover_is_removed_next_to_the_validated_row(self):
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True, 'Count': 2}))

        report = ConfigSweep(self.mod(), CONFIG_NAME).run()

        assert (report.scanned, report.checked) == (2, 1)
        assert (report.validated, report.removed, report.failed, report.skipped) == (1, 1, 0, 0)
        assert self.get('Main', 'Gone') is None
        assert self.get('Main', 'Group') == msgpack_encode(Sample())
        removed, = [event for event in report.events if event.removed]
        assert (removed.task, removed.group) == ('Main', 'Gone')
        # A removed row changes no setting a reader can reach: the group is gone
        assert removed.set_events == ()

    def test_one_transaction_for_validations_and_cleanup(self):
        """A reader never sees the validations without the cleanup, or the reverse"""
        self.put('Main', 'Group', msgpack_encode({'Enable': 'yes'}))
        self.put('Main', 'Gone1', msgpack_encode({'Enable': True}))
        self.put('Main', 'Gone2', msgpack_encode({'Enable': True}))
        statements, conn = self.start_trace()
        try:
            report = ConfigSweep(self.mod(), CONFIG_NAME).run()
        finally:
            conn.set_trace_callback(None)
        assert (report.validated, report.removed) == (1, 2)
        assert statements.count('BEGIN IMMEDIATE;') == 1
        assert statements.count('COMMIT') == 1

    def test_a_failed_write_rolls_the_cleanup_back_too(self, monkeypatch):
        """Validations and deletions are one transaction: neither survives a failure"""
        self.put('Main', 'Group', GARBAGE)
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        monkeypatch.setattr(sweep_core, 'write_value', lambda *args: False)

        report = ConfigSweep(self.mod(), CONFIG_NAME).run()

        assert (report.validated, report.removed, report.failed) == (0, 0, 2)
        # Every row that did not land carries the reason the transaction gave up
        assert report.events and all(event.errors for event in report.events)
        assert all('did not hold the bytes' in event.errors[-1].msg for event in report.events)
        # Nothing committed, so nothing is claimed to have been written
        assert not any(event.set_events for event in report.events)
        assert self.get('Main', 'Group') == GARBAGE
        assert self.get('Main', 'Gone') == msgpack_encode({'Enable': True})

    def test_leftover_changed_since_the_scan_is_still_deleted(self):
        """A leftover is unreachable because of its key, not because of its value"""
        self.put('Main', 'Group', msgpack_encode(Sample()))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True, 'Count': 2}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME)
        sweep.prepare()
        # Somebody wrote the row again after the scan: a key no task declares,
        # so nothing can read the new value either
        self.put('Main', 'Gone', msgpack_encode({'Enable': False}))

        report = sweep.run()

        assert (report.removed, report.skipped, report.failed) == (1, 0, 0)
        assert self.get('Main', 'Gone') is None
        removed, = report.events
        assert (removed.task, removed.group) == ('Main', 'Gone')
        assert removed.removed is True

    def test_a_key_declared_with_two_models_is_not_deleted(self):
        """It cannot be validated with either model, but a reader still uses it"""
        index = {
            'Main': StubTaskRef({'Shared': StubGroupRef('Main', cls='Group')}),
            'Alas': StubTaskRef({'Shared': StubGroupRef('Main', cls='Other')}),
        }
        mod = StubMod(index, models={
            ('model.py', 'Group'): Sample, ('model.py', 'Other'): Compact})
        value = msgpack_encode({'Enable': True})
        self.put('Main', 'Shared', value)
        with logger.mock_capture_writer() as capture:
            report = ConfigSweep(mod, CONFIG_NAME).run()
        assert (report.checked, report.failed, report.removed) == (0, 1, 0)
        assert self.get('Main', 'Shared') == value
        assert 'DataInconsistent' in capture.concat()
        failed, = report.events
        assert (failed.task, failed.group, failed.new) == ('Main', 'Shared', None)
        assert failed.error_text() == 'DataInconsistent: the row is declared with different models'

    def test_a_row_whose_model_cannot_be_loaded_is_a_failure_not_a_leftover(self):
        """The key is declared, so the row is kept: the index is what is wrong"""
        mod = StubMod({'Main': StubTaskRef({'Group': StubGroupRef('Main')})})
        value = msgpack_encode(Sample())
        self.put('Main', 'Group', value)

        report = ConfigSweep(mod, CONFIG_NAME).run()

        assert (report.checked, report.failed, report.removed) == (0, 1, 0)
        assert self.get('Main', 'Group') == value
        failed, = report.events
        assert (failed.task, failed.group, failed.removed) == ('Main', 'Group', False)
        assert failed.error_text() == 'DataInconsistent: no model for group "Group" in "model.py"'

    def test_a_mod_without_a_task_sweeps_what_it_declares(self):
        """_global_bind alone is a mod without a task, not a broken index"""
        mod = StubMod(
            {'_global_bind': StubTaskRef({'Group': StubGroupRef('Main')})},
            models={('model.py', 'Group'): Sample})
        value = msgpack_encode(Sample())
        self.put('Main', 'Group', value)
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))

        report = ConfigSweep(mod, CONFIG_NAME).run()

        assert (report.checked, report.failed) == (1, 0)
        assert self.get('Main', 'Group') == value
        # The row no ref names is a leftover like any other
        assert report.removed == 1
        assert self.get('Main', 'Gone') is None

    def test_a_mod_that_declares_no_row_touches_nothing(self):
        """With no ref, every row would look like a leftover: nothing is written"""
        value = msgpack_encode(Sample())
        self.put('Main', 'Group', value)

        report = ConfigSweep(StubMod({}), CONFIG_NAME).run()

        assert (report.scanned, report.checked, report.failed) == (1, 0, 0)
        assert (report.removed, report.validated, report.events) == (0, 0, [])
        assert self.get('Main', 'Group') == value

    def test_one_walk_classifies_every_row_of_the_table(self):
        """Each stored row lands in exactly one branch of the scan"""
        index = {
            'Main': StubTaskRef({
                'Group': StubGroupRef('Main'),
                'Reset': StubGroupRef('Main', cls='Reset'),
                'Missing': StubGroupRef('Main', cls='Missing'),
                'Shared': StubGroupRef('Main', cls='One'),
            }),
            'Alas': StubTaskRef({'Shared': StubGroupRef('Main', cls='Two')}),
        }
        mod = StubMod(index, models={('model.py', 'Group'): Sample})
        self.put('Main', 'Group', msgpack_encode(Sample()))
        self.put('Main', 'Reset', EMPTY_ROW)
        self.put('Main', 'Missing', GARBAGE)
        self.put('Main', 'Shared', msgpack_encode({'Enable': True}))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))

        with logger.mock_capture_writer():
            report = ConfigSweep(mod, CONFIG_NAME).run()

        # Accepted: the valid row and the reset row. Failed: the group without
        # a model and the key declared with two. Removed: the undeclared key
        assert (report.scanned, report.checked) == (5, 2)
        assert (report.failed, report.removed) == (2, 1)
        assert [(event.group, event.removed) for event in report.events] == [
            ('Missing', False), ('Shared', False), ('Gone', True)]
        assert self.get('Main', 'Gone') is None
        # A declared row stays where it is, whatever the index could make of it
        assert self.get('Main', 'Missing') == GARBAGE
        assert self.get('Main', 'Shared') == msgpack_encode({'Enable': True})

    def test_leftover_already_deleted_is_counted_once(self):
        self.put('Main', 'Group', msgpack_encode(Sample()))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        sweep = ConfigSweep(self.mod(), CONFIG_NAME)
        sweep.prepare()
        self.table().delete(task='Main', group='Gone')

        report = sweep.run()

        assert (report.removed, report.skipped, report.failed) == (0, 1, 0)
        # Nothing was deleted, so there is nothing to report: the row was already
        # gone when the lock was taken
        assert report.events == []

    def test_clean_disabled_keeps_leftovers(self):
        self.put('Main', 'Group', msgpack_encode(Sample()))
        self.put('Main', 'Gone', msgpack_encode({'Enable': True}))
        with logger.mock_capture_writer():
            report = ConfigSweep(self.mod(), CONFIG_NAME, clean=False).run()
        assert (report.scanned, report.removed) == (2, 0)
        assert self.get('Main', 'Gone') == msgpack_encode({'Enable': True})

    def test_a_clean_config_takes_no_lock(self):
        self.put('Main', 'Group', msgpack_encode(Sample()))
        statements, conn = self.start_trace()
        try:
            report = ConfigSweep(self.mod(), CONFIG_NAME).run()
        finally:
            conn.set_trace_callback(None)
        assert (report.validated, report.removed, report.events) == (0, 0, [])
        assert statements.count('BEGIN IMMEDIATE;') == 0

    def test_index_without_a_task_keeps_its_global_rows(self):
        """A mod without a task still declares the rows of _global_bind"""
        mod = StubMod({'_global_bind': StubTaskRef({'Shared': StubGroupRef('_global_bind')})})
        self.put('_global_bind', 'Shared', msgpack_encode({'Enable': True}))
        self.put('Main', 'Scheduler', msgpack_encode({'Enable': True}))
        with logger.mock_capture_writer():
            report = ConfigSweep(mod, CONFIG_NAME).run()
        # The declared row has no model the stub can load, so it is a failure;
        # the row no ref names is a leftover
        assert (report.checked, report.failed, report.removed) == (0, 1, 1)
        assert self.get('_global_bind', 'Shared') == msgpack_encode({'Enable': True})
        assert self.get('Main', 'Scheduler') is None


class TestRollback(SweepTestBase):
    """A transaction that rolled back reports what the lock found, not a guess"""

    def mod(self, *groups):
        """A mod that declares the named groups, all validated with the same model"""
        index = {'Main': StubTaskRef({group: StubGroupRef('Main', cls=group) for group in groups})}
        return StubMod(index, models={('model.py', group): Sample for group in groups})

    def test_a_row_the_lock_found_gone_is_a_skip_on_rollback(self, monkeypatch):
        """The row that broke the transaction is its only failure: a row already
        gone was never part of it, so nothing the transaction says applies"""
        self.put('Main', 'A', GARBAGE)
        self.put('Main', 'B', GARBAGE)
        sweep = ConfigSweep(self.mod('A', 'B'), CONFIG_NAME)
        sweep.prepare()
        # The lock will find A gone, and B is the row that cannot be written
        self.table().delete(task='Main', group='A')
        monkeypatch.setattr(sweep_core, 'write_value', lambda *args: False)

        report = sweep.run()

        assert (report.failed, report.skipped, report.validated) == (1, 1, 0)
        assert [(event.task, event.group) for event in report.events] == [('Main', 'B')]
        event, = report.events
        assert event.new is None
        assert event.set_events == ()
        # The reason is the transaction's, and it broke on the row that says so
        assert event.errors[-1].msg == (
            'the transaction rolled back: '
            'Row Main.B did not hold the bytes read in the same transaction')
        assert self.get('Main', 'A') is None
        assert self.get('Main', 'B') == GARBAGE

    def test_every_row_that_owed_a_write_is_a_failure_on_rollback(self, monkeypatch):
        """A write the transaction held went away with it, and the write a row
        never got to make is still owed to the config"""
        for group in ('A', 'B', 'C'):
            self.put('Main', group, GARBAGE)
        # A is written inside the transaction, B is refused, C is never reached
        monkeypatch.setattr(
            sweep_core, 'write_value',
            lambda cursor, task, group, old, new: group != 'B')

        report = ConfigSweep(self.mod('A', 'B', 'C'), CONFIG_NAME).run()

        assert (report.scanned, report.checked) == (3, 3)
        assert (report.failed, report.validated, report.compacted, report.removed) == (3, 0, 0, 0)
        assert [f'{event.task}.{event.group}' for event in report.events] == [
            'Main.A', 'Main.B', 'Main.C']
        # No write landed, so no event claims one
        assert all(event.new is None and event.set_events == () for event in report.events)
        assert [self.get('Main', group) for group in ('A', 'B', 'C')] == [GARBAGE] * 3
        # A row the transaction never reached names the reason it is not
        # validated: that it was part of a transaction that rolled back, not the
        # error the scan found on it and never repeated
        assert report.events[-1].format_line(CONFIG_NAME) == (
            'Config data validation failed at ":memory:" Main.C: '
            'MessagePack data is malformed: trailing characters (byte 1); '
            'the transaction rolled back: Row Main.B did not hold the bytes read in the same transaction')

    def test_a_leftover_the_lock_found_gone_is_a_skip_on_rollback(self, monkeypatch):
        """The deletions the transaction did reach keep the outcome it gave them"""
        for group in ('Gone1', 'Gone2'):
            self.put('Main', group, msgpack_encode({'Enable': True}))
        # A declared group keeps the pass running; the two rows above are the
        # leftovers it deletes
        sweep = ConfigSweep(self.mod('Kept'), CONFIG_NAME)
        sweep.prepare()
        assert [row.group for row in sweep.orphans] == ['Gone1', 'Gone2']
        # The lock finds the first one gone and cannot delete the second
        self.table().delete(task='Main', group='Gone1')
        monkeypatch.setattr(sweep_core, 'delete_value', lambda *args: False)

        report = sweep.run()

        assert (report.removed, report.skipped, report.failed) == (0, 1, 1)
        assert [(event.task, event.group, event.removed) for event in report.events] == [
            ('Main', 'Gone2', False)]
        assert self.get('Main', 'Gone2') == msgpack_encode({'Enable': True})

    def test_a_plan_rebuilt_under_the_lock_is_counted_before_the_rollback(self, monkeypatch):
        """The plan of A was rebuilt from the bytes read under the lock, and a
        later rollback does not make that untrue"""
        self.put('Main', 'A', GARBAGE)
        self.put('Main', 'B', GARBAGE)
        sweep = ConfigSweep(self.mod('A', 'B'), CONFIG_NAME)
        sweep.prepare()
        # A holds other bytes than the ones the scan read, so its plan is rebuilt
        # in the lock; the transaction then breaks on B
        self.put('Main', 'A', b'\xc1')
        monkeypatch.setattr(
            sweep_core, 'write_value',
            lambda cursor, task, group, old, new: group != 'B')

        report = sweep.run()

        assert (report.replanned, report.failed, report.skipped) == (1, 2, 0)
        assert [event.group for event in report.events] == ['A', 'B']
        assert self.get('Main', 'A') == b'\xc1'

    def test_a_row_no_write_can_validate_keeps_its_own_reason_on_rollback(self, monkeypatch):
        """The lock re-planned A and found nothing to write: the transaction has
        nothing to say about it, so it reports what the scan already knew"""
        self.put('Main', 'A', GARBAGE)
        self.put('Main', 'B', GARBAGE)
        sweep = ConfigSweep(self.mod('A', 'B'), CONFIG_NAME)
        sweep.prepare()
        plan_a, plan_b = sweep.plans
        assert (plan_a.group, plan_b.group) == ('A', 'B')
        unwritable = replace(plan_a, new=None, set_events=())
        plan_group_validate = sweep_core.plan_group_validate
        monkeypatch.setattr(
            sweep_core, 'plan_group_validate',
            lambda task, group, model, old, compact=True: (
                unwritable if group == 'A'
                else plan_group_validate(task, group, model, old, compact=compact)))
        # A holds bytes the scan did not see, so the lock plans it again and gets
        # an answer no write can carry; then B breaks the transaction
        self.put('Main', 'A', b'\xc1')
        monkeypatch.setattr(sweep_core, 'write_value', lambda *args: False)

        report = sweep.run()

        assert (report.failed, report.replanned, report.skipped) == (2, 1, 0)
        assert [event.group for event in report.events] == ['A', 'B']
        # A is as unwritable after the rollback as before it: it keeps the
        # reason the scan gave it, and hears nothing about a transaction it was
        # never part of
        assert report.events[0].errors == plan_a.errors
        assert 'rolled back' not in report.events[0].error_text()
        # B did take part in it, and says so
        assert report.events[1].errors[-1].msg.startswith('the transaction rolled back: ')
        assert self.get('Main', 'A') == b'\xc1'
        assert self.get('Main', 'B') == GARBAGE


class TestConfigSweep(SweepTestBase):
    """A whole pass over one config database"""

    def ref_model(self, mod, task, group):
        """The model of a stored row, resolved the way the pass resolves it"""
        ref = mod.get_sweep_refs()[(task, group)]
        return mod.get_group_model(file=ref.file, cls=ref.cls)

    def test_broken_row_is_validated_valid_row_kept_leftover_removed(self, example_mod):
        """A sweep pass leaves a row it has no error for alone"""
        # Fields the model declares, stored the way a writer writes them: only
        # the args that are not at their default
        valid = msgpack_encode({'Name': '13-4', 'Mode': 'hard'})
        self.put('Main', 'Scheduler', GARBAGE)
        self.put('Main', 'Campaign', valid)
        # No task declares this group any more
        self.put('Main', 'NoSuchGroup', msgpack_encode({'Enable': True}))

        report = ConfigSweep(example_mod, CONFIG_NAME, compact=False).run()

        assert (report.scanned, report.checked) == (3, 2)
        # The valid row is not rewritten, so nothing was compacted
        assert (report.validated, report.compacted, report.removed) == (1, 0, 1)
        assert (report.failed, report.skipped, report.replanned) == (0, 0, 0)
        # The unreadable row becomes the model the task declares for it
        assert self.get('Main', 'Scheduler') == msgpack_encode(
            self.ref_model(example_mod, 'Main', 'Scheduler')())
        assert self.get('Main', 'Campaign') == valid
        assert self.get('Main', 'NoSuchGroup') is None
        assert [event.removed for event in report.events if event.removed] == [True]

    def test_printed_report_is_the_one_the_caller_replays(self, example_mod):
        """The events of a pass are what the worker logs, in row order"""
        self.put('Main', 'Scheduler', msgpack_encode({'Enable': 'yes', 'NextRun': NOW}))
        report = ConfigSweep(example_mod, CONFIG_NAME).run()
        assert len(report.events) == 1
        event = report.events[0]
        assert (event.task, event.group) == ('Main', 'Scheduler')
        assert [error.loc for error in event.errors] == [('Enable',)]
        assert event.removed is False
        assert [error.type.name for error in event.errors] == ['TYPE_MISMATCH']
        # The value that did not error survives the sweep, the field that did
        # falls back to the default of the model and is not stored again
        stored = msgpack_decode(self.get('Main', 'Scheduler'))
        assert stored == {'NextRun': NOW}

    def test_second_pass_writes_nothing(self, example_mod):
        self.put('Main', 'Scheduler', GARBAGE)
        self.put('Main', 'NoSuchGroup', msgpack_encode({'Enable': True}))
        first = ConfigSweep(example_mod, CONFIG_NAME).run()
        assert (first.validated, first.removed) == (1, 1)
        second = ConfigSweep(example_mod, CONFIG_NAME).run()
        assert (second.validated, second.removed, second.failed, second.skipped) == (0, 0, 0, 0)
        assert second.events == []

    def test_every_task_is_validated_with_its_own_model(self, example_mod):
        """The model of a group follows the task that declares it"""
        main_model = self.ref_model(example_mod, 'Main', 'Scheduler')
        other_model = self.ref_model(example_mod, 'Commission', 'Scheduler')
        assert main_model is not other_model
        self.put('Main', 'Scheduler', GARBAGE)
        self.put('Commission', 'Scheduler', GARBAGE)

        report = ConfigSweep(example_mod, CONFIG_NAME, clean=False).run()

        assert report.checked == 2
        assert report.validated == 2
        assert self.get('Main', 'Scheduler') == msgpack_encode(main_model())
        assert self.get('Commission', 'Scheduler') == msgpack_encode(other_model())

    def test_missing_model_is_reported_not_written(self):
        """The index declares the group, so the row is kept and the index is wrong"""
        index = {'Main': StubTaskRef({'Group': StubGroupRef('Main')})}
        mod = StubMod(index)
        self.put('Main', 'Group', GARBAGE)
        report = ConfigSweep(mod, CONFIG_NAME, clean=False).run()
        assert (report.checked, report.failed, report.validated) == (0, 1, 0)
        assert [error.msg for error in report.events[0].errors] == (
            ['DataInconsistent: no model for group "Group" in "model.py"'])
        assert self.get('Main', 'Group') == GARBAGE
