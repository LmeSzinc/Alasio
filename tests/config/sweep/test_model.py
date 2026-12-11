"""
Tests for the text of a sweep, which lives on the event and the result of one
config.

The exact line is asserted, not a part of it: the worker writes it in its own
process and the backend logs the result of the sweep subprocess, so a drift in
the wording would break the log the user is asked to read.
"""
from types import SimpleNamespace

import pytest
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspec.structs import replace
from msgspecerror import ErrorCtx, ErrorInfo, ErrorType

from alasio.config.entry.model import ConfigSetEvent
from alasio.config.sweep.model import MAX_EVENTS, ConfigSweepEvent, ConfigSweepResult
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

CONFIG_NAME = 'example'
# A write that landed: it carries the bytes it put in the database
WRITTEN = b'\x81\xa6Enable\xc3'
# The bytes a plan was made from, which a result no longer carries
STORED = b'\x81\xa6Enable\xa3yes'


def make_error(loc, msg='Expected `bool`, got `str`', type=ErrorType.TYPE_MISMATCH):
    """A real ErrorInfo, as msgspecerror reports one"""
    return ErrorInfo(msg=f'{msg} - at `{make_path(loc)}`', type=type, loc=loc, ctx=ErrorCtx())


def make_path(loc):
    """The path of an error, rendered the way msgspec renders it"""
    path = '$'
    for part in loc:
        path += f'[{part}]' if isinstance(part, int) else f'.{part}'
    return path


def make_unknown_field(loc):
    """An entry the model does not declare, as msgspecerror reports one"""
    return ErrorInfo(msg=f'Object contains unknown field `{loc[-1]}`',
                     type=ErrorType.UNKNOWN_FIELD, loc=loc, ctx=ErrorCtx())


def make_event(**kwargs):
    """A sweep event with the fields a test does not care about left empty"""
    kwargs.setdefault('task', 'Main')
    kwargs.setdefault('group', 'Group')
    return ConfigSweepEvent(**kwargs)


def make_pass(events=(), **counts):
    """
    A settled pass, in the shape from_pass() reads.

    Args:
        events (tuple[ConfigSweepEvent, ...]): The events of the pass
        counts (int): The counts the pass accumulated, 0 unless given

    Returns:
        SimpleNamespace: The pass
    """
    values = dict(
        scanned=0, checked=0, validated=0, compacted=0, skipped=0,
        replanned=0, failed=0, removed=0, events=list(events))
    values.update(counts)
    return SimpleNamespace(**values)


class TestFormatLine:
    """One line per event, naming what was validated and why"""

    def test_validated_names_the_message_of_the_error(self):
        """The repair algorithm is msgspecerror's, so its message describes the row"""
        e = make_event(new=WRITTEN, errors=(make_error(('Enable',)),))
        assert e.format_line(CONFIG_NAME) == (
            'Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`')

    def test_validated_with_several_errors(self):
        e = make_event(new=WRITTEN, errors=(
            make_error(('Enable',)), make_error(('Items', 1), msg='Expected `int`, got `str`')))
        assert e.format_line(CONFIG_NAME) == (
            'Config data validated at "example" Main.Group: '
            'Expected `bool`, got `str` - at `$.Enable`; '
            'Expected `int`, got `str` - at `$.Items[1]`')

    def test_every_error_is_named(self):
        """A row can fail for many reasons and all of them are what a user needs"""
        errors = tuple(
            make_error(('Enable',), msg=f'Expected `bool`, got `str` (line {i})')
            for i in range(8))
        e = make_event(new=WRITTEN, errors=errors)
        assert e.format_line(CONFIG_NAME) == (
            'Config data validated at "example" Main.Group: '
            + '; '.join(error.msg for error in errors))

    def test_compacted_is_named_by_its_row(self):
        """A rewrite has no error to quote and no value a reader saw move"""
        e = make_event(new=WRITTEN)
        assert e.format_line(CONFIG_NAME) == (
            'Config data compacted at "example" Main.Group')

    def test_a_dropped_arg_is_named_but_is_not_a_validation(self):
        """The line still says which arg went, the verb says nothing was wrong"""
        e = make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),))
        assert e.format_line(CONFIG_NAME) == (
            'Config data compacted at "example" Main.Group: Object contains unknown field `Mod`')

    def test_a_dropped_arg_next_to_a_rejected_value_is_a_validation(self):
        """The row is validated for the value, and the line names both reasons"""
        e = make_event(new=WRITTEN, errors=(
            make_unknown_field(('Mod',)), make_error(('Enable',))))
        assert e.format_line(CONFIG_NAME) == (
            'Config data validated at "example" Main.Group: '
            'Object contains unknown field `Mod`; Expected `bool`, got `str` - at `$.Enable`')

    def test_failed_row_names_the_reason(self):
        e = make_event(errors=(make_error((), msg='the model cannot be default constructed'),))
        assert e.format_line(CONFIG_NAME) == (
            'Config data validation failed at "example" Main.Group: '
            'the model cannot be default constructed - at `$`')

    def test_removed_is_named_by_its_row(self):
        e = make_event(group='Gone', removed=True)
        assert e.format_line(CONFIG_NAME) == 'Config data removed at "example" Main.Gone'

    def test_error_text_of_a_row_without_an_error(self):
        assert make_event().error_text() == 'no error reported'


