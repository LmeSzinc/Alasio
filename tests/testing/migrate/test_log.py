"""
The log is the failure signal: warnings fail a run, and a test that expects one
reads the captured log itself.
"""
import pytest

from alasio.logger import logger
from alasio.logger.utils import LOG_LEVELS
from alasio.testing.migrate import MigrateFailure

pytestmark = [
    pytest.mark.parallel,
]

# The warning the executor writes when a stored row is not msgpack at all
BROKEN_ROW = (
    'WARNING | Main.Submarine is stored as an unreadable value, read as an empty row: '
    'DecodeError: MessagePack data is malformed: trailing characters (byte 1)'
)


class TestWarningCheck:
    def test_a_warning_fails_the_run_by_default(self, migrate):
        migrate.seed_raw('Main', 'Submarine', b'not msgpack')

        with pytest.raises(MigrateFailure) as e:
            migrate.run()

        assert str(e.value) == f"""\
example_mod: 1 warning during v0 -> v3

  {BROKEN_ROW}

--- full log ---
{BROKEN_ROW}
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3"""
        assert e.value.report.capture.count_warning() == 1

    def test_a_clean_run_counts_no_warning(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.capture.count_warning() == 0
        assert report.capture.count_error() == 0

    def test_the_level_of_the_logger_cannot_hide_a_warning(self, migrate):
        migrate.seed_raw('Main', 'Submarine', b'not msgpack')
        logger.set_level(LOG_LEVELS['ERROR'])
        try:
            with pytest.raises(MigrateFailure):
                migrate.run()
        finally:
            logger.set_level(LOG_LEVELS['INFO'])


class TestExpectedWarnings:
    def test_the_full_log_is_asserted_instead(self, migrate):
        migrate.seed_raw('Main', 'Submarine', b'not msgpack')

        report = migrate.run(check_warnings=False)

        assert report.capture.concat() == f"""\
{BROKEN_ROW}
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v3
"""
        assert report.capture.count_warning() == 1
        assert report.capture.count() == 2
        assert report.capture.count_info() == 2
        # the chain replaced the unreadable row with the empty map
        assert report.value('Main', 'Submarine') == {}

    def test_a_warning_can_be_counted_without_the_text(self, migrate):
        migrate.seed_raw('Main', 'Submarine', b'not msgpack')

        report = migrate.run(check_warnings=False)

        assert report.capture.count_warning() == 1
        assert report.capture.backend.any_contains('is stored as an unreadable value')

    def test_the_capture_is_readable_after_the_run(self, migrate):
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})

        report = migrate.run()

        assert report.capture.backend.logs
        assert report.capture.fd.logs
        assert report.capture.concat().startswith(
            "INFO | [ConfigMigration] \":memory:\" example_mod v1 migrate")
