"""
Real-environment tests for a backend startup that fails on an occupied port.

A child process holds a listening tcp port, then the real backend entry is
started in a fresh interpreter on that port. The bind fails inside the hypercorn
exclusivity patch, which must name the process occupying the port together with
its pid and command line in an ERROR log line.
"""
import os
import subprocess
import sys

import pytest

from alasio.ext.env import ALASIO_ROOT

pytestmark = [
    pytest.mark.parallel,
]

APP_TEST_DIR = ALASIO_ROOT.joinpath('tests/backend/app')
SCRIPT = APP_TEST_DIR.joinpath('bind_conflict_probe.py')

# The occupant announces itself once its interpreter runs and keeps the port
# until its stdin is closed. The marker is an extra argv entry so the cmdline
# read by the backend must contain it; it is unique to this test.
OCCUPANT_MARKER = 'alasio-bind-conflict-occupant'
LISTENING_CHILD = """
import os
import socket
import sys

sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.bind(('127.0.0.1', 0))
sock.listen(5)
print(os.getpid(), sock.getsockname()[1], flush=True)
sys.stdin.read()
"""

# The probe imports the web stack and starts the real app before it binds
STARTUP_TIMEOUT = 60
END_TIMEOUT = 10


def end_of(child):
    """
    End the occupying child that waits on its stdin and collect it

    Args:
        child (subprocess.Popen): Child spawned by the occupant fixture
    """
    child.stdin.close()
    child.wait(timeout=END_TIMEOUT)
    child.stdout.close()


class TestBindConflictReal:
    """The real backend startup must log who occupies its bind port."""

    @pytest.fixture
    def port_occupant(self):
        """
        A child process that listens on a tcp port of its own

        The child announces the pid of the interpreter together with the port,
        because a virtual environment on windows runs the interpreter as a
        child of the python.exe that Popen started: the socket belongs to the
        announced pid, not to the one that was returned.

        Returns:
            generator: Yields (pid, port) of the occupying listener
        """
        child = subprocess.Popen(
            [sys.executable, '-c', LISTENING_CHILD, OCCUPANT_MARKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            universal_newlines=True,
        )
        try:
            line = child.stdout.readline().split()
            assert len(line) == 2, 'the child did not announce its pid and port'
            yield int(line[0]), int(line[1])
        finally:
            end_of(child)

    def run_probe(self, port, electron_pid=None):
        """
        Run the probe on the occupied port

        Args:
            port (int): Occupied port to bind
            electron_pid (int | None): Value for ALASIO_APP_ELECTRON_PID, the
                electron mode switch. None removes the switch from the probe

        Returns:
            subprocess.CompletedProcess: Finished probe, stdout and stderr merged
        """
        root = os.path.normpath(ALASIO_ROOT)
        env = os.environ.copy()
        existing = env.get('PYTHONPATH')
        # the probe must import the repo copy of alasio, not an installed one
        env['PYTHONPATH'] = root + (os.pathsep + existing if existing else '')
        # keep the captured output decodable when the host locale is not utf-8
        env['PYTHONIOENCODING'] = 'utf-8'
        if electron_pid is None:
            env.pop('ALASIO_APP_ELECTRON_PID', None)
        else:
            env['ALASIO_APP_ELECTRON_PID'] = str(electron_pid)

        return subprocess.run(
            [
                sys.executable, os.path.normpath(SCRIPT),
                '--root', root,
                '--host', '127.0.0.1',
                '--port', str(port),
            ],
            # foreign cwd: the root only comes from --root
            cwd=APP_TEST_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            timeout=STARTUP_TIMEOUT,
            encoding='utf-8',
            errors='replace',
        )

    def test_logs_the_pid_and_cmdline_of_the_occupant(self, port_occupant):
        """
        The backend process fails to bind and logs the occupant pid and cmdline

        The output line proves the lookup crossed the process boundary: the
        occupant is a child of the test, not the backend, and the marker is only
        present in the occupant's command line.
        """
        occupant_pid, port = port_occupant
        proc = self.run_probe(port)
        output = proc.stdout

        assert proc.returncode == 0, output
        lines = [
            line for line in output.splitlines()
            if '| ERROR |' in line
            and 'Port 127.0.0.1:%s is occupied by pid=%s' % (port, occupant_pid) in line
            and 'cmdline=' in line
        ]
        assert lines, output
        assert OCCUPANT_MARKER in lines[0], output
        # the diagnostics must be printed after the traceback, so they stay at
        # the bottom of the log without scrolling back up
        output_lines = output.splitlines()
        traceback_index = max(
            index for index, line in enumerate(output_lines)
            if 'Traceback' in line
        )
        error_index = next(
            index for index, line in enumerate(output_lines)
            if '| ERROR |' in line and 'Port 127.0.0.1:%s is occupied by pid=%s' % (port, occupant_pid) in line
        )
        assert error_index > traceback_index, output
        assert not any(line.strip() for line in output_lines[error_index + 1:]), output

    def test_electron_mode_prints_the_diagnostics_to_stdout(self, port_occupant):
        """
        In electron mode the logger writes the log file only: the webapp reads
        the stdout of the process chain for its startup log, so the block must
        restore the stdout output: the plain traceback first, then the occupant
        diagnostics at the bottom
        """
        occupant_pid, port = port_occupant
        proc = self.run_probe(port, electron_pid=12345)
        output = proc.stdout

        assert proc.returncode == 0, output
        output_lines = output.splitlines()
        traceback_index = max(
            index for index, line in enumerate(output_lines)
            if 'Traceback' in line
        )
        error_index = next(
            index for index, line in enumerate(output_lines)
            if '| ERROR |' in line
            and 'Port 127.0.0.1:%s is occupied by pid=%s' % (port, occupant_pid) in line
            and 'cmdline=' in line
        )
        assert OCCUPANT_MARKER in output_lines[error_index], output
        assert error_index > traceback_index, output
        assert not any(line.strip() for line in output_lines[error_index + 1:]), output
        # the stdout of the webapp is not a terminal: no ANSI escape codes
        assert '\x1b' not in output, output
