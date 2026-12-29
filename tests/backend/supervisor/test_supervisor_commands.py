import io
import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from alasio.backend import supervisor as supervisor_module
from alasio.backend.supervisor import ParentProcessExited, Supervisor, mprint
from alasio.ext import env

pytestmark = [
    pytest.mark.parallel,
]

# A supervisor thread that takes a signal while the print lock is held by the
# same thread: the shape of a CTRL+C that arrives while the line the caller
# reacted to is being printed. It prints HANDLED when the handler got through,
# and hangs silently if the handler needed the lock (a plain Lock cannot be
# re-entered, so a handler that prints would block on it forever).
HOLDING_THE_PRINT_LOCK = """
import signal
from alasio.backend.mpipe.token_supervisor import PRINT_LOCK
from alasio.backend.supervisor import Supervisor

supervisor = Supervisor()

with PRINT_LOCK:
    try:
        supervisor.handle_sigint(signal.SIGINT, None)
    except KeyboardInterrupt:
        # inside the lock on purpose: the handler must not need it released
        print('HANDLED', flush=True)
"""


@pytest.fixture(autouse=True)
def no_electron_host(monkeypatch):
    """
    Keep the electron switch out of the test process.

    A supervisor reads ALASIO_APP_ELECTRON_PID at construction: a value
    inherited from the environment of the test runner would put every
    supervisor of this worker into electron mode (token announcements on
    stdout), which the tests do not expect. TestElectronMode sets its own
    value after this fixture ran.
    """
    monkeypatch.delenv('ALASIO_APP_ELECTRON_PID', raising=False)


def child_env():
    """
    Environment of a child interpreter that imports the checkout

    Returns:
        dict: Environment with the project root on PYTHONPATH
    """
    process_env = os.environ.copy()
    root = str(env.ALASIO_ROOT)
    existing = process_env.get('PYTHONPATH')
    process_env['PYTHONPATH'] = root + (os.pathsep + existing if existing else '')
    return process_env


class _StopRun(BaseException):
    """Ends Supervisor.run() from a stubbed mprint, past the broad except."""


class RunSupervisor(Supervisor):
    """A supervisor run() is allowed to start, with a real backend entry."""

    @staticmethod
    def backend_entry(args):
        pass


@pytest.fixture
def restore_signal_handlers():
    """
    Put the signal handlers of the test process back after the test

    Supervisor.run() installs its own handlers on the process, which would
    otherwise outlive the test and change how the runner answers CTRL+C.
    """
    signals = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == 'win32':
        signals.append(signal.SIGBREAK)
    original = {sig: signal.getsignal(sig) for sig in signals}
    yield
    for sig, handler in original.items():
        signal.signal(sig, handler)


def wait_stdin_listener(supervisor, timeout=2.0):
    """
    Wait until the stdin listener thread of the supervisor is alive

    The listener starts only after the startup timeout (inside recv_loop), so
    polling the predicate with a short interval replaces a fixed sleep and is
    both faster and more robust on a slow machine. The caller still asserts on
    the thread, so a listener that never starts fails loudly.

    Args:
        supervisor (Supervisor): Supervisor under test
        timeout (float): Seconds to wait at most
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        thread = supervisor._stdin_thread
        if thread is not None and thread.is_alive():
            return
        time.sleep(0.01)


@pytest.fixture
def replace_stdin():
    """Replace sys.stdin for the duration of a test."""
    original = sys.stdin

    def _replace(stream):
        sys.stdin = stream

    yield _replace
    sys.stdin = original


class FakeProcess:
    """Minimal stand-in for multiprocessing.Process used in shutdown tests."""

    def __init__(self, alive=True, exit_on_join=True):
        self._alive = alive
        self._exit_on_join = exit_on_join
        self.exitcode = None

    def is_alive(self):
        return self._alive

    def join(self, timeout=None):
        if self._exit_on_join:
            self._alive = False

    def terminate(self):
        self._alive = False

    def kill(self):
        self._alive = False


def fake_stdin_from_pipe(data=b''):
    """
    Create a fake stdin backed by a real OS pipe.

    BytesIO has no fileno(), while the stdin listener needs a real handle for
    msvcrt.get_osfhandle() / multiprocessing.connection.wait().

    Note: the caller must close the returned write fd after writing all data,
    so the listener sees EOF and never blocks on a readline.

    Args:
        data (bytes): Initial content written to the pipe

    Returns:
        tuple[io.TextIOWrapper, int]: Fake stdin stream and the write fd
    """
    read_fd, write_fd = os.pipe()
    if data:
        os.write(write_fd, data)
    return os.fdopen(read_fd, 'r', encoding='utf-8'), write_fd


class BrokenStdout:
    """
    A stdout whose pipe has no reader left (the host process died).

    Writing to a broken pipe raises OSError on Windows and BrokenPipeError
    (an OSError subclass) on POSIX.
    """

    def write(self, data):
        raise OSError(22, 'Invalid argument')

    def flush(self):
        raise OSError(22, 'Invalid argument')


def make_supervisor_with_pipe():
    """
    Create a Supervisor with a real pipe attached as parent_conn.

    Returns:
        tuple[Supervisor, PipeConnection]: supervisor and the child end of the pipe
    """
    parent_conn, child_conn = multiprocessing.Pipe()
    supervisor = Supervisor()
    supervisor.parent_conn = parent_conn
    return supervisor, child_conn


def recv_with_timeout(conn, timeout=2.0):
    """
    Receive a message from a pipe with a timeout.

    Args:
        conn (PipeConnection): Pipe to receive from
        timeout (float): Timeout in seconds. Defaults to 2.0.

    Returns:
        bytes: The received message
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if conn.poll(timeout=0.05):
            return conn.recv_bytes()
    pytest.fail('no message received on pipe')


