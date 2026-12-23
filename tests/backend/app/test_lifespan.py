import builtins
import multiprocessing
import threading

import trio

from alasio.backend.app import lifespan
from alasio.backend.app.lifespan import mpipe_recv_loop
from alasio.backend.mpipe.mpipe_backend import mpipe_backend


class TestAnnounceStarted:
    """
    Tests for announce_started: the pipe readiness announcement that ends
    the supervisor's startup window early (see BackendConfig.create_sockets
    in asgi.py).
    """

    def test_sends_command_started_on_pipe(self, monkeypatch):
        """
        announce_started must send b'command:started' over the supervisor
        pipe
        """
        parent_conn, child_conn = multiprocessing.Pipe()
        monkeypatch.setattr(builtins, '__mpipe_conn__', child_conn, raising=False)
        try:
            lifespan.announce_started()

            assert parent_conn.poll(timeout=1)
            assert parent_conn.recv_bytes() == b'command:started'
        finally:
            parent_conn.close()
            child_conn.close()

    def test_no_pipe_is_noop(self, monkeypatch):
        """
        announce_started without a supervisor pipe (e.g. standalone runs
        or tests that call config.create_sockets directly) must not raise
        """
        monkeypatch.delattr(builtins, '__mpipe_conn__', raising=False)
        lifespan.announce_started()


