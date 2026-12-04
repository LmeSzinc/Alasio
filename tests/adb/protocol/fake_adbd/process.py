"""
A fake adbd in a process of its own, and the wrapper a test drives it with.

The socket device of `fake_adbd.socket` runs in the interpreter of the test, so
the two ends of the connection share a GIL, a traceback and a scheduler. A test
that cares about what a real peer sees — a FIN, a RST, the moment a read ends —
runs the device here instead: the connection then behaves the way it does
between two machines, limited only by the loopback.

The process opens the listener itself and prints its port, a port looked up by
the test could be taken between the lookup and the bind:

    READY <port>

Commands of the standard input, one per line:

    report    print the recordings of the device as one json line
    drop      close every connection, the listener stays open
    stop      print the recordings and exit

The standard input of a test that died reads end of file, which also exits the
process, so a failed test leaves no device behind.
"""

import json
import queue
import subprocess
import sys
import threading

from alasio.ext.env import ALASIO_ROOT
from tests.adb.protocol.fake_adbd.model import ShellReply
from tests.adb.protocol.fake_adbd.socket import FakeAdbd

# Seconds to wait for the device to start or to stop. A busy ci runner starts
# a python process slowly, a wedged one has to fail the test instead of
# hanging the suite
LIFE_TIMEOUT = 30
# Seconds to wait for an answer of the device
ANSWER_TIMEOUT = 30


def respond(command, shell_v2):
    """
    Answer a shell command with the command itself, the way echo would.

    Args:
        command (str): Command the host sent
        shell_v2 (bool): True when the stream uses the shell protocol v2

    Returns:
        ShellReply: The command as the output of the device
    """
    return ShellReply(stdout=command.encode() + b'\n')


def main():
    """Serve the host until the standard input asks the device to stop"""
    adbd = FakeAdbd(responder=respond)
    print(f'READY {adbd.port}', flush=True)
    try:
        while True:
            command = sys.stdin.readline()
            if not command:
                # the test is gone, the device must not outlive it
                break
            command = command.strip()
            if command == 'report':
                print(json.dumps(adbd.snapshot()), flush=True)
            elif command == 'drop':
                adbd.drop_connections()
            elif command == 'stop':
                break
    finally:
        try:
            print(json.dumps(adbd.snapshot()), flush=True)
        except OSError:
            # the test that reads the report is gone
            pass
        adbd.close()


class FakeAdbdProcess:
    """A fake adbd that serves in a process of its own"""

    def __init__(self):
        self._process = subprocess.Popen(
            [sys.executable, '-m', 'tests.adb.protocol.fake_adbd.process'],
            cwd=ALASIO_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # the traceback of a device that dies is the message of the
            # assertion that follows, a pipe nobody reads would lose it
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._lines = queue.Queue()
        self._reader = threading.Thread(target=self._collect, daemon=True)
        self._reader.start()
        self.port = self._ready()

    def _collect(self):
        """Read the lines of the device into the queue, None at the end"""
        for line in self._process.stdout:
            self._lines.put(line.rstrip('\r\n'))
        self._lines.put(None)

    def _readline(self, timeout=ANSWER_TIMEOUT):
        """
        Read one line of the device.

        Args:
            timeout (float): Seconds to wait for the line. Defaults to ANSWER_TIMEOUT.

        Returns:
            str: The line, without its newline
        """
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f'the fake adbd printed nothing for {timeout}s') from None
        assert line is not None, f'the fake adbd exited with code {self._process.poll()}'
        return line

    def _ready(self):
        """
        Wait for the listener of the device and read its port.

        Returns:
            int: Port the device listens on
        """
        line = self._readline(LIFE_TIMEOUT)
        ready, _, port = line.partition(' ')
        assert ready == 'READY', f'the fake adbd did not listen: {line!r}'
        return int(port)

    def _write(self, command):
        """
        Write one command to the standard input of the device.

        Args:
            command (str): Command to write
        """
        self._process.stdin.write(command + '\n')
        self._process.stdin.flush()

    def _command(self, command):
        """
        Run one command that answers with a json line.

        Args:
            command (str): Command to write

        Returns:
            dict: The answer of the device
        """
        self._write(command)
        return json.loads(self._readline())

    def report(self):
        """
        Read the recordings of the device so far.

        Returns:
            dict: What the device saw, see `FakeAdbd.snapshot()`
        """
        return self._command('report')

    def drop(self):
        """Close every connection of the device, the listener stays open"""
        self._write('drop')

    def close(self):
        """Stop the device and wait for its process"""
        if self._process.poll() is not None:
            return
        try:
            self._write('stop')
            # the report of the stop is the last line, the process exits after
            self._readline()
        except (OSError, AssertionError):
            pass
        try:
            self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(timeout=LIFE_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=LIFE_TIMEOUT)


if __name__ == '__main__':
    main()