class TestBrokenStdout:
    """
    The host process owns the read end of the supervisor's stdout pipe: its
    death breaks stdout and stdin at the same time. A logging failure must
    never prevent the parent-death shutdown.
    """

    def test_mprint_does_not_raise(self, monkeypatch):
        monkeypatch.setattr(sys, 'stdout', BrokenStdout())

        mprint('parent process exited')

    def test_mprint_with_leading_newline_does_not_raise(self, monkeypatch):
        monkeypatch.setattr(sys, 'stdout', BrokenStdout())

        mprint('parent process exited', start='\n')

    def test_mprint_without_stdout_does_not_raise(self, monkeypatch):
        # pythonw has no stdout at all: print raises AttributeError
        monkeypatch.setattr(sys, 'stdout', None)

        mprint('parent process exited')

    def test_mprint_flushes_every_line(self, monkeypatch):
        # The stdout of a supervisor is block buffered while the host reads it
        # through a pipe: a line that is only written sits in that buffer until
        # the interpreter shuts down, and is lost when the process ends
        # abnormally. Each line has to be pushed out on its own.
        written = []

        class RecordingStdout:
            def write(self, text):
                written.append(text)

            def flush(self):
                written.append('FLUSH')

        monkeypatch.setattr(sys, 'stdout', RecordingStdout())

        mprint('loop ended')

        assert written[-1] == 'FLUSH'
        assert 'loop ended' in ''.join(written[:-1])

    def test_stdin_eof_flags_shutdown_with_broken_stdout(self, replace_stdin, monkeypatch):
        # Electron dying breaks stdin and stdout together: the EOF branch
        # must still flag the shutdown even though its log line cannot be
        # written. Before the fix the OSError killed the listener thread
        # before _stdin_eof was set, so the supervisor never exited.
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        monkeypatch.setattr(sys, 'stdout', BrokenStdout())
        supervisor, _ = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert supervisor._stdin_eof.is_set()


class TestRestartDelay:
    """The supervisor must not respawn a backend after the host is gone."""

    def test_parent_death_during_restart_delay_stops_the_loop(self, replace_stdin, monkeypatch):
        import signal

        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor = Supervisor()
        supervisor.backend_entry = staticmethod(lambda args: None)
        supervisor.restart_delay = 0.5

        keepalive = []
        spawned = []

        def fake_start_backend(args):
            spawned.append(1)
            supervisor.process = FakeProcess(alive=True, exit_on_join=True)
            # run()'s cleanup() closed the pipe; restore it like a real
            # spawn would, so the loop can continue. Keep the child end
            # referenced: closing it breaks the duplex pipe on Windows.
            parent, child = multiprocessing.Pipe()
            supervisor.parent_conn = parent
            keepalive.append(child)

        monkeypatch.setattr(supervisor, 'start_backend', fake_start_backend)
        # The backend exits successfully right away, so the only reason to
        # reach start_backend again is the automatic restart delay.
        monkeypatch.setattr(supervisor, 'recv_loop', lambda: True)
        monkeypatch.setattr(supervisor, 'wait_for_backend', lambda: 0)

        # The fake start_backend does not manage the listener (the real one
        # restarts it after the backend announces command:spawned), so start
        # it once up front.
        listener = supervisor.start_stdin_listener()
        assert listener.is_alive()

        def parent_dies():
            # Close the write end once the loop reached the restart delay
            deadline = time.time() + 2
            while time.time() < deadline:
                if supervisor.restart_times:
                    break
                time.sleep(0.01)
            os.close(write_fd)

        killer = threading.Thread(target=parent_dies, daemon=True)
        killer.start()
        try:
            supervisor.run([])
        finally:
            # run() installs custom signal handlers, restore the defaults
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if sys.platform == 'win32':
                signal.signal(signal.SIGBREAK, signal.SIG_DFL)

        killer.join(timeout=2)
        assert supervisor._stdin_eof.is_set()
        # No second spawn: the host died during the delay
        assert len(spawned) == 1