class TestMpipeRecvLoop:
    """
    Tests for mpipe_recv_loop: the shutdown event must always be set when
    the supervisor disconnects or requests a stop, even if logging fails
    (e.g. the stdout pipe is broken because the host electron process died).
    """

    def _make(self, monkeypatch):
        """
        Create a fresh shutdown event and a pipe pair

        Args:
            monkeypatch: pytest monkeypatch fixture

        Returns:
            tuple: (parent_conn, event, child_conn)
        """
        event = trio.Event()
        monkeypatch.setattr(lifespan, 'SHUTDOWN_EVENT', event)
        parent_conn, child_conn = multiprocessing.Pipe()
        return parent_conn, event, child_conn

    @staticmethod
    def _run(loop_body):
        """
        Run an async body inside a real trio run

        Args:
            loop_body (callable): async function to run
        """
        trio.run(loop_body)

    def test_conn_eof_sets_shutdown_event(self, monkeypatch):
        """
        When the supervisor's end of the pipe is closed (supervisor died),
        the shutdown event must be set, the listener thread must exit, and the
        pipe must read as gone (no live supervisor behind the backend)
        """
        parent_conn, event, child_conn = self._make(monkeypatch)
        parent_conn.close()

        async def main():
            token = trio.lowlevel.current_trio_token()
            thread = threading.Thread(
                target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
            thread.start()
            with trio.fail_after(5):
                await event.wait()
            thread.join(timeout=2)
            assert not thread.is_alive()

        self._run(main)
        child_conn.close()
        assert not mpipe_backend

    def test_command_stop_sets_shutdown_event(self, monkeypatch):
        """
        A command:stop message must set the shutdown event, stop the listener
        thread, and close the pipe (a supervisor that asked the backend to stop
        can complete no restart or update for it any more)
        """
        parent_conn, event, child_conn = self._make(monkeypatch)

        async def main():
            token = trio.lowlevel.current_trio_token()
            thread = threading.Thread(
                target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
            thread.start()
            # the pipe buffers: no need to wait for the recv thread to start
            parent_conn.send_bytes(b'command:stop')
            with trio.fail_after(5):
                await event.wait()
            thread.join(timeout=2)
            assert not thread.is_alive()

        self._run(main)
        parent_conn.close()
        child_conn.close()
        assert not mpipe_backend

    def test_shutdown_event_set_even_when_stdout_broken(self, monkeypatch):
        """
        The zombie bug: when the host process died, the stdout pipe is broken
        and logger.info raises. The shutdown event must still be set, so the
        backend never stays running as an orphan
        """
        from alasio.ext.cache import cached_property_threadsafe
        from alasio.logger.writer import LogWriter

        class RaiseStream:
            """
            A stream whose write/flush always raise OSError, simulating a
            broken stdout pipe
            """

            def write(self, text):
                raise OSError(22, 'Invalid argument')

            def flush(self):
                raise OSError(22, 'Invalid argument')

        parent_conn, event, child_conn = self._make(monkeypatch)
        parent_conn.close()

        writer = LogWriter()
        cached_property_threadsafe.set(writer, 'stdout', RaiseStream())
        try:
            async def main():
                token = trio.lowlevel.current_trio_token()
                thread = threading.Thread(
                    target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
                thread.start()
                with trio.fail_after(5):
                    await event.wait()
                thread.join(timeout=2)
                assert not thread.is_alive()

            self._run(main)
        finally:
            cached_property_threadsafe.pop(writer, 'stdout')
        child_conn.close()

    def test_command_stop_sets_shutdown_event_even_when_stdout_broken(self, monkeypatch):
        """
        Same as above but through the command:stop path: the stop request is
        received, the logger fails, and the shutdown event must still be set
        """
        from alasio.ext.cache import cached_property_threadsafe
        from alasio.logger.writer import LogWriter

        class RaiseStream:
            """
            A stream whose write/flush always raise OSError, simulating a
            broken stdout pipe
            """

            def write(self, text):
                raise OSError(22, 'Invalid argument')

            def flush(self):
                raise OSError(22, 'Invalid argument')

        parent_conn, event, child_conn = self._make(monkeypatch)

        writer = LogWriter()
        cached_property_threadsafe.set(writer, 'stdout', RaiseStream())
        try:
            async def main():
                token = trio.lowlevel.current_trio_token()
                thread = threading.Thread(
                    target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
                thread.start()
                # the pipe buffers: no need to wait for the recv thread to start
                parent_conn.send_bytes(b'command:stop')
                with trio.fail_after(5):
                    await event.wait()
                thread.join(timeout=2)
                assert not thread.is_alive()

            self._run(main)
        finally:
            cached_property_threadsafe.pop(writer, 'stdout')
        parent_conn.close()
        child_conn.close()

    def test_set_lang_forwards_without_stopping(self, monkeypatch):
        """
        command:set_lang must be forwarded to the prefs handler and the
        listener must keep running; command:stop afterwards still works
        """
        from alasio.backend.app import lifespan as lifespan_mod

        parent_conn, event, child_conn = self._make(monkeypatch)

        received = []
        monkeypatch.setattr(lifespan_mod, 'handle_stdin_set_lang',
                            lambda lang: received.append(lang))

        async def main():
            token = trio.lowlevel.current_trio_token()
            thread = threading.Thread(
                target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
            thread.start()
            # The message stays buffered in the pipe until the recv loop reads
            # it, so no wait for the thread is needed here
            parent_conn.send_bytes(b'command:set_lang:zh-CN')
            # Unknown command: give the loop a window to (not) act, then assert
            # that nothing happened
            await trio.sleep(0.1)
            assert not event.is_set()
            assert thread.is_alive()
            parent_conn.send_bytes(b'command:stop')
            with trio.fail_after(5):
                await event.wait()
            thread.join(timeout=2)
            assert not thread.is_alive()

        self._run(main)
        assert received == ['zh-CN']
        parent_conn.close()
        child_conn.close()


class TestMpipeRecvLoopAbort:
    """
    Tests that a shutdown request (stdin stop / supervisor EOF) aborts the
    maintenance flow in flight and drops the published resume intent: the
    backend is going down, nothing may restart it or resume workers afterwards.
    """

    @staticmethod
    def _make(monkeypatch):
        event = trio.Event()
        monkeypatch.setattr(lifespan, 'SHUTDOWN_EVENT', event)
        parent_conn, child_conn = multiprocessing.Pipe()
        return parent_conn, event, child_conn

    def _run_with_cancel_spy(self, monkeypatch, send_bytes=None, close_parent=False):
        """
        Run mpipe_recv_loop with the maintenance abort spied

        Args:
            monkeypatch: pytest monkeypatch fixture
            send_bytes (bytes): Message to write before the shutdown, optional
            close_parent (bool): Close the parent end to simulate the
                supervisor pipe EOF instead of a message

        Returns:
            list: Cancel reasons recorded by the spy
        """
        from alasio.backend.app.restart import restart_manager as manager_module

        calls = []

        class FakeManager:
            async def abort(self):
                # the mpipe thread drives the async abort through the trio loop
                calls.append('abort')

        monkeypatch.setattr(manager_module, 'RESTART_MANAGER', FakeManager())
        parent_conn, event, child_conn = self._make(monkeypatch)

        async def main():
            token = trio.lowlevel.current_trio_token()
            thread = threading.Thread(
                target=mpipe_recv_loop, args=(child_conn, token), daemon=True)
            thread.start()
            if send_bytes is not None:
                parent_conn.send_bytes(send_bytes)
            if close_parent:
                parent_conn.close()
            with trio.fail_after(5):
                await event.wait()
            thread.join(timeout=2)
            assert not thread.is_alive()

        trio.run(main)
        if not close_parent:
            parent_conn.close()
        child_conn.close()
        return calls

    def test_command_stop_aborts_the_maintenance(self, monkeypatch):
        calls = self._run_with_cancel_spy(monkeypatch, send_bytes=b'command:stop')
        assert calls == ['abort']

    def test_pipe_eof_aborts_the_maintenance(self, monkeypatch):
        calls = self._run_with_cancel_spy(monkeypatch, close_parent=True)
        assert calls == ['abort']


class TestConfigSweepWiring:
    """The lifespan owns the startup sweep: it schedules it and closes it"""

    @staticmethod
    def patch_lifespan(monkeypatch, closed):
        """
        Replace the background tasks and the children of the lifespan

        Args:
            monkeypatch: pytest monkeypatch fixture
            closed (list[str]): Receives a mark for every child close call

        Returns:
            trio.Event: Set when the sweep task starts
        """
        from types import SimpleNamespace

        from alasio.backend.app import app as app_module
        from alasio.config.entry import loader as loader_module, preload as preload_module

        class Background:
            """A task that runs until the lifespan cancels it"""

            def __init__(self):
                self.started = 0

            async def run(self):
                self.started += 1
                await trio.sleep_forever()

        started = trio.Event()

        class Sweep:
            """The sweep service of the lifespan"""

            async def run(self):
                started.set()
                await trio.sleep_forever()

            def close(self):
                closed.append('sweep')

        def close(name):
            def _close():
                closed.append(name)
            return _close

        background = Background()
        monkeypatch.setattr(app_module, 'set_backend_role', lambda: None)
        monkeypatch.setattr(app_module, 'restore_context_cls', lambda: None)
        monkeypatch.setattr(app_module, 'task_listen_shutdown', background.run)
        monkeypatch.setattr(app_module, 'task_gc', background.run)
        monkeypatch.setattr(app_module, 'TASK_QUEUE_UPDATE_MANAGER', background)
        monkeypatch.setattr(app_module, 'golden_test_watch_loop', background.run)
        monkeypatch.setattr(
            app_module, 'ConfigScanSource',
            SimpleNamespace(create_default_config=background.run))
        monkeypatch.setattr(app_module, 'SITE', SimpleNamespace(warm_up=background.run))
        # The two warmups the sweep waits for are imported by the lifespan
        # itself, after the project root is set
        monkeypatch.setattr(loader_module, 'MOD_LOADER', SimpleNamespace(dict_mod={}))
        monkeypatch.setattr(preload_module, 'MOD_PRELOAD', background)
        monkeypatch.setattr(
            app_module, 'PYC_WARM_MANAGER',
            SimpleNamespace(start=lambda: None, close=close('warmup')))
        monkeypatch.setattr(app_module, 'CONFIG_SWEEP', Sweep())
        monkeypatch.setattr(app_module, 'DAILY', background)
        monkeypatch.setattr(app_module, 'UPDATE_CHECK', background)
        monkeypatch.setattr(app_module, 'RESTART_MANAGER', background)
        monkeypatch.setattr(
            app_module, 'BACKEND_WORKER_MANAGER', SimpleNamespace(close=close('workers')))
        monkeypatch.setattr(
            app_module, 'SQLITE_POOL', SimpleNamespace(release_all=close('sqlite')))
        monkeypatch.setattr(app_module, 'GLOBAL_CONTEXT', SimpleNamespace())
        monkeypatch.setattr(
            app_module, 'GlobalContext', SimpleNamespace(singleton_clear=close('context')))
        return started

    def test_the_sweep_is_started_with_the_lifespan_and_closed_after_it(self, monkeypatch):
        """The task runs beside the lifespan and the child is stopped on the way out"""
        from alasio.backend.app import app as app_module

        async def main():
            closed = []
            started = self.patch_lifespan(monkeypatch, closed)

            async with app_module.lifespan(None):
                with trio.fail_after(5):
                    await started.wait()
                # The sweep is a task of the lifespan, not a call that blocks it
                assert closed == []

            assert closed == ['warmup', 'sweep', 'workers', 'sqlite', 'context']

        trio.run(main)

    def test_the_lifespan_cleans_up_when_cancelled(self, monkeypatch):
        """
        A cancelled lifespan still stops its children

        A startup failure (e.g. a bind conflict) cancels the lifespan task
        instead of sending the shutdown message; the children must still be
        closed before the failure diagnostics are logged.
        """
        from alasio.backend.app import app as app_module

        async def main():
            closed = []
            started = self.patch_lifespan(monkeypatch, closed)

            with trio.fail_after(5):
                with trio.CancelScope() as scope:
                    async with app_module.lifespan(None):
                        await started.wait()
                        scope.cancel()

            assert scope.cancelled_caught
            assert closed == ['warmup', 'sweep', 'workers', 'sqlite', 'context']

        trio.run(main)
