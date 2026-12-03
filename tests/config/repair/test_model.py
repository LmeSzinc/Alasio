"""
Tests for the text of a repair, which lives on the event and the report.

The exact line is asserted, not a part of it: the worker writes it in its own
process and the backend logs the report of the repair subprocess, so a drift in
the wording would break the log the user is asked to read.
"""
import pytest
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspecerror import ErrorCtx, ErrorInfo, ErrorType

from alasio.config.entry.model import ConfigSetEvent
from alasio.config.repair.model import ConfigRepairEvent, ConfigRepairReport
from alasio.logger import logger

pytestmark = [
    pytest.mark.parallel,
]

CONFIG_NAME = 'example'
# A write that landed: it carries the bytes it put in the database
WRITTEN = b'\x81\xa6Enable\xc3'


def make_error(loc, msg='Expected `bool`, got `str`', type=ErrorType.TYPE_MISMATCH):
    """A real ErrorInfo, as msgspecerror reports one"""
    return ErrorInfo(msg=f'{msg} - at `{make_path(loc)}`', type=type, loc=loc, ctx=ErrorCtx())


def make_path(loc):
    """The path of an error, rendered the way msgspec renders it"""
    path = '$'
    for part in loc:
        path += f'[{part}]' if isinstance(part, int) else f'.{part}'
    return path


def make_event(**kwargs):
    """A repair event with the fields a test does not care about left empty"""
    kwargs.setdefault('task', 'Main')
    kwargs.setdefault('group', 'Group')
    return ConfigRepairEvent(**kwargs)


class TestFormatLine:
    """One line per event, naming what was repaired and why"""

    def test_repaired_names_the_message_of_the_error(self):
        """The repair is msgspecerror's, so its message describes the row"""
        e = make_event(new=WRITTEN, errors=(make_error(('Enable',)),))
        assert e.format_line(CONFIG_NAME) == (
            'Config data repaired at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`')

    def test_repaired_with_several_errors(self):
        e = make_event(new=WRITTEN, errors=(
            make_error(('Enable',)), make_error(('Items', 1), msg='Expected `int`, got `str`')))
        assert e.format_line(CONFIG_NAME) == (
            'Config data repaired at "example" Main.Group: '
            'Expected `bool`, got `str` - at `$.Enable`; '
            'Expected `int`, got `str` - at `$.Items[1]`')

    def test_every_error_is_named(self):
        """A row can fail for many reasons and all of them are what a user needs"""
        errors = tuple(
            make_error(('Enable',), msg=f'Expected `bool`, got `str` (line {i})')
            for i in range(8))
        e = make_event(new=WRITTEN, errors=errors)
        assert e.format_line(CONFIG_NAME) == (
            'Config data repaired at "example" Main.Group: '
            + '; '.join(error.msg for error in errors))

    def test_compacted_is_named_by_its_row(self):
        """A rewrite has no error to quote and no value a reader saw move"""
        e = make_event(new=WRITTEN)
        assert e.format_line(CONFIG_NAME) == (
            'Config data compacted at "example" Main.Group')

    def test_failed_row_names_the_reason(self):
        e = make_event(errors=(make_error((), msg='the model cannot be default constructed'),))
        assert e.format_line(CONFIG_NAME) == (
            'Config data repair failed at "example" Main.Group: '
            'the model cannot be default constructed - at `$`')

    def test_removed_is_named_by_its_row(self):
        e = make_event(group='Gone', removed=True)
        assert e.format_line(CONFIG_NAME) == 'Config data removed at "example" Main.Gone'

    def test_error_text_of_a_row_without_an_error(self):
        assert make_event().error_text() == 'no error reported'


class TestLogEvent:
    """A repair is a warning, a row that needed nothing is not"""

    def test_repaired_row_is_a_warning(self):
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN, errors=(make_error(('Enable',)),)).log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data repaired at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
"""

    def test_failed_row_is_a_warning(self):
        with logger.mock_capture_writer() as capture:
            make_event(errors=(make_error((), msg='the row was not written'),)).log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data repair failed at "example" Main.Group: the row was not written - at `$`
"""

    def test_compacted_row_is_info(self):
        """Housekeeping is not a fault of the stored value"""
        with logger.mock_capture_writer() as capture:
            make_event(new=WRITTEN).log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data compacted at "example" Main.Group
"""

    def test_removed_row_is_info(self):
        """A group the mod no longer declares is a normal update, not a fault"""
        with logger.mock_capture_writer() as capture:
            make_event(group='Gone', removed=True).log(CONFIG_NAME)
        assert capture.concat() == """\
