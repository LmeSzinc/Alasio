"""
Tests for logger.mute_traceback_locals().

Tracebacks print the local variables of every frame by default, which is
essential when debugging game scripts. A process whose logs are public (the CI
entry) turns them off once, without changing the default of the logger.
"""
import sys

from alasio.logger import logger
from alasio.logger.logger import rich_formatter
from tests.logger.test_logger import BaseLoggerTest

VALUE = 'traceback_local_value_0123456789'


def raise_with_local(token):
    """Raise from a frame whose local variables hold the token."""
    raise RuntimeError('boom')


class TestTracebackLocals(BaseLoggerTest):
    """Traceback locals are printed by default and muted on demand."""

    def _log_exception(self):
        """Log one exception raised from a frame holding VALUE and return the capture."""
        with logger.mock_capture_writer() as capture:
            try:
                raise_with_local(VALUE)
            except RuntimeError:
                logger.exception('failed')
        return capture

    def test_default_prints_locals(self):
        """Game scripts keep the locals that make a failure debuggable."""
        assert logger.show_traceback_locals is True
        capture = self._log_exception()
        output = capture.concat()
        assert 'Traceback' in output
        assert 'RuntimeError: boom' in output
        assert VALUE in output
        assert capture.fd.any_contains(VALUE)
        assert capture.backend.any_contains(VALUE)

    def test_mute_traceback_locals_hides_locals(self):
        """A CI process leaves locals out of both the file and backend logs."""
        logger.mute_traceback_locals()
        assert logger.show_traceback_locals is False
        capture = self._log_exception()
        output = capture.concat()
        assert 'Traceback' in output
        assert 'RuntimeError: boom' in output
        assert VALUE not in output
        assert not capture.fd.any_contains(VALUE)
        assert not capture.backend.any_contains(VALUE)

    def test_mute_traceback_locals_false_prints_locals_again(self):
        """The mute can be cleared for a process that keeps debugging."""
        logger.mute_traceback_locals()
        logger.mute_traceback_locals(False)
        assert logger.show_traceback_locals is True
        capture = self._log_exception()
        assert VALUE in capture.concat()
        assert capture.fd.any_contains(VALUE)

    def test_muted_rich_and_plain_renderings_hide_locals(self):
        """Both renderings used by stdout and files omit the values."""
        logger.mute_traceback_locals()
        try:
            raise_with_local(VALUE)
        except RuntimeError:
            exception_rich, exception_plain = rich_formatter(sys.exc_info())
        assert 'Traceback' in exception_rich
        assert 'Traceback' in exception_plain
        assert 'RuntimeError' in exception_rich
        assert 'boom' in exception_rich
        assert 'RuntimeError: boom' in exception_plain
        assert VALUE not in exception_rich
        assert VALUE not in exception_plain
