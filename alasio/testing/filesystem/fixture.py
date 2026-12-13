"""
The in-memory filesystem pytest fixture.

Separate from the package __init__ because pytest is the only part of
alasio.testing.filesystem that needs it: pytest reads csv and zipfile at its
own start up, and a subprocess that measures which modules a code path loads
must be able to build a filesystem without loading them.
"""
import pytest

from .fake_fs import FakeFilesystem


@pytest.fixture
def fs(monkeypatch):
    """
    An in-memory filesystem pytest fixture.

    The fixture patches builtins.open, io.open and the os / os.path
    file functions, all file operations go to the memory filesystem
    and the real disk is never touched. The patches are undone
    automatically when the test finishes.

    The logger caches its log file fd on the LogWriter singleton. The
    fixture resets the logger caches before and after the test, so logs
    during the test don't leak into the real log file, and the cached fd
    left by the test doesn't point into the fake filesystem after
    deactivation.

    The scanners of the environment (EnvLibraryScanner) cache the physical
    directories of the interpreter, read through os.path.realpath(), and the
    named singleton hands them to every later test of the same project root.
    The scanner of the project root is therefore built before the filesystem
    is replaced: it reads the real disk, and the test and every later test of
    that root reuse it without a new read. Its classification cache is not
    affected either way, the import system reads the real disk on its own.

    A root that is only reached inside the test is not covered by that. The
    instances of the process are snapshotted too, and the ones the test
    created itself are dropped afterwards: those cached the fake view, and
    dropping them lets the next test of that root read the disk again.

    Yields:
        FakeFilesystem: The active fake filesystem
    """
    from alasio.codegen.python.libscan import EnvLibraryScanner
    from alasio.ext import env
    from alasio.logger.writer import LogWriter

    # While the disk is still the real one, so the cache of the process
    # holds the real directories from here on
    EnvLibraryScanner(env.PROJECT_ROOT)
    scanners = dict(EnvLibraryScanner.singleton_items())

    fake = FakeFilesystem()
    fake.activate(monkeypatch)
    LogWriter().close_fd()
    try:
        yield fake
    finally:
        LogWriter().close_fd()
        fake.deactivate()
        for name in dict(EnvLibraryScanner.singleton_items()):
            EnvLibraryScanner.singleton_remove_unless(name, scanners.get(name))