class TestStartStdinListener:
    """Tests for Supervisor.start_stdin_listener."""

    def test_forwards_command_stop(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe(b'command:stop\n')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert recv_with_timeout(child_conn) == b'command:stop'
        assert supervisor.stop_requested is True

    def test_forwards_crlf_line_ending(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe(b'command:stop\r\n')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert recv_with_timeout(child_conn) == b'command:stop'

    def test_discards_unknown_input(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe(b'hello world\nrandom text\n')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        # The pipe preserves order, so the first message the listener forwards
        # must be the known command written after the two unknown lines: a
        # forwarded "hello world" would come out first and fail the assert
        os.write(write_fd, b'command:set_lang:zh-CN\n')
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-CN'
        assert not child_conn.poll()
        assert supervisor.stop_requested is False
        assert thread.is_alive()

        supervisor.stop_stdin_listener()
        assert not thread.is_alive()
        os.close(write_fd)

    def test_mixed_input_forwards_only_known(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe(b'unknown\ncommand:stop\nignored\n')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert recv_with_timeout(child_conn) == b'command:stop'
        # the listener has exited: nothing more can arrive
        assert not child_conn.poll()

    def test_stdin_eof_triggers_shutdown(self, replace_stdin):
        # Closing stdin on a pipe means the parent process (Electron) is
        # gone: the listener flags the main loop, it does not send the
        # stop itself (graceful_shutdown owns the stop command)
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        # the listener has exited: nothing more can arrive
        assert not child_conn.poll()
        assert supervisor.stop_requested is False
        assert supervisor._stdin_eof.is_set()

    def test_stdin_eof_trailing_stop_line(self, replace_stdin):
        # A trailing command:stop without a newline is handled first; the
        # EOF branch is never reached, so _stdin_eof stays unset
        stream, write_fd = fake_stdin_from_pipe(b'command:stop')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert recv_with_timeout(child_conn) == b'command:stop'
        assert supervisor.stop_requested is True
        assert supervisor._stdin_eof.is_set() is False

    def test_stdin_eof_trailing_unknown_line(self, replace_stdin):
        # A trailing non-stop line is forwarded first, then EOF flags the
        # parent-death shutdown (without sending a stop itself)
        stream, write_fd = fake_stdin_from_pipe(b'command:set_lang:zh-CN')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-CN'
        # the listener has exited: nothing more can arrive
        assert not child_conn.poll()
        assert supervisor.stop_requested is False
        assert supervisor._stdin_eof.is_set()

    def test_stdin_eof_non_pipe_ignored(self, replace_stdin):
        # EOF on non-pipe stdin (console/redirected file) must not trigger
        # the parent-death shutdown: only pipe stdin has that semantics
        stream = open(os.devnull, 'r', encoding='utf-8')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        # the listener has exited: nothing more can arrive
        assert not child_conn.poll()
        assert supervisor.stop_requested is False
        assert supervisor._stdin_eof.is_set() is False

    def test_no_stdin(self, replace_stdin):
        # sys.stdin may be None (e.g. pythonw), listener should exit silently
        replace_stdin(None)
        supervisor, _ = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()

    def test_no_parent_conn(self, replace_stdin):
        # Backend not started yet, stop command sets the flag without forwarding
        stream, write_fd = fake_stdin_from_pipe(b'command:stop\n')
        replace_stdin(stream)
        supervisor = Supervisor()
        os.close(write_fd)

        thread = supervisor.start_stdin_listener()
        thread.join(timeout=2)

        assert not thread.is_alive()
        assert supervisor.stop_requested is True

    def test_start_returns_none_when_running(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, _ = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        assert supervisor.start_stdin_listener() is None
        assert thread.is_alive()

        # EOF lets the listener exit, then stop cleans up the state
        os.close(write_fd)
        thread.join(timeout=2)
        supervisor.stop_stdin_listener()
        assert not thread.is_alive()
        assert supervisor._stdin_thread is None

    def test_stop_stdin_listener(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, _ = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        assert thread.is_alive()

        # EOF lets the listener exit, stop joins it and clears the state
        os.close(write_fd)
        supervisor.stop_stdin_listener()

        assert not thread.is_alive()
        assert supervisor._stdin_thread is None


class TestStdinListenerPartialLine:
    """A line without its newline yet must be buffered, never block the listener."""

    def test_partial_line_completed_later(self, replace_stdin):
        # The listener reads whatever the pipe has (no blocking readline): the
        # first half of a line is kept until the rest arrives, then the whole
        # command is forwarded
        stream, write_fd = fake_stdin_from_pipe(b'command:set_l')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        # completing the line is the event: only a listener that read the first
        # half can forward the whole command
        os.write(write_fd, b'ang:zh-CN\n')
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-CN'
        assert thread.is_alive()

        supervisor.stop_stdin_listener()

        assert not thread.is_alive()
        assert supervisor._stdin_thread is None
        os.close(write_fd)

    def test_stop_while_pipe_partially_written(self, replace_stdin):
        # A dangling partial line used to block readline() forever; the stop
        # must still exit the listener
        stream, write_fd = fake_stdin_from_pipe(b'command:set_lang:zh-CN\ncommand:st')
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()

        thread = supervisor.start_stdin_listener()
        # the complete line proves the listener is running; the partial line
        # after it is still buffered when the stop arrives
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-CN'
        supervisor.stop_stdin_listener()

        assert not thread.is_alive()
        assert supervisor._stdin_thread is None
        os.close(write_fd)


class TestRunStopsListener:
    """Supervisor.run() must stop the stdin listener before returning."""

    def test_stops_listener_on_exit(self, replace_stdin, monkeypatch):
        import signal

        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor = Supervisor()
        supervisor.backend_entry = staticmethod(lambda args: None)

        # Listener running, as if a previous backend had started
        thread = supervisor.start_stdin_listener()
        assert thread.is_alive()

        def fake_start_backend(args):
            raise KeyboardInterrupt

        monkeypatch.setattr(supervisor, 'start_backend', fake_start_backend)

        try:
            supervisor.run([])
        finally:
            # run() installs custom signal handlers, restore the defaults
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if sys.platform == 'win32':
                signal.signal(signal.SIGBREAK, signal.SIG_DFL)

        assert not thread.is_alive()
        assert supervisor._stdin_thread is None
        os.close(write_fd)

    def test_run_parent_death_shuts_down(self, replace_stdin, monkeypatch):
        import signal

        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.backend_entry = staticmethod(lambda args: None)
        supervisor.startup_timeout = 0.3
        supervisor.graceful_shutdown_timeout = 0.5

        def fake_start_backend(args):
            # A backend that never exits on its own: shutdown must fall
            # back to force kill
            supervisor.process = FakeProcess(alive=True, exit_on_join=False)
            # run()'s cleanup() closed the pipe; restore it like a real
            # spawn would, so recv_loop can run. Keep the child end
            # referenced: closing it breaks the duplex pipe on Windows.
            parent, child = multiprocessing.Pipe()
            supervisor.parent_conn = parent
            keepalive.append(child)

        keepalive = []
        monkeypatch.setattr(supervisor, 'start_backend', fake_start_backend)

        # Simulate the parent dying once the stdin listener is up
        def parent_dies_later():
            deadline = time.time() + 2
            while time.time() < deadline:
                thread = supervisor._stdin_thread
                if thread is not None and thread.is_alive():
                    break
                time.sleep(0.05)
            os.close(write_fd)

        killer = threading.Thread(target=parent_dies_later, daemon=True)
        killer.start()
        try:
            supervisor.run([])
        finally:
            # run() installs custom signal handlers, restore the defaults
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if sys.platform == 'win32':
                signal.signal(signal.SIGBREAK, signal.SIG_DFL)

        killer.join(timeout=2)
        assert supervisor._stdin_eof.is_set()
        # graceful shutdown timed out (backend never exits), force killed
        assert supervisor.process is None
        assert supervisor._stdin_thread is None


class TestRecvLoopStartsListener:
    """Tests for recv_loop starting the stdin listener after startup."""

    def test_starts_listener_after_startup(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        supervisor.startup_timeout = 0.3

        result = {}

        def run_recv_loop():
            result['ok'] = supervisor.recv_loop()

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # after startup timeout, the stdin listener should be running
        wait_stdin_listener(supervisor)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # close the child end of the pipe, recv_loop hits EOF and returns
        child_conn.close()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['ok'] is True

        os.close(write_fd)
        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None

    def test_first_message_starts_listener_before_timeout(self, replace_stdin):
        """
        The first backend message (command:started) must end the startup
        window immediately: the stdin listener starts long before
        startup_timeout would elapse, so a command:stop written right
        after the backend came up is never left unread.
        """
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        # startup window far longer than the test run: only the backend's
        # startup message can end it in time
        supervisor.startup_timeout = 30

        result = {}

        def run_recv_loop():
            result['ok'] = supervisor.recv_loop()

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # the backend announces pipe readiness
        child_conn.send_bytes(b'command:started')

        deadline = time.time() + 2
        while time.time() < deadline:
            if supervisor._stdin_thread is not None and supervisor._stdin_thread.is_alive():
                break
            time.sleep(0.05)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # close the child end of the pipe, recv_loop hits EOF and returns
        child_conn.close()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['ok'] is True

        os.close(write_fd)
        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None

    def test_spawned_message_starts_listener_without_ending_window(self, replace_stdin):
        """
        command:spawned must start the stdin listener immediately but must
        NOT end the startup window: a backend crash after the spawn
        announcement (e.g. a bind conflict during startup) still counts as
        a startup failure, so recv_loop returns False on EOF.
        """
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        # startup window far longer than the test run: only a real
        # startup confirmation message can end it
        supervisor.startup_timeout = 30

        result = {}

        def run_recv_loop():
            result['ok'] = supervisor.recv_loop()

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # the backend child announces its spawn completion
        child_conn.send_bytes(b'command:spawned')

        deadline = time.time() + 2
        while time.time() < deadline:
            if supervisor._stdin_thread is not None and supervisor._stdin_thread.is_alive():
                break
            time.sleep(0.05)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # backend crashes before any startup confirmation: the window is
        # still open, so this is a startup failure (no restart loop)
        child_conn.close()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['ok'] is False

        os.close(write_fd)
        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None

    def test_spawned_then_confirmation_ends_window(self, replace_stdin):
        """
        After command:spawned started the listener, a real startup
        confirmation message (e.g. command:started after the listeners
        bound) must still end the startup window: a later crash is then a
        normal crash, not a startup failure.
        """
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        supervisor.startup_timeout = 30

        result = {}

        def run_recv_loop():
            result['ok'] = supervisor.recv_loop()

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # spawn announcement, then the real startup confirmation
        child_conn.send_bytes(b'command:spawned')
        child_conn.send_bytes(b'command:started')

        deadline = time.time() + 2
        while time.time() < deadline:
            if supervisor._stdin_thread is not None and supervisor._stdin_thread.is_alive():
                break
            time.sleep(0.05)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # backend exits after the window was confirmed: a normal exit, so
        # recv_loop reports startup success (run() would restart it)
        child_conn.close()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['ok'] is True

        os.close(write_fd)
        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None

    def test_parent_exit_inside_startup_window_raises(self, replace_stdin):
        """
        stdin EOF while recv_loop is still inside the startup window (the
        backend sent command:spawned, so the listener is already running,
        but no startup confirmation arrived yet) must raise
        ParentProcessExited immediately: the EOF must not wait out the
        startup window to be acted on.
        """
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        # startup window far longer than the test run: only the stdin EOF
        # check can end the wait in time
        supervisor.startup_timeout = 30

        result = {}

        def run_recv_loop():
            try:
                supervisor.recv_loop()
            except ParentProcessExited as e:
                result['raised'] = type(e).__name__
            else:
                result['raised'] = None

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # the backend child announces its spawn completion: the listener
        # starts inside the startup window
        child_conn.send_bytes(b'command:spawned')

        deadline = time.time() + 2
        while time.time() < deadline:
            if supervisor._stdin_thread is not None and supervisor._stdin_thread.is_alive():
                break
            time.sleep(0.05)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # parent (Electron) dies while the backend is still starting:
        # close the stdin write end; the backend pipe stays open
        os.close(write_fd)
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['raised'] == 'ParentProcessExited'
        assert supervisor._stdin_eof.is_set()

        child_conn.close()
        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None

    def test_recv_loop_raises_on_parent_exit(self, replace_stdin):
        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, child_conn = make_supervisor_with_pipe()
        supervisor.startup_timeout = 0.3

        result = {}

        def run_recv_loop():
            try:
                supervisor.recv_loop()
            except ParentProcessExited as e:
                result['raised'] = type(e).__name__
            else:
                result['raised'] = None

        thread = threading.Thread(target=run_recv_loop, daemon=True)
        thread.start()

        # after startup timeout, the stdin listener should be running
        wait_stdin_listener(supervisor)
        assert supervisor._stdin_thread is not None
        assert supervisor._stdin_thread.is_alive()

        # parent death: close the stdin write end
        os.close(write_fd)
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert result['raised'] == 'ParentProcessExited'
        assert supervisor._stdin_eof.is_set()
        # the listener only flags the shutdown, it does not send stop
        assert not child_conn.poll()

        supervisor.stop_stdin_listener()
        assert supervisor._stdin_thread is None


class TestBackendProcessPickle:
    """The Supervisor instance must never be pickled into the backend child."""

    def test_process_args_carry_no_supervisor_instance(self):
        from alasio.backend.entry import backend_process_entry

        ctx = multiprocessing.get_context('spawn')
        parent_conn, child_conn = ctx.Pipe()
        process = ctx.Process(
            target=backend_process_entry,
            args=(child_conn, ['--port', '22267'], Supervisor.backend_entry, ()),
        )

        # The backend entry must be a plain function, not a bound method: a
        # bound method would carry the Supervisor instance (with its
        # threading.Event) into the pickled child payload.
        entry = process._args[2]
        assert callable(entry)
        assert getattr(entry, '__self__', None) is None

        child_conn.close()
        parent_conn.close()

    def test_crashed_backend_exits_nonzero(self):
        """An unexpected backend error must not exit like a normal shutdown"""
        from alasio.backend.entry import backend_process_entry

        ctx = multiprocessing.get_context('spawn')
        parent_conn, child_conn = ctx.Pipe()
        process = ctx.Process(
            target=backend_process_entry,
            # int([]) raises TypeError: the child entry answers an error
            args=(child_conn, [], int, ()),
        )
        process.start()
        child_conn.close()
        try:
            process.join(timeout=30)
            assert process.exitcode == 1
        finally:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
            parent_conn.close()

    def test_backend_supervisor_entry_is_plain_function(self):
        """
        BackendWithSupervisor.backend_entry must stay a plain function when
        accessed through an instance: a plain function assigned as a class
        attribute is looked up as a bound method, and pickling the bound
        method would carry the Supervisor instance (with its _thread.lock
        fields) into the backend child.
        """
        import pickle

        from alasio.backend.backend import BackendWithSupervisor

        entry = BackendWithSupervisor().backend_entry
        assert callable(entry)
        assert getattr(entry, '__self__', None) is None
        assert entry.__module__ == 'alasio.backend.entry'
        # the entry must survive pickling without pulling the supervisor instance
        pickle.dumps(entry)

    def test_supervisor_instance_not_picklable(self):
        # threading.Event contains a lock, so the Supervisor instance itself
        # cannot be pickled. This documents why the process target must stay a
        # module-level function carrying no instance reference.
        import pickle

        with pytest.raises(Exception):
            pickle.dumps(Supervisor())


class TestStartBackendStopsListener:
    """The stdin listener must be fully stopped while spawning a backend."""

    def test_listener_stopped_during_spawn(self, replace_stdin, monkeypatch):
        import multiprocessing.process as mp_process

        stream, write_fd = fake_stdin_from_pipe()
        replace_stdin(stream)
        supervisor, _ = make_supervisor_with_pipe()

        # listener running, as if a previous backend were still alive
        thread = supervisor.start_stdin_listener()
        assert thread.is_alive()

        observed = {}

        def recording_start(self):
            observed['listener_alive'] = (
                supervisor._stdin_thread is not None and supervisor._stdin_thread.is_alive()
            )
            observed['stop_set'] = supervisor._stdin_stop.is_set()
            # do not actually spawn a child process

        monkeypatch.setattr(mp_process.BaseProcess, 'start', recording_start)
        supervisor.start_backend([])

        # spawn happens with the listener fully stopped...
        assert observed['listener_alive'] is False
        assert observed['stop_set'] is True
        # ...and it stays stopped until recv_loop restarts it after startup
        assert supervisor._stdin_thread is None

        os.close(write_fd)


class TestHandleStdinLine:
    """Tests for Supervisor._handle_stdin_line."""

    def test_command_stop_forwards_and_stops(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:stop\n') is True
        assert supervisor.stop_requested is True
        assert recv_with_timeout(child_conn) == b'command:stop'

    def test_command_stop_crlf(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:stop\r\n') is True
        assert recv_with_timeout(child_conn) == b'command:stop'

    def test_command_stop_no_parent_conn(self):
        supervisor = Supervisor()

        assert supervisor._handle_stdin_line(b'command:stop') is True
        assert supervisor.stop_requested is True

    def test_command_stop_broken_pipe_still_stops(self):
        supervisor, child_conn = make_supervisor_with_pipe()
        child_conn.close()

        assert supervisor._handle_stdin_line(b'command:stop\n') is True
        assert supervisor.stop_requested is True

    def test_unknown_line_ignored(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'garbage\n') is False
        assert supervisor.stop_requested is False
        assert not child_conn.poll()

    def test_line_with_surrounding_spaces(self):
        supervisor, _ = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'  command:stop  \n') is True
        assert supervisor.stop_requested is True

    def test_command_set_lang_forwards_without_stopping(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_lang:zh-CN\n') is False
        assert supervisor.stop_requested is False
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-CN'

    def test_command_set_lang_system_forwards(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_lang:system\n') is False
        assert supervisor.stop_requested is False
        assert recv_with_timeout(child_conn) == b'command:set_lang:system'

    def test_command_set_theme_forwards_without_stopping(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_theme:dark\n') is False
        assert supervisor.stop_requested is False
        assert recv_with_timeout(child_conn) == b'command:set_theme:dark'

    def test_command_set_lang_crlf(self):
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_lang:zh-TW\r\n') is False
        assert recv_with_timeout(child_conn) == b'command:set_lang:zh-TW'

    def test_command_set_lang_no_parent_conn(self):
        supervisor = Supervisor()

        # Without a backend the command is dropped, the listener keeps running
        assert supervisor._handle_stdin_line(b'command:set_lang:zh-CN') is False
        assert supervisor.stop_requested is False

    def test_command_set_lang_broken_pipe_still_continues(self):
        supervisor, child_conn = make_supervisor_with_pipe()
        child_conn.close()

        # Broken pipe must not raise; the listener keeps running
        assert supervisor._handle_stdin_line(b'command:set_lang:zh-CN\n') is False
        assert supervisor.stop_requested is False

    def test_command_set_lang_unknown_value_still_forwards(self):
        # The supervisor forwards verbatim without validating the value:
        # validation belongs to the backend (which can be updated without
        # touching the supervisor).
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_lang:fr-FR\n') is False
        assert recv_with_timeout(child_conn) == b'command:set_lang:fr-FR'

    def test_any_command_prefix_forwards(self):
        # Any command:* line is forwarded verbatim, the backend owns the
        # semantics; the listener keeps running
        supervisor, child_conn = make_supervisor_with_pipe()

        assert supervisor._handle_stdin_line(b'command:set_font:big\n') is False
        assert supervisor.stop_requested is False
        assert recv_with_timeout(child_conn) == b'command:set_font:big'

    def test_command_prefix_broken_pipe_still_continues(self):
        supervisor, child_conn = make_supervisor_with_pipe()
        child_conn.close()

        # Broken pipe must not raise; the listener keeps running
        assert supervisor._handle_stdin_line(b'command:set_font:big\n') is False
        assert supervisor.stop_requested is False


class TestHandleSigint:
    """
    Tests for Supervisor.handle_sigint.

    The handler is installed by run() before the first backend is spawned, so a
    CTRL+C that arrives once the supervisor prints anything about that backend
    reaches it. What it must never do is write: it runs in the thread that took
    the signal, usually inside the stdout write() that signal interrupted, so a
    log line here re-enters the same thread's buffer and replaces the
    KeyboardInterrupt with a RuntimeError. run() prints the shutdown lines
    instead.
    """

    def test_first_signal_asks_for_a_graceful_shutdown(self):
        """The first CTRL+C raises into the main loop."""
        supervisor = Supervisor()

        with pytest.raises(KeyboardInterrupt):
            supervisor.handle_sigint(signal.SIGINT, None)

        assert supervisor.sigint_count == 1
        assert supervisor._signal_name() == 'SIGINT'

    def test_the_handler_writes_nothing(self, monkeypatch):
        """
        No CTRL+C press may be logged from the handler.

        On POSIX the handler is called from PyErr_CheckSignals() while the
        interrupted thread still holds the buffered stdout lock, so a print
        here raises "reentrant call inside <_io.BufferedWriter>" and replaces
        the KeyboardInterrupt: the supervisor then reports an unexpected error
        and skips graceful_shutdown. That is the failure that made
        py3.8 / ubuntu-22.04 time out in test_supervisor.
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        for _ in range(3):
            try:
                supervisor.handle_sigint(signal.SIGTERM, None)
            except KeyboardInterrupt:
                pass

        assert supervisor.sigint_count == 3
        assert capture.logs == []
        assert supervisor._signal_name() == 'SIGTERM'

    def test_the_signal_is_handled_while_the_thread_holds_the_print_lock(self):
        """
        A signal that lands while the thread is inside mprint() is handled.

        The handler runs in the thread that took the signal. If that thread is
        already inside mprint() -- printing the very line the test reacted to
        -- a handler that logs would need the print lock that same thread
        holds: with a plain Lock it blocks on itself, KeyboardInterrupt is
        never raised and the supervisor hangs with no further output instead of
        shutting down. The handler therefore takes no lock at all.

        A fresh interpreter runs the case: the hazard is a deadlock that holds
        the shared print lock forever, and a hung thread in the test process
        would block the report of every later test instead of failing one.
        """
        proc = subprocess.run(
            [sys.executable, '-c', HOLDING_THE_PRINT_LOCK],
            cwd=str(env.ALASIO_ROOT),
            env=child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )

        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip().splitlines()[-1] == 'HANDLED'

    def test_the_second_signal_asks_for_a_force_kill(self):
        """The second CTRL+C raises again, so the shutdown path force kills."""
        supervisor = Supervisor()

        with pytest.raises(KeyboardInterrupt):
            supervisor.handle_sigint(signal.SIGINT, None)
        with pytest.raises(KeyboardInterrupt):
            supervisor.handle_sigint(signal.SIGINT, None)

        assert supervisor.sigint_count == 2

    def test_a_further_signal_is_ignored(self):
        """A third CTRL+C must not raise: the shutdown is already running."""
        supervisor = Supervisor()
        supervisor.sigint_count = 2

        supervisor.handle_sigint(signal.SIGINT, None)

        assert supervisor.sigint_count == 3


class TestRunSignalHandlers:
    """
    The order run() prints its first line and installs its signal handlers.

    "Running on PID:" is the line the host (and a user watching the console)
    reacts to. Whoever reacts to it may send CTRL+C immediately, so the handler
    has to be installed before it is printed, and the line has to be printed
    where the handler's exception is caught.
    """

    def test_the_pid_line_is_printed_with_the_handlers_installed(self, monkeypatch, restore_signal_handlers):
        """A signal right after the line finds the supervisor's own handler."""
        supervisor = RunSupervisor()
        observed = {}

        def fake_mprint(*args, start=''):
            text = ' '.join(str(arg) for arg in args)
            if text.startswith('Running on PID:'):
                observed['sigint'] = signal.getsignal(signal.SIGINT)
                observed['sigterm'] = signal.getsignal(signal.SIGTERM)
                raise _StopRun

        monkeypatch.setattr(supervisor_module, 'mprint', fake_mprint)

        with pytest.raises(_StopRun):
            supervisor.run([])

        assert observed['sigint'].__func__ is Supervisor.handle_sigint
        assert observed['sigint'].__self__ is supervisor
        assert observed['sigterm'].__func__ is Supervisor.handle_sigint

    def test_a_signal_right_after_the_pid_line_shuts_down_gracefully(
        self, monkeypatch, restore_signal_handlers
    ):
        """
        The line is printed inside the try, so CTRL+C right after it takes the
        graceful shutdown path instead of escaping run() as a bare
        KeyboardInterrupt (a traceback and a non-zero exit, no shutdown)
        """
        supervisor = RunSupervisor()
        lines = []

        def fake_mprint(*args, start=''):
            text = f'{start}' + ' '.join(str(arg) for arg in args)
            lines.append(text)
            if text.startswith('Running on PID:'):
                # what the installed handler does when the signal arrives here
                supervisor.handle_sigint(signal.SIGINT, None)

        monkeypatch.setattr(supervisor_module, 'mprint', fake_mprint)

        supervisor.run([])

        assert supervisor.sigint_count == 1
        # The shutdown is reported by run(), not by the handler: the interrupt
        # arrives inside a stdout write() on POSIX, where a print would replace
        # it with a reentrant-write error
        assert any('Received SIGINT, initiating graceful shutdown' in line for line in lines)
        assert lines[-1].endswith('Supervisor loop ended')


class _BufferedWriteHook(io.RawIOBase):
    """
    A raw stream that runs a callable from inside one of its writes.

    That is where a POSIX signal handler lands when the signal interrupts a
    buffered stdout write: CPython calls the handler from PyErr_CheckSignals()
    while the BufferedWriter that is flushing still holds its lock in the same
    thread. Entering the state through the raw stream keeps it on the calling
    thread, so the case needs no signal that has to interrupt a syscall.
    """

    def __init__(self):
        super().__init__()
        # Callable that runs inside the next write, once
        self.hook = None
        # Bytes handed to the stream, to tell whether the handler flushed any
        self.written = 0

    def writable(self):
        return True

    def write(self, data):
        self.written += len(data)
        if self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        return len(data)


class TestSignalDuringStdoutWrite:
    """
    The signal context that broke the shutdown on py3.8 / ubuntu-22.04.

    A supervisor blocked in a buffered stdout write takes the signal inside
    that write: CPython calls the handler from PyErr_CheckSignals() while the
    thread still holds the buffer lock, so a handler that writes there
    re-enters the buffer and raises "reentrant call inside
    <_io.BufferedWriter>" in place of the KeyboardInterrupt it meant to raise.
    A signal inside a blocked write only exists on POSIX, and whether the write
    is interrupted at all is up to the runner, so the state is entered here on
    the calling thread instead: the raw stream of this stdout runs the handler
    while the buffer is being flushed.
    """

    def test_a_handler_inside_a_buffered_write_still_raises(self, monkeypatch):
        """
        The interrupt survives the write it lands in.

        An empty write to the same buffer raises only for the thread that owns
        its lock, so reaching that error from the handler proves the state is
        the one a signal inside a buffered write creates. The handler must then
        raise KeyboardInterrupt without writing anything: a write of its own
        would re-enter the buffer the interrupted thread holds, and the
        shutdown would be lost to that error.
        """

        class CountingStdout(io.TextIOWrapper):
            """A stdout that counts its writes, a short one never raises by itself"""

            def __init__(self, buffer):
                super().__init__(buffer, encoding='utf-8')
                self.writes = 0

            def write(self, text):
                self.writes += 1
                return super().write(text)

        raw = _BufferedWriteHook()
        buffer = io.BufferedWriter(raw)
        stdout = CountingStdout(buffer)
        monkeypatch.setattr(sys, 'stdout', stdout)
        supervisor = Supervisor()
        observed = {}

        def hook():
            with pytest.raises(RuntimeError, match='reentrant call'):
                buffer.write(b'')
            observed['written'] = raw.written
            observed['writes'] = stdout.writes
            supervisor.handle_sigint(signal.SIGINT, None)

        raw.hook = hook

        with pytest.raises(KeyboardInterrupt):
            stdout.write('x' * (2 * io.DEFAULT_BUFFER_SIZE))

        # The handler wrote nothing and flushed nothing: the bytes and the
        # writes the stdout had when the handler ran are all it ever saw
        assert stdout.writes == observed['writes']
        assert raw.written == observed['written']
        assert supervisor.sigint_count == 1
        assert supervisor._signal_name() == 'SIGINT'


class TestHandleBackendMessage:
    """Tests for Supervisor.handle_backend_message."""

    def test_command_stop_raises_keyboard_interrupt(self):
        supervisor = Supervisor()
        with pytest.raises(KeyboardInterrupt):
            supervisor.handle_backend_message(b'command:stop')
        assert supervisor.sigint_count == 1

    def test_restart_sets_flag(self):
        supervisor = Supervisor()
        supervisor.handle_backend_message(b'command:restart')
        assert supervisor.restart_requested is True

    def test_unknown_message_logs_warning(self, monkeypatch):
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'unknown')

        assert capture.any_contains("Unknown command from backend: b'unknown'")
        assert supervisor.sigint_count == 0
        assert supervisor.restart_requested is False

    def test_command_started_ignored_silently(self, monkeypatch):
        """
        command:started (backend pipe readiness announcement) must not be
        treated as an unknown command, must not stop or restart anything
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:started')

        assert not capture.any_contains('Unknown command')
        assert supervisor.sigint_count == 0
        assert supervisor.stop_requested is False
        assert supervisor.restart_requested is False

    def test_command_spawned_ignored_silently(self, monkeypatch):
        """
        command:spawned arriving after the startup window ended (recv_loop
        main loop) must not be treated as an unknown command or change
        any state: the stdin listener was already started when the window
        closed
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:spawned')

        assert not capture.any_contains('Unknown command')
        assert supervisor.sigint_count == 0
        assert supervisor.stop_requested is False
        assert supervisor.restart_requested is False

    def test_command_resume_stores_credential(self, monkeypatch):
        """
        command:resume:<credential> stores the credential without being
        treated as an unknown command
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:resume:token123-checksum456')

        assert not capture.any_contains('Unknown command')
        assert supervisor.resume_token == 'token123-checksum456'

    def test_command_resume_malformed_payload_ignored(self, monkeypatch):
        """
        A non-utf8 credential payload is dropped with a warning: a broken
        backend message must never kill the supervision loop
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:resume:\xff\xfe')

        assert supervisor.resume_token == ''
        assert capture.any_contains('Ignoring malformed resume credential')


class TestResumeCredential:
    """
    Tests for the one-shot resume credential (command:resume announcement
    and its injection into the next spawned backend as
    ALASIO_RESUME_TOKEN).
    """

    @staticmethod
    def _record_spawn_env(monkeypatch):
        """
        Patch multiprocessing.Process.start to record the environment state
        at spawn time without actually spawning a child.

        Returns:
            dict: observed values; 'present' records whether the variable
                existed at spawn time, 'token' its value (None otherwise),
                'count' the number of recorded spawns
        """
        import multiprocessing.process as mp_process

        observed = {'count': 0, 'present': False, 'token': None}

        def recording_start(self):
            observed['count'] += 1
            observed['present'] = 'ALASIO_RESUME_TOKEN' in os.environ
            observed['token'] = os.environ.get('ALASIO_RESUME_TOKEN')

        monkeypatch.setattr(mp_process.BaseProcess, 'start', recording_start)
        return observed

    def test_inherited_value_untouched_without_announcement(self, monkeypatch):
        """
        Without a command:resume announcement an inherited environment
        value (e.g. passed down by an update relaunch) must not be modified
        """
        monkeypatch.setenv('ALASIO_RESUME_TOKEN', 'inherited-value')
        supervisor, _ = make_supervisor_with_pipe()
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])

        assert observed['present'] is True
        assert observed['token'] == 'inherited-value'

    def test_announced_credential_injected_on_next_spawn(self, monkeypatch):
        """The announced credential is injected before the next spawn"""
        monkeypatch.delenv('ALASIO_RESUME_TOKEN', raising=False)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.handle_backend_message(b'command:resume:token123-checksum456')
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])

        assert observed['token'] == 'token123-checksum456'

    def test_latest_announcement_wins(self, monkeypatch):
        """Two announcements keep the latest credential"""
        monkeypatch.delenv('ALASIO_RESUME_TOKEN', raising=False)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.handle_backend_message(b'command:resume:first-checksum')
        supervisor.handle_backend_message(b'command:resume:second-checksum')
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])

        assert observed['token'] == 'second-checksum'

    def test_empty_announcement_retracts_credential(self, monkeypatch):
        """
        The cancel retracts the credential with an empty announcement: the
        stored copy is cleared and the next spawn carries nothing, so a
        cancelled restart resumes nothing whatever survives on disk
        """
        monkeypatch.delenv('ALASIO_RESUME_TOKEN', raising=False)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.handle_backend_message(b'command:resume:token123-checksum456')
        assert supervisor.resume_token == 'token123-checksum456'

        # the cancel of the restart withdraws the publication
        supervisor.handle_backend_message(b'command:resume:')

        assert supervisor.resume_token == ''
        observed = self._record_spawn_env(monkeypatch)
        supervisor.start_backend([])
        assert observed['count'] == 1
        assert observed['present'] is False
        assert observed['token'] is None

    def test_startup_completion_clears_credential(self, monkeypatch):
        """
        After command:started the credential must be gone from the stored
        copy and the environment, so a later spawn never inherits it
        """
        monkeypatch.delenv('ALASIO_RESUME_TOKEN', raising=False)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.handle_backend_message(b'command:resume:token123-checksum456')
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])
        assert observed['token'] == 'token123-checksum456'

        supervisor.handle_backend_message(b'command:started')
        assert supervisor.resume_token == ''
        assert 'ALASIO_RESUME_TOKEN' not in os.environ

        supervisor.start_backend([])
        assert observed['count'] == 2
        assert observed['present'] is False
        assert observed['token'] is None

    def test_startup_crash_before_completion_keeps_credential(self, monkeypatch):
        """
        While the backend has not announced startup completion, the
        credential stays: a startup crash may re-spawn and consume it again
        """
        monkeypatch.delenv('ALASIO_RESUME_TOKEN', raising=False)
        supervisor, _ = make_supervisor_with_pipe()
        supervisor.handle_backend_message(b'command:resume:token123-checksum456')
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])
        assert observed['token'] == 'token123-checksum456'

        # first spawn crashed before command:started: the next spawn still
        # carries the credential
        supervisor.start_backend([])
        assert supervisor.resume_token == 'token123-checksum456'
        assert observed['token'] == 'token123-checksum456'


