"""
Fixtures shared by the tests of the git-over-cdn server.

Every test runs in a run directory of its own, in the in-memory filesystem, and
the gate of the run directory is checked for it: the server writes
``{run directory}/pack/...``, and a test that used the real project root would
mix its workspace with the packs of the developer.
"""
import hashlib
import os

import pytest

from alasio.deploy_dev.git_over_cdn import model as model_module, repo as repo_module
from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE
from alasio.deploy_dev.pack_server.gate import check_run_dir
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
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
    monkeypatch.setattr(repo_module, 'check_run_dir', check_run_dir.__wrapped__)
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


def verify_generation(manifest, workspace, barrier_data=None):
    """
    Prove that a generation holds what its contract names.

    This is the check of the output, and it lives in the tests on purpose: it
    reads every file of the generation and hashes the barrier, which is the
    right cost for a test and the wrong one for every run of the server. The
    run writes the files from one window; that they match the contract they
    were written with is a property of the writer, pinned here once.

    Args:
        manifest (Manifest): The contract of the generation
        workspace (str | PathStr): Folder the relative paths are resolved in
        barrier_data (bytes): Expected bytes of the barrier. None to read the
            file, for the check after the run wrote it. Defaults to None

    Returns:
        int: Number of files proven
    """
    workspace = PathStr.new(workspace)
    for path in manifest.files:
        file = workspace.joinpath(path)
        if path == LATEST_FILE:
            data = barrier_data if barrier_data is not None else atomic_read_bytes(file)
            assert hashlib.sha1(data).hexdigest() == manifest.checksum, path
            continue
        assert os.path.isfile(file), f'missing file of the contract: {path}'
    return len(manifest.files)
