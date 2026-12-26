"""
Tests for the command line entry of unpack.py.

Uses conftest.WEBSITE_FULL_PACK (mock modern full-stack website).
Every test runs in the in-memory fake filesystem, no real files are
written: the app_folder fixture points env.PROJECT_ROOT at the fake
filesystem. The fixtures of the pack tests are imported from the shared
conftest of tests/deploy_dev/pack, the way tests/deploy/simple_pip does it.
"""
import os
import sys

import pytest

from alasio.deploy.unpack import main
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack.conftest import WEBSITE_FILES, WEBSITE_FULL_PACK, _posix_exec_bits, app_folder  # noqa: F401


class TestUnpackCli:
    """The command line entry of unpack.py."""

    def test_main_unpacks(self, app_folder, fs, monkeypatch):
        """main() unpacks the pack into the working directory."""
        fs.create_file('/full.pack', contents=WEBSITE_FULL_PACK)
        monkeypatch.setattr(sys, 'argv', ['unpack', '/full.pack'])
        with logger.mock_capture_writer() as capture:
            main()
        assert capture.concat() == f"""\
INFO | Unpacking data to "{env.PROJECT_ROOT}"
WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{env.PROJECT_ROOT / '.pack/index.pack'}'
INFO | Replacing files to "{env.PROJECT_ROOT}"
INFO | Unpack done
"""
        for path, (content, _) in WEBSITE_FILES.items():
            assert file_read_bytes(env.PROJECT_ROOT / path) == content, path
        assert not os.path.exists(env.PROJECT_ROOT / '.pack/workspace')

    def test_main_bad_args(self, app_folder, monkeypatch):
        """Invalid arguments raise SystemExit."""
        monkeypatch.setattr(sys, 'argv', ['unpack'])
        with pytest.raises(SystemExit):
            main()

    def test_main_missing_pack(self, app_folder, monkeypatch):
        """A missing pack file raises SystemExit."""
        monkeypatch.setattr(sys, 'argv', ['unpack', '/not/exist.pack'])
        with pytest.raises(SystemExit):
            main()
