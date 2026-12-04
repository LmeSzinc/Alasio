"""
Fixtures shared by the tests of the git-over-cdn server.

Every test runs in a run directory of its own, in the in-memory filesystem, and
the gate of the run directory is checked for it: the server writes
``{run directory}/pack/...``, and a test that used the real project root would
mix its workspace with the packs of the developer.
"""
import pytest

from alasio.deploy_dev.git_over_cdn import model as model_module
from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

# the builtin .gitattributes of the library, copied into the fake filesystem by
# the run_dir fixture: the mock repo resolves the eol of a registered file with
# it, and the read of the real file cannot happen once the fake filesystem is
# in place. An installed library has no file next to the package, and the rules
# of an empty one are the rules of no rule: a test that only needs a blob is
# still served
try:
    BUILTIN_GITATTRIBUTES = env.ALASIO_ROOT.joinpath('.gitattributes').atomic_read_bytes()
except (FileNotFoundError, NotADirectoryError):
    BUILTIN_GITATTRIBUTES = b''


@pytest.fixture
def run_dir(fs, monkeypatch):
    """
    A run directory of the git-over-cdn server in the fake filesystem.

    The gate of the run directory runs once per process (init_once), so the
    bare check is put in place for this module: every test checks its own run
    directory instead of the one of whichever test ran first.

    Returns:
        PathStr: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path)
    library = root.joinpath('alasio')
    run = root.joinpath('git_over_cdn')
    fs.create_dir(library)
    fs.create_dir(run)
    fs.create_file(library.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
    monkeypatch.setattr(env, 'ALASIO_ROOT', library)
    monkeypatch.setattr(env, 'PROJECT_ROOT', run)
    monkeypatch.setattr(model_module, 'check_run_dir', check_run_dir.__wrapped__)
    return run


def join_path(root, *parts):
    """
    Join path parts one by one, PathStr.joinpath takes one part only.

    Args:
        root (str): Root path
        *parts (str): Parts to join

    Returns:
        PathStr: Joined path
    """
    path = PathStr.new(root)
    for part in parts:
        path = path.joinpath(part)
    return path