INFO | Config data removed at "example" Main.Gone
"""


class TestLogReport:
    """A report replays the line of every event it holds, in order"""

    def test_one_line_per_event(self):
        report = ConfigRepairReport(
            repaired=1, compacted=1, removed=1,
            events=(
                make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),
                make_event(group='Other', new=WRITTEN),
                make_event(group='Gone', removed=True),
            ))
        with logger.mock_capture_writer() as capture:
            report.log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data repaired at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
INFO | Config data compacted at "example" Main.Other
INFO | Config data removed at "example" Main.Gone
"""

    def test_every_error_of_a_row_is_written(self):
        """Nothing is summarised: a long line is still the whole reason"""
        report = ConfigRepairReport(repaired=1, events=(make_event(
            new=WRITTEN,
            errors=(
                make_error(('Enable',)),
                make_error(('Count',), msg='Expected `int`, got `str`'),
                make_error(('Items', 2), msg='Expected `int`, got `str`'),
            )),))
        with logger.mock_capture_writer() as capture:
            report.log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data repaired at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`; Expected `int`, got `str` - at `$.Count`; Expected `int`, got `str` - at `$.Items[2]`
"""

    def test_empty_report_writes_nothing(self):
        with logger.mock_capture_writer() as capture:
            ConfigRepairReport().log(CONFIG_NAME)
        assert capture.concat() == ''


class TestReportTransport:
    """The report crosses the process boundary of the repair as msgpack"""

    def test_report_roundtrip(self):
        report = ConfigRepairReport(
            scanned=3, checked=2, repaired=1, compacted=1, removed=1, failed=0, skipped=0,
            replanned=1,
            events=(
                make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),
                make_event(group='Gone', removed=True),
                make_event(new=WRITTEN),
            ))
        decoded = msgpack_decode(msgpack_encode(report), type=ConfigRepairReport)
        assert decoded.compacted == 1
        # The fields a report is read for survive the trip. An error keeps its
        # message, type and location; the value it was walking is never part of
        # one (a repaired row proves it), so nothing of it is lost
        assert [
            (e.task, e.group, e.new, e.removed) for e in decoded.events
        ] == [
            (e.task, e.group, e.new, e.removed) for e in report.events
        ]
        assert [
            (error.msg, error.type, error.loc) for error in decoded.events[0].errors
        ] == [
            (error.msg, error.type, error.loc) for error in report.events[0].errors
        ]
        assert decoded.events[0].errors[0].type is ErrorType.TYPE_MISMATCH

    @pytest.mark.parametrize('report', [
        # Nothing happened at all
        ConfigRepairReport(),
        # A repaired row: the message and path of every error travel with it
        ConfigRepairReport(repaired=1, events=(
            make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),)),
        # A compacted row: the edits it produces travel as plain maps
        ConfigRepairReport(compacted=1, events=(
            make_event(new=WRITTEN, set_events=(
                ConfigSetEvent(task='Main', group='Group', arg='Count', value=7),
            )),)),
        # A removed row and a failed one
        ConfigRepairReport(removed=1, failed=1, events=(
            make_event(group='Gone', removed=True),
            make_event(errors=(make_error((), msg='the model cannot be default constructed'),)),)),
    ])
    def test_report_is_msgpack_serializable(self, report):
        """What the repair subprocess sends is exactly this: msgpack bytes"""
        data = msgpack_encode(report)
        assert isinstance(data, bytes)
        assert msgpack_decode(data, type=ConfigRepairReport) is not None

    def test_a_report_carrying_a_model_cannot_be_encoded(self):
        """Why a snapshot clears it: msgspec has no rule for a class"""
        report = ConfigRepairReport(events=(make_event(model=ConfigSetEvent, new=WRITTEN),))
        with pytest.raises(TypeError):
            msgpack_encode(report)

    def test_set_events_cross_the_boundary_as_maps(self):
        """A ConfigSetEvent can not be decoded, so an event carries plain maps"""
        report = ConfigRepairReport(events=(make_event(set_events=(
            ConfigSetEvent(task='Main', group='Group', arg='Enable', value=True),)),))
        decoded = msgpack_decode(msgpack_encode(report), type=ConfigRepairReport)
        assert decoded.events[0].set_events == (
            {'task': 'Main', 'group': 'Group', 'arg': 'Enable', 'value': True, 'error': None},)

    def test_a_report_logged_after_the_trip_writes_the_same(self):
        """The process that only replays a report writes the same text"""
        report = ConfigRepairReport(repaired=1, events=(
            make_event(new=WRITTEN, errors=(make_error(('Enable',)),)),))
        decoded = msgpack_decode(msgpack_encode(report), type=ConfigRepairReport)
        with logger.mock_capture_writer() as capture:
            decoded.log(CONFIG_NAME)
        assert capture.concat() == """\
WARNING | Config data repaired at "example" Main.Group: Expected `bool`, got `str` - at `$.Enable`
"""

    def test_empty_report_is_all_zero(self):
        """The default of a report is a pass that did nothing and has nothing to say"""
        assert ConfigRepairReport() == ConfigRepairReport(
            scanned=0, checked=0, repaired=0, skipped=0, replanned=0, failed=0, removed=0,
            compacted=0, events=())
        assert msgpack_decode(msgpack_encode(ConfigRepairReport()), type=ConfigRepairReport) == (
            ConfigRepairReport())