class TestLogEvent:
    """A validation is a warning, a row that needed nothing is not"""

    def test_validated_row_is_a_warning(self):
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN, errors=(make_error(('Enable',)),)).log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
"""

    def test_failed_row_is_a_warning(self):
        with logger.mock_capture_writer() as capture:
            make_event(errors=(make_error((), msg='the row was not written'),)).log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data validation failed at "example" Main.Group: the row was not written - at `$`
"""

    def test_compacted_row_is_info(self):
        """Housekeeping is not a fault of the stored value"""
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN).log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data compacted at "example" Main.Group
"""

    def test_a_dropped_arg_is_info(self):
        """Nothing a reader saw moved, whatever the conversion reported"""
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),)).log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data compacted at "example" Main.Group: Object contains unknown field `Mod`
"""

    def test_a_dropped_arg_next_to_a_rejected_value_is_a_warning(self):
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN, errors=(
                make_unknown_field(('Mod',)), make_error(('Enable',)))).log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data validated at "example" Main.Group: Object contains unknown field `Mod`; Expected `bool`, got `str` - at `$.Enable`
"""

    def test_removed_row_is_info(self):
        """A group the mod no longer declares is a normal update, not a fault"""
        with logger.mock_capture_writer() as capture:
            make_event(group='Gone', removed=True).log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data removed at "example" Main.Gone
"""


