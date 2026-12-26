"""
Testing helpers of the logger: reject the writes to the log file.

A test that logs to the log file pollutes the real log and leaves nothing for
an assertion to check: it should capture the log with
``logger.mock_capture_writer()`` and assert the complete expected log instead.
The helpers here collect the writes of a block and report them at its exit,
from the test thread or from a thread the code under test started.
"""
import contextlib
import threading

CAPTURE_HINT = (
    'test wrote to the log file instead of capturing its logs: wrap the code in '
    '`with logger.mock_capture_writer() as capture:` and assert the complete log '
    'with `capture.concat() == ...`'
)

# Mark of a cached fd that was not present before a rejection block
_MISSING = object()


class LogFileWriteError(AssertionError):
    """A test wrote log lines to the log file instead of capturing them."""


class LogFileWrites:
    """Collect the log file writes of one block, from any thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._records = []

    def add(self, text):
        """
        Record one log line a thread tried to write to the log file.

        Args:
            text (str): Log text that was written
        """
        if not isinstance(text, str):
            text = str(text)
        with self._lock:
            self._records.append((threading.current_thread().name, text))

    def __bool__(self):
        """
        Returns:
            bool: True when the block wrote at least one log line
        """
        with self._lock:
            return bool(self._records)

    def message(self):
        """
        Describe the log lines the block tried to write.

        Returns:
            str: Failure message with the capture hint and the lines by thread
        """
        with self._lock:
            records = list(self._records)
        lines = [CAPTURE_HINT]
        for thread_name, text in records:
            lines.append(f'[{thread_name}] {text.rstrip()}')
        return '\n'.join(lines)


class RejectWriteStream:
    """Log file stream that records writes and leaves the file untouched.

    Only the methods the logger calls on the log file stream are provided:
    write, flush and close.
    """

    def __init__(self, writes):
        """
        Args:
            writes (LogFileWrites): Collector of the writes
        """
        self._writes = writes

    def write(self, text):
        """
        Record the write and drop it, the log file stays untouched.

        Args:
            text (str): Log text the test tried to write

        Returns:
            int: Number of characters, like a file write
        """
        self._writes.add(text)
        return len(text)

    def flush(self):
        """
        Nothing was written, there is nothing to flush.
        """

    def close(self):
        """
        Nothing was opened, there is nothing to close.
        """


@contextlib.contextmanager
def reject_log_file_writes(writer=None):
    """
    Record every write the block makes to the log file and fail at its exit.

    The cached fd of the LogWriter is replaced with a stream that records the
    lines, so the real log file is never written for them. Each line carries
    the name of the thread that wrote it: a write of a worker thread fails the
    block the same way as a write of the calling thread. A captured logger
    (``logger.mock_capture_writer()``) and a muted file target do not write the
    log file and are not recorded; a close_fd() inside the block (the fake
    filesystem fixture resets the logger this way) keeps the guard in place.

    Args:
        writer (LogWriter | None): Writer to guard, the singleton by default

    Yields:
        None

    Raises:
        LogFileWriteError: At the exit of the block, when it wrote any log
    """
    from alasio.logger.writer import LogWriter

    writer = writer if writer is not None else LogWriter()
    writes = LogFileWrites()
    stream = RejectWriteStream(writes)

    old_fd = writer.__dict__.get('fd', _MISSING)
    old_close_fd = writer.__dict__.get('_close_fd', _MISSING)
    original_close_fd = writer._close_fd

    def close_fd_keeping_guard():
        """Close the cached fd like LogWriter._close_fd, then keep the guard."""
        original_close_fd()
        writer.__dict__['fd'] = stream

    writer.__dict__['fd'] = stream
    writer.__dict__['_close_fd'] = close_fd_keeping_guard
    try:
        yield
    finally:
        if old_close_fd is _MISSING:
            writer.__dict__.pop('_close_fd', None)
        else:
            writer.__dict__['_close_fd'] = old_close_fd
        if old_fd is _MISSING:
            writer.__dict__.pop('fd', None)
        else:
            writer.__dict__['fd'] = old_fd
    if writes:
        raise LogFileWriteError(writes.message())
