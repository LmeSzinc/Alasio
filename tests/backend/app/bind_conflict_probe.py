"""
Backend startup probe for the bind conflict test.

Started by tests/backend/app/test_asgi_real.py in a fresh interpreter with
--root <project root> --host <host> --port <port>. It calls the production
backend entry (alasio.backend.entry.backend_entry), so the startup goes through
create_config(), the hypercorn bind patch and the real ASGI app, then fails on
the occupied port and reports the occupant.

The file target of the logger is muted: the test only reads the process
stdout/stderr, and the probe must not leave a log file in the repository.
"""
import sys

from alasio.backend.entry import backend_entry
from alasio.logger import logger

logger.mute(fd=True)

if __name__ == '__main__':
    backend_entry(sys.argv[1:])