class TestIsValidation:
    """A row the model had to drop an arg of is not a row it validated"""

    def test_no_error_is_not_a_validation(self):
        """A row that only holds bytes a writer would not produce"""
        assert make_event(new=WRITTEN).is_validation is False

    def test_only_a_dropped_arg_is_not_a_validation(self):
        assert make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),)).is_validation is False

    def test_a_dropped_arg_next_to_a_rejected_value_is_a_validation(self):
        e = make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)), make_error(('Enable',))))
        assert e.is_validation is True

    def test_a_reason_of_this_package_is_a_validation(self):
        """The safe direction: an error that is not the library's is a warning"""
        e = make_event(new=WRITTEN, errors=(
            ErrorInfo(msg='a model cannot be built', type=ErrorType.INPUT_REJECTED,
                      loc=(), ctx=ErrorCtx()),))
        assert e.is_validation is True

    def test_the_answer_survives_the_pipe(self):
        """Another process replays the result, so it reaches the same answer"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, compacted=2, events=(
                make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),)),
                make_event(group='Gone', removed=True)))
        decoded = msgpack_decode(msgpack_encode(result), type=ConfigSweepResult)
        assert [event.is_validation for event in decoded.events] == [False, False]
        with logger.mock_capture_writer() as capture:
            decoded.events[0].log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data compacted at "example" Main.Group: Object contains unknown field `Mod`
"""

    def test_the_cached_answer_is_not_part_of_the_payload(self):
        """The cache lives on the instance, the bytes are still the field map"""
        cached = make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),))
        assert cached.is_validation is False
        assert cached.__dict__ == {'is_validation': False}
        assert msgpack_encode(cached) == msgpack_encode(
            make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),)))
        # A decoded event starts without a cache and answers for itself
        decoded = msgpack_decode(msgpack_encode(cached), type=ConfigSweepEvent)
        assert decoded.__dict__ == {}
        assert decoded.is_validation is False

    def test_a_replaced_event_answers_for_its_own_errors(self):
        """`replace()` builds a new instance, so a cached answer never follows it"""
        event = make_event(new=WRITTEN, errors=(make_error(('Enable',)),))
        assert event.is_validation is True
        assert replace(event, errors=(make_unknown_field(('Mod',)),)).is_validation is False
        assert replace(event, errors=()).is_validation is False

        compacted = make_event(new=WRITTEN, errors=(make_unknown_field(('Mod',)),))
        assert compacted.is_validation is False
        assert replace(compacted, errors=compacted.errors + (make_error(('Enable',)),)).is_validation is True


class TestBuildResult:
    """A result is built from what the pass measured"""

    def test_the_counts_of_the_pass_are_carried(self):
        """The numbers are the ones of the pass, not a second tally to keep in sync"""
        result = ConfigSweepResult.from_pass(
            CONFIG_NAME, make_pass(scanned=2, checked=2, validated=1), mod='m', seconds=0.25)
        assert (result.config, result.mod, result.seconds) == (CONFIG_NAME, 'm', 0.25)
        assert result.error == ''
        assert (result.scanned, result.checked, result.validated) == (2, 2, 1)
        assert (result.dropped, result.events) == (0, ())

    def test_what_only_the_writer_needs_is_cleared(self):
        """A model can not be encoded, and the old bytes mean nothing to a reader"""
        event = make_event(model=ConfigSetEvent, old=STORED, new=WRITTEN)
        result = ConfigSweepResult.from_pass(CONFIG_NAME, make_pass(events=(event,)))
        carried, = result.events
        assert (carried.model, carried.old, carried.new) == (None, None, WRITTEN)

    def test_a_failed_job_carries_no_pass(self):
        """A job that did not run has nothing to report but the reason"""
        result = ConfigSweepResult.failed_job(CONFIG_NAME, 'no such config file')
        assert (result.error, result.scanned, result.events, result.dropped) == (
            'no such config file', 0, (), 0)

    def test_the_event_list_is_capped(self):
        """A config where every row is broken must not fill the log alone"""
        events = tuple(make_event(group=f'G{i}', new=WRITTEN, errors=(make_error(('Enable',)),))
                       for i in range(MAX_EVENTS + 5))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, make_pass(events=events))
        assert len(result.events) == MAX_EVENTS
        assert result.dropped == 5
        # The events kept are the first ones, so the result reads like the scan
        assert result.events[0].group == 'G0'

    def test_a_result_at_the_cap_is_not_truncated(self):
        events = tuple(make_event(new=WRITTEN) for _ in range(MAX_EVENTS))
        result = ConfigSweepResult.from_pass(CONFIG_NAME, make_pass(events=events))
        assert (len(result.events), result.dropped) == (MAX_EVENTS, 0)