class TestGracefulShutdown:
    """Tests for Supervisor.graceful_shutdown."""

    def test_sends_stop_and_cleans_up(self):
        supervisor, child_conn = make_supervisor_with_pipe()
        supervisor.process = FakeProcess()

        supervisor.graceful_shutdown()

        assert child_conn.poll(timeout=1)
        assert child_conn.recv_bytes() == b'command:stop'
        assert supervisor.process is None
        assert supervisor.parent_conn is None

    def test_no_process_returns_true(self):
        supervisor = Supervisor()
        assert supervisor.graceful_shutdown() is True

    def test_dead_process_returns_true_without_send(self):
        supervisor, child_conn = make_supervisor_with_pipe()
        supervisor.process = FakeProcess(alive=False)

        assert supervisor.graceful_shutdown() is True
        # no command was sent (the call is synchronous)
        assert not child_conn.poll()

    def test_timeout_returns_false(self):
        supervisor = Supervisor(graceful_shutdown_timeout=0.5)
        supervisor.process = FakeProcess(alive=True, exit_on_join=False)

        assert supervisor.graceful_shutdown() is False
        assert supervisor.process is not None

    def test_no_parent_conn_still_waits(self):
        supervisor = Supervisor()
        supervisor.process = FakeProcess()

        supervisor.graceful_shutdown()

        assert supervisor.process is None
        assert supervisor.parent_conn is None

    def test_an_ignored_signal_is_reported_while_waiting(self, monkeypatch):
        """A CTRL+C the handler swallowed is logged by the wait loop.

        The handler may not log (a signal lands inside the stdout write it
        interrupted, see TestHandleSigint), so the shutdown path reports the
        press it ignored. Only a third press can reach this loop: the second
        one raises KeyboardInterrupt and force kills.
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        supervisor = Supervisor(graceful_shutdown_timeout=5)
        supervisor.sigint_count = 1

        class PressingProcess(FakeProcess):
            """A backend that takes one join cycle to exit while the user presses"""

            def join(self, timeout=None):
                supervisor.sigint_count = 3
                super().join(timeout)

        supervisor.process = PressingProcess()

        assert supervisor.graceful_shutdown() is True
        assert capture.any_contains('Already shutting down, please wait... (CTRL+C #3)')


class TestHandleRelaunch:
    """The whole-application relaunch request of the backend."""

    @staticmethod
    def capture_stdout(monkeypatch):
        """
        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of the test

        Returns:
            CaptureStream: Everything the supervisor printed
        """
        from alasio.logger.writer import CaptureStream

        capture = CaptureStream()
        monkeypatch.setattr(sys, 'stdout', capture)
        return capture

    def test_asks_the_host_with_the_current_token(self, monkeypatch):
        """The request is authenticated: any worker can write to this stdout."""
        capture = self.capture_stdout(monkeypatch)
        supervisor = Supervisor()
        token = 'a' * 64
        supervisor.token_manager._window.append(token)

        supervisor.handle_backend_message(b'command:relaunch')

        assert supervisor.relaunch_requested is True
        # the relaunch is not a restart and not a stop: the host owns the exit
        assert supervisor.restart_requested is False
        assert supervisor.stop_requested is False
        assert supervisor.sigint_count == 0
        assert capture.any_contains(f'[Supervisor] relaunch:{token}')

    def test_without_an_announced_token_nothing_is_asked(self, monkeypatch):
        """Not in electron mode: there is no host to ask."""
        capture = self.capture_stdout(monkeypatch)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:relaunch')

        assert supervisor.relaunch_requested is True
        assert not capture.any_contains('[Supervisor] relaunch:')

    def test_the_request_is_not_an_unknown_command(self, monkeypatch):
        """The message has a handler of its own."""
        capture = self.capture_stdout(monkeypatch)
        supervisor = Supervisor()

        supervisor.handle_backend_message(b'command:relaunch')

        assert not capture.any_contains('Unknown command')


class TestElectronMode:
    """The electron mode switch: the host pid in the environment."""

    @staticmethod
    def _record_spawn_env(monkeypatch):
        """
        Patch multiprocessing.Process.start to record the environment state
        at spawn time without actually spawning a child.

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture of the test

        Returns:
            dict: The environment seen at spawn time
        """
        import multiprocessing.process as mp_process

        observed = {}

        def recording_start(self):
            observed.update(os.environ)

        monkeypatch.setattr(mp_process.BaseProcess, 'start', recording_start)
        return observed

    def test_the_host_pid_is_the_switch(self, monkeypatch):
        """Electron writes its own pid; the supervisor only reads it."""
        monkeypatch.setenv('ALASIO_APP_ELECTRON_PID', '4242')
        assert Supervisor().is_electron is True

    def test_no_host_pid_is_no_electron_mode(self, monkeypatch):
        """A hand-started supervisor has no host and generates no token."""
        monkeypatch.delenv('ALASIO_APP_ELECTRON_PID', raising=False)
        assert Supervisor().is_electron is False

    def test_the_switch_is_not_rewritten_for_the_child(self, monkeypatch):
        """The chain inherits the pid; the supervisor adds nothing."""
        monkeypatch.setenv('ALASIO_APP_ELECTRON_PID', '4242')
        supervisor, _ = make_supervisor_with_pipe()
        observed = self._record_spawn_env(monkeypatch)

        supervisor.start_backend([])

        assert observed['ALASIO_APP_ELECTRON_PID'] == '4242'
        # the old flag is gone from the chain
        assert 'ELECTRON' not in observed
