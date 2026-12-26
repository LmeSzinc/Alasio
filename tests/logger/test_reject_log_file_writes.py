"""
Tests of logger.reject_log_file_writes().

A test that logs to the log file instead of capturing the log must fail at the
exit of the rejection block, with the hint of ``logger.mock_capture_writer()``
and ``capture.concat()``. Writes of another thread are reported too, while a
captured logger and a muted file target do not fail.
"""
import threading

import pytest

from alasio.logger import logger
from alasio.logger.testing import CAPTURE_HINT, LogFileWriteError, LogFileWrites, RejectWriteStream
from alasio.logger.writer import LogWriter
from alasio.testing.filesystem import fs  # noqa: F401


class TestRejectWriteStream:
    """The stream the guard puts in the cached fd of LogWriter."""

    def test_write_records_the_line_and_returns_its_length(self):
        """The write is dropped and reported, flush and close are accepted."""
        writes = LogFileWrites()
        stream = RejectWriteStream(writes)

        assert stream.write('abc') == 3
        assert stream.flush() is None
        assert stream.close() is None
        assert bool(writes) is True
        assert writes.message() == (
            f'{CAPTURE_HINT}\n[MainThread] abc'
        )


class TestRejectLogFileWrites:
    """logger.reject_log_file_writes() records the writes and raises at exit."""

    def test_a_write_fails_the_block_and_leaves_the_log_file_untouched(self, fs):
        """The line is reported with the capture hint, no log file is written."""
        log_file = LogWriter().file

        with pytest.raises(LogFileWriteError) as excinfo:
            with logger.reject_log_file_writes():
                logger.info('written line')

        message = str(excinfo.value)
        assert CAPTURE_HINT in message
        assert '[MainThread]' in message
        assert 'written line' in message
        assert not log_file.exists()

    def test_a_captured_log_does_not_fail(self, fs):
        """A logger captured by mock_capture_writer() writes no log file."""
        with logger.reject_log_file_writes():
            with logger.mock_capture_writer() as capture:
                logger.info('captured line')

        assert capture.concat() == 'INFO | captured line\n'

    def test_a_muted_file_target_does_not_fail(self, fs):
        """A muted file target drops its lines without touching the log file."""
        with pytest.raises(LogFileWriteError) as excinfo:
            with logger.reject_log_file_writes():
                logger.mute(fd=True)
                try:
                    logger.info('muted line')
                finally:
                    logger.mute_clear()
                # mute_clear() restores the guard of the block
                logger.info('after mute')

        message = str(excinfo.value)
        assert 'muted line' not in message
        assert 'after mute' in message

    def test_a_write_of_another_thread_fails_the_block(self, fs):
        """A worker thread is reported by name, the thread itself does not raise."""
        name = 'log-writer-thread'

        def write_in_thread():
            logger.info('from the thread')

        with pytest.raises(LogFileWriteError) as excinfo:
            with logger.reject_log_file_writes():
                thread = threading.Thread(target=write_in_thread, name=name)
                thread.start()
                thread.join()

        message = str(excinfo.value)
        assert f'[{name}]' in message
        assert 'from the thread' in message

    def test_close_fd_inside_the_block_keeps_the_guard(self, fs):
        """The fd reset of the fake filesystem fixture does not drop the guard."""
        with pytest.raises(LogFileWriteError) as excinfo:
            with logger.reject_log_file_writes():
                LogWriter().close_fd()
                logger.info('after close_fd')

        assert 'after close_fd' in str(excinfo.value)

    def test_the_cached_fd_is_restored_after_the_block(self):
        """The block leaves the cached fd of the writer as it found it."""
        writer = LogWriter()
        before = writer.__dict__.get('fd')
        with logger.reject_log_file_writes():
            assert writer.__dict__.get('fd') is not before
        assert writer.__dict__.get('fd') is before

    def test_a_nested_block_records_its_own_writes(self):
        """An outer block does not see the writes of an inner block."""
        with pytest.raises(LogFileWriteError) as outer:
            with logger.reject_log_file_writes():
                with pytest.raises(LogFileWriteError) as inner:
                    with logger.reject_log_file_writes():
                        logger.info('inner line')
                logger.info('outer line')

        assert 'inner line' in str(inner.value)
        assert 'inner line' not in str(outer.value)
        assert 'outer line' in str(outer.value)

    def test_a_block_without_writes_does_not_fail(self, fs):
        """A block that wrote nothing exits normally."""
        with logger.reject_log_file_writes():
            pass