class TestDecodeResult:
    """The bytes the child sent are the result the caller reads"""

    def test_roundtrip(self):
        """Counts, events, captured lines and their errors survive the pipe"""
        original = ConfigSweepResult(
            config=CONFIG_NAME, mod='m', seconds=0.5,
            scanned=3, checked=2, validated=1, removed=1, replanned=1,
            log_messages=(('WARNING', 'the cleanup was skipped'),
                           ('ERROR', 'a model cannot be read')),
            events=(make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),
                    make_event(group='Gone', removed=True)))
        decoded = ConfigSweepResult.decode(msgpack_encode(original))
        assert decoded == original
        assert [event.group for event in decoded.events] == ['Group', 'Gone']
        assert [error.loc for error in decoded.events[0].errors] == [('Enable',)]
        assert decoded.log_messages == original.log_messages

    def test_bytes_that_are_not_a_result(self):
        with logger.mock_capture_writer() as capture:
            assert ConfigSweepResult.decode(b'not a result') is None
        assert capture.concat().startswith('WARNING | [ConfigSweep] Unreadable result: ')

    def test_an_empty_payload(self):
        with logger.mock_capture_writer() as capture:
            assert ConfigSweepResult.decode(b'') is None
        assert capture.concat().startswith('WARNING | [ConfigSweep] Unreadable result: ')

    def test_a_payload_without_a_config(self):
        """A result is placed by its config name; nothing else can stand in"""
        with logger.mock_capture_writer() as capture:
            assert ConfigSweepResult.decode(msgpack_encode({'mod': 'm'})) is None
        assert capture.concat().startswith('WARNING | [ConfigSweep] Unreadable result: ')


