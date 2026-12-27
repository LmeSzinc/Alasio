import time

import pytest

import alasio.testing.managed_process as managed_process
from alasio.testing.managed_process import ManagedProcess


def spawn_printing_child(*lines, sleep_after=0.0, publish=None):
    """
    Start a child that prints the given lines and then exits

    Each line is flushed on its own, so a collector that is behind leaves the
    rest of them in the pipe while the process is already gone.

    Args:
        *lines (str): Lines to print, in order
        sleep_after (float): Seconds to sleep after the last line
        publish (callable): Called with the process before its collector thread
            starts, so a test that patches the echo reaches the process from the
            collector thread as well

    Returns:
        ManagedProcess: Started process
    """
    code = '\n'.join([
        'import time',
        *[f'print({line!r}, flush=True)' for line in lines],
        f'time.sleep({sleep_after!r})',
    ])

    class PublishedProcess(ManagedProcess):
        """A process handed to publish before its collector can echo a line."""

        def _start_collector(self):
            if publish is not None:
                publish(self)
            super()._start_collector()

    return PublishedProcess('-c', code)


class TestCollectorOrdering:
    """Tests for the order in which the collector records and echoes a line."""

    def test_a_line_is_recorded_before_it_is_echoed(self, monkeypatch):
        """
        A line echoed to the test output is already searchable in the buffer

        The collector echoes every line it reads. Whoever reads that echo and
        then searches the buffer must find the line: the two views of the same
        stream may not disagree, not even while the collector is between the
        two calls.
        """
        recorded = []
        processes = []

        def echo(text):
            recorded.append((text, processes[0].has_output(text.strip())))

        monkeypatch.setattr(managed_process, 'print', echo, raising=False)
        spawn_printing_child('order probe', sleep_after=1.0, publish=processes.append)

        with processes[0] as proc:
            proc.wait_for_exit(timeout=10)

        assert recorded == [('order probe', True)]


class TestWaitForExit:
    """Tests for the output of a process that wait_for_exit returned for."""

    def test_wait_for_exit_collects_the_whole_output(self, monkeypatch):
        """
        Every line printed before the exit is buffered when wait_for_exit returns

        The collector runs in its own thread, so the buffer lags the process.
        A caller that searches for the last line right after wait_for_exit must
        not race the collector: the pipe still holds that line after the writer
        is gone, and draining it is what makes the buffer complete.
        """
        echoed = []

        def slow_echo(text):
            # Keep the collector behind, so the tail of the output is still in
            # the pipe when the process is reaped
            time.sleep(0.3)
            echoed.append(text)

        monkeypatch.setattr(managed_process, 'print', slow_echo, raising=False)
        with spawn_printing_child('line 1', 'line 2', 'line 3') as proc:
            proc.wait_for_exit(timeout=10)
            output = proc.get_output()

        assert output == 'line 1\nline 2\nline 3\n'
        assert echoed == ['line 1', 'line 2', 'line 3']

    def test_wait_for_exit_times_out_on_a_live_process(self):
        """A process that never exits makes wait_for_exit raise TimeoutError"""
        with spawn_printing_child('still alive', sleep_after=30) as proc:
            with pytest.raises(TimeoutError):
                proc.wait_for_exit(timeout=0.5)
            assert proc.is_alive()