class TestTransport:
    """The result of one config crosses the process boundary of the sweep"""

    @pytest.mark.parametrize('result', [
        # Nothing happened at all
        ConfigSweepResult(config=CONFIG_NAME),
        # A validated row: the message and path of every error travel with it
        ConfigSweepResult(config=CONFIG_NAME, validated=1, events=(
            make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),)),
        # A compacted row: the edits it produces travel as plain maps
        ConfigSweepResult(config=CONFIG_NAME, compacted=1, events=(
            make_event(new=WRITTEN, set_events=(
                ConfigSetEvent(task='Main', group='Group', arg='Count', value=7),
            )),)),
        # A removed row and a failed one
        ConfigSweepResult(config=CONFIG_NAME, removed=1, failed=1, events=(
            make_event(group='Gone', removed=True),
            make_event(errors=(make_error((), msg='the model cannot be default constructed'),)),)),
        # The lines the muted child captured and the backend replays
        ConfigSweepResult(
            config=CONFIG_NAME, log_messages=(('WARNING', 'w'),)),
    ])
    def test_the_result_is_msgpack_serializable(self, result):
        """What the sweep subprocess sends is exactly this: msgpack bytes"""
        data = msgpack_encode(result)
        assert isinstance(data, bytes)
        assert msgpack_decode(data, type=ConfigSweepResult) is not None

    def test_a_result_carrying_a_model_cannot_be_encoded(self):
        """Why a result clears it: msgspec has no rule for a class"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, events=(make_event(model=ConfigSetEvent, new=WRITTEN),))
        with pytest.raises(TypeError):
            msgpack_encode(result)

    def test_set_events_cross_the_boundary_as_maps(self):
        """A ConfigSetEvent can not be decoded, so an event carries plain maps"""
        result = ConfigSweepResult(config=CONFIG_NAME, events=(make_event(set_events=(
            ConfigSetEvent(task='Main', group='Group', arg='Enable', value=True),)),))
        decoded = msgpack_decode(msgpack_encode(result), type=ConfigSweepResult)
        assert decoded.events[0].set_events == (
            {'task': 'Main', 'group': 'Group', 'arg': 'Enable', 'value': True, 'error': None},)

    def test_a_result_logged_after_the_trip_writes_the_same(self):
        """The process that only replays a result writes the same text"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, scanned=1, checked=1, validated=1,
            events=(make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),))
        decoded = msgpack_decode(msgpack_encode(result), type=ConfigSweepResult)
        with logger.mock_capture_writer() as capture:
            decoded.log()
        assert capture.concat() == """\
WARNING | Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
INFO | [ConfigSweep] "example" (mod=""): rows=1 checked=1 validated=1 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    def test_the_default_is_a_job_that_validated_nothing(self):
        """A result only names its config; a pass of nothing is all zero"""
        assert ConfigSweepResult(config=CONFIG_NAME) == ConfigSweepResult(
            config=CONFIG_NAME, mod='', seconds=0.0, error='', scanned=0, checked=0,
            validated=0, compacted=0, skipped=0, replanned=0, failed=0, removed=0,
            dropped=0, events=(), log_messages=())
        assert msgpack_decode(msgpack_encode(ConfigSweepResult(config=CONFIG_NAME)),
                              type=ConfigSweepResult) == ConfigSweepResult(config=CONFIG_NAME)


class TestLogResult:
    """One result, the lines a user reads"""

    def test_the_events_come_before_the_line_of_the_config(self):
        """The summary follows the rows it counts, one line each"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, mod='m', seconds=0.25,
            scanned=3, checked=3, validated=1, compacted=1, removed=1,
            events=(
                make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),
                make_event(group='Other', new=WRITTEN),
                make_event(group='Gone', removed=True),
            ))
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
WARNING | Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
INFO | Config data compacted at "example" Main.Other
INFO | Config data removed at "example" Main.Gone
INFO | [ConfigSweep] "example" (mod="m"): rows=3 checked=3 validated=1 compacted=1 removed=1 skipped=0 failed=0 0.25s
"""

    def test_every_error_of_a_row_is_written(self):
        """Nothing is summarised: a long line is still the whole reason"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, scanned=1, checked=1, validated=1,
            events=(make_event(new=WRITTEN, errors=(
                make_error(('Enable',)),
                make_error(('Count',), msg='Expected `int`, got `str`'),
                make_error(('Items', 2), msg='Expected `int`, got `str`'),
            )),))
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
WARNING | Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`; Expected `int`, got `str` - at `$.Count`; Expected `int`, got `str` - at `$.Items[2]`
INFO | [ConfigSweep] "example" (mod=""): rows=1 checked=1 validated=1 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    def test_a_clean_config_is_only_its_line(self):
        """A config that needed nothing still says it was checked"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, mod='m', seconds=0.05, scanned=63, checked=63)
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
INFO | [ConfigSweep] "example" (mod="m"): rows=63 checked=63 validated=0 compacted=0 removed=0 skipped=0 failed=0 0.05s
"""

    def test_a_failed_job_names_the_reason(self):
        """A config that could not run is a warning, and no summary follows"""
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.failed_job(CONFIG_NAME, 'config has no mod recorded').log()
        assert capture.concat() == """\
WARNING | [ConfigSweep] "example" failed: config has no mod recorded
"""

    def test_lines_the_job_logged_come_before_its_events(self):
        """The child is muted, so the backend replays what the job logged"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, scanned=2, checked=1, validated=1,
            log_messages=(
                ('WARNING', 'DataInconsistent: "Shared" of task "Main" is declared with '
                            'different models "a.py:One" and "b.py:Two"'),
                ('ERROR', 'a model cannot be read')),
            events=(make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),))
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
WARNING | DataInconsistent: "Shared" of task "Main" is declared with different models "a.py:One" and "b.py:Two"
ERROR | a model cannot be read
WARNING | Config data validated at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
INFO | [ConfigSweep] "example" (mod=""): rows=2 checked=1 validated=1 compacted=0 removed=0 skipped=0 failed=0 0.00s
"""

    def test_a_line_is_replayed_at_the_level_it_carried(self):
        """The captured level is the level the backend writes, and a line with a
        level this module does not name is still written as a warning"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, error='config has no mod recorded',
            log_messages=(('INFO', 'i'), ('WARNING', 'w'), ('ERROR', 'e'),
                          ('CRITICAL', 'c'), ('NOT_A_LEVEL', 'u')))
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
INFO | i
WARNING | w
ERROR | e
CRITICAL | c
WARNING | u
WARNING | [ConfigSweep] "example" failed: config has no mod recorded
"""

    def test_a_failed_job_replays_the_lines_it_logged(self):
        """A job that could not run still keeps what it logged before failing"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, error='no such config file',
            log_messages=(('WARNING', 'the config file is gone'),))
        with logger.mock_capture_writer() as capture:
            result.log()
        assert capture.concat() == """\
WARNING | the config file is gone
WARNING | [ConfigSweep] "example" failed: no such config file
"""

    def test_dropped_events_are_counted(self):
        """The events a result could not carry are still a fact of the run"""
        result = ConfigSweepResult(
            config=CONFIG_NAME, scanned=MAX_EVENTS + 3, checked=MAX_EVENTS + 3,
            compacted=MAX_EVENTS + 3, dropped=3,
            events=tuple(make_event(new=WRITTEN) for _ in range(MAX_EVENTS)))
        with logger.mock_capture_writer() as capture:
            result.log()
        lines = capture.concat().splitlines()
        assert len(lines) == MAX_EVENTS + 2
        assert lines[-2] == (
            'INFO | [ConfigSweep] "example" (mod=""): rows=203 checked=203 validated=0 '
            'compacted=203 removed=0 skipped=0 failed=0 0.00s')
        assert lines[-1] == 'WARNING | [ConfigSweep] "example": 3 more events were not listed'


class TestLogFinished:
    """One line for the whole run, from the results that arrived"""

    def test_the_counts_of_every_config_are_added_up(self):
        results = [
            ConfigSweepResult(config='a', scanned=2, checked=2, validated=1, removed=1),
            ConfigSweepResult(config='b', scanned=3, checked=2, compacted=1, skipped=1),
        ]
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished(results, 1.5, expected=2)
        assert capture.concat() == """\
INFO | [ConfigSweep] Finished: configs=2 rows=5 validated=1 compacted=1 removed=1 skipped=1 failed=0 1.50s
"""

    def test_a_job_that_never_ran_a_pass_is_a_failure(self):
        """The run is over and that config is still broken: it is not silence"""
        results = [ConfigSweepResult.failed_job('a', 'no such config file'),
                   ConfigSweepResult(config='b', scanned=1)]
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished(results, 0.5, expected=2)
        assert capture.concat() == """\
INFO | [ConfigSweep] Finished: configs=2 rows=1 validated=0 compacted=0 removed=0 skipped=0 failed=1 0.50s
"""

    def test_the_rows_a_pass_failed_on_are_counted_too(self):
        """A row that could not be validated is a failure of the run as well"""
        results = [ConfigSweepResult(config='a', scanned=2, failed=1)]
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished(results, 0.5, expected=1)
        assert capture.concat() == """\
INFO | [ConfigSweep] Finished: configs=1 rows=2 validated=0 compacted=0 removed=0 skipped=0 failed=1 0.50s
"""

    def test_results_that_never_arrived_are_named(self):
        """A crashed child must not read as a run that found nothing to do"""
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished([ConfigSweepResult(config='a')], 2.0, expected=3)
        assert capture.concat() == """\
WARNING | [ConfigSweep] Process ended without a result for 2 of 3 configs
INFO | [ConfigSweep] Finished: configs=1 rows=0 validated=0 compacted=0 removed=0 skipped=0 failed=0 2.00s
"""

    def test_more_results_than_expected_are_still_counted(self):
        """A small expected count hides no result and adds no warning"""
        results = [
            ConfigSweepResult(config='a', scanned=1, validated=1),
            ConfigSweepResult(config='b', scanned=2),
        ]
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished(results, 0.5, expected=1)
        assert capture.concat() == """\
INFO | [ConfigSweep] Finished: configs=2 rows=3 validated=1 compacted=0 removed=0 skipped=0 failed=0 0.50s
"""

    def test_an_empty_run(self):
        """Every config failed before a pass; the run still finished"""
        with logger.mock_capture_writer() as capture:
            ConfigSweepResult.log_finished([], 0.1, expected=0)
        assert capture.concat() == """\
INFO | [ConfigSweep] Finished: configs=0 rows=0 validated=0 compacted=0 removed=0 skipped=0 failed=0 0.10s
"""
