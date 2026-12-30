"""
Tests of the whole sweep chain on the shipped mod, run on CI.

The rest of the suite stands in for one end of the chain or the other: the
manager tests replace the spawn target, and the runner tests stub the loader.
Here the chain runs as it does in production -- the manager spawns the sweep
entry, the entry prepares a second interpreter and imports the runtime, the
pass reads the real indexes and model files, writes the config on the real
disk, and the parent replays the result that comes back through the pipe.

The project root of the test is a folder of the disposable temp of the
repository: the config folder of the checkout is the one the real backends of
other tests run on (the gui.py chain, the bind conflict probe), whose lifespan
scans every `.db` it holds and creates the tables of the file it scans, which a
config this test is creating would collide with. The root owns a config folder
of the test alone, and the shipped ``ExampleMod`` is exposed next to it by a
link (a symbolic link on posix, a junction on Windows, neither of them copies
the mod): the pass reads the real index and model files of the checkout, which
keeps the layout of an installed tree. The only database of the test is
``<root>/config/{name}.db``, and the root goes away with the test. The test
checks that nothing of the mod is written: the tree the pass reads is
snapshotted before the run and compared after it. The
child starts with bytecode writing turned off (``PYTHONDONTWRITEBYTECODE`` is
set before the spawn, so the flag holds whether the child is forked or
spawned), and loading the models therefore leaves no bytecode cache next to
them either.

Only CI runs this file: it spawns a second interpreter and writes a config
database to the real disk, the parts the rest of the suite deliberately keeps
away from a developer machine.

The rows of the config are named after groups the real task index declares, so a
broken index, a missing model file or a change of the sweep chain fails here
even though every stubbed test still passes.
"""
import os
import shutil
import sqlite3
import uuid

import msgspec
import pytest

from alasio.backend.config_sweep.manager import SWEEP_NAME, ConfigSweepManager
from alasio.config.table.config import AlasioConfigTable
from alasio.config.table.key import AlasioKeyTable
from alasio.ext import env
from alasio.logger import logger

pytestmark = [
    pytest.mark.skipif(
        not env.CI,
        reason='the real install and the second interpreter are covered by the CI matrix, '
               'a local run stays on the in-memory suite'),
    pytest.mark.parallel,
]

# Name of the folder of the mod of the repository, next to the project root
EXAMPLE_MOD_FOLDER = 'ExampleMod'
# Name the mod declares, i.e. the name a sweep result carries
EXAMPLE_MOD_NAME = 'example_mod'

# The empty map: what a group reset writes and what a reader uses for a row that
# does not exist, i.e. every arg at its default
RESET = b'\x80'
# The rows of the config, one of each kind the scan can meet:
# - a broken value: the model rejects the bytes, the pass writes the defaults
# - a valid value the model does not write that way: the entry restating a
#   default is dropped, which is the only write (compaction)
# - the empty map: accepted as it is, never written
# - a key no task declares: a leftover, deleted
ROWS = (
    ('RestartDevice', 'Scheduler', b'not_msgpack_data'),
    ('Alas', 'Game', msgspec.msgpack.encode({'PackageName': 'auto'})),
    ('Device', 'Emulator', RESET),
    ('NoSuchTask', 'NoSuchGroup', RESET),
)


def config_file(root, config_name):
    """
    The file the config of this run is stored in, under the project root.

    Args:
        root (PathStr): Project root of the run
        config_name (str): Config name, also the name of its file

    Returns:
        PathStr: The database file
    """
    return root.joinpath(f'config/{config_name}.db')


def make_config(root, config_name):
    """
    Create the database of a config that records ExampleMod and the rows.

    The tables are the ones the runtime creates, so a change of their schema is
    a change of this test too.

    Args:
        root (PathStr): Project root of the run
        config_name (str): Name of the config, also the name of its file

    Returns:
        PathStr: The database file
    """
    file = config_file(root, config_name)
    os.makedirs(str(root.joinpath('config')), exist_ok=True)
    conn = sqlite3.connect(str(file))
    try:
        for table in (AlasioKeyTable, AlasioConfigTable):
            conn.executescript(table.CREATE_TABLE.format(TABLE_NAME=table.TABLE_NAME))
        conn.execute(
            f'INSERT INTO "{AlasioKeyTable.TABLE_NAME}" ("key", "value") VALUES (?, ?)',
            ('Mod', EXAMPLE_MOD_NAME.encode()))
        conn.executemany(
            f'INSERT INTO "{AlasioConfigTable.TABLE_NAME}" ("task", "group", "value") '
            'VALUES (?, ?, ?)',
            ROWS)
        conn.commit()
    finally:
        conn.close()
    return file


def read_rows(file):
    """
    The rows the database holds, keyed by their storage key.

    Args:
        file (PathStr): The database file

    Returns:
        dict: key: (task, group), value: stored bytes
    """
    conn = sqlite3.connect(str(file))
    try:
        return {(task, group): value for task, group, value in conn.execute(
            f'SELECT "task", "group", "value" FROM "{AlasioConfigTable.TABLE_NAME}"')}
    finally:
        conn.close()


def snapshot_tree(folder):
    """
    Every file of a folder tree, with the size and the modification time.

    A tree that is only read answers the same snapshot before and after a run: a
    file rewritten there, or one added to it (a pack written next to its json)
    changes the snapshot.

    Bytecode caches stay out of the snapshot: a cache is a reading of a source
    file, never an edit of the mod, so a tree without them is the tree the run
    was handed.

    Args:
        folder (PathStr): Root of the tree to read

    Returns:
        dict: key: path of the file, value: (size in bytes, mtime in ns)
    """
    out = {}
    for dirpath, dirnames, filenames in os.walk(str(folder)):
        dirnames[:] = [name for name in dirnames if name != '__pycache__']
        for name in filenames:
            if name.endswith(('.pyc', '.pyo')):
                continue
            path = os.path.join(dirpath, name)
            st = os.stat(path)
            out[path] = (st.st_size, st.st_mtime_ns)
    return out


def link_mod(source, target):
    """
    Expose a folder of the checkout at a path of the test root

    POSIX uses a symbolic link. Windows uses a junction: it aliases the folder
    without the privilege a symbolic link needs, which a CI runner does not
    always grant.

    Args:
        source (PathStr): Folder of the checkout to expose
        target (PathStr): Path of the link to create
    """
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(source), str(target))
    else:
        os.symlink(str(source), str(target), target_is_directory=True)


def unlink_mod(target):
    """
    Remove the link a test root exposes a folder of the checkout with

    The link goes away by itself, never by a recursive delete of the root: a
    recursive delete follows the link into the checkout.

    Args:
        target (PathStr): Path of the link
    """
    if os.name == 'nt':
        # A junction is an empty folder entry, removed by rmdir
        os.rmdir(str(target))
    else:
        os.unlink(str(target))


@pytest.fixture
def install_root():
    """
    The project root of the test, a folder of the disposable temp of the repo

    A sweep opens its config in `<root>/config/{name}.db` and the mods next to
    the root (MOD_FOLDERS), so the config folder of the checkout belongs to the
    backends other tests start (the gui.py chain, the bind conflict probe):
    their lifespan scans every `.db` of the checkout config folder and creates
    the `alasio` table of the file it scans, which would collide with a config
    this test is creating. The root is a folder of the disposable temp of the
    repository with a config folder of its own and the shipped mod exposed next
    to it by a link, and it goes away with the test.

    Returns:
        generator: Yields PathStr of the root
    """
    root = env.ALASIO_TEMP.joinpath(f'sweep_real/{os.getpid()}/{uuid.uuid4().hex[:8]}')
    os.makedirs(str(root.joinpath('config')), exist_ok=True)
    mod = root.joinpath(EXAMPLE_MOD_FOLDER)
    link_mod(env.ALASIO_ROOT.joinpath(EXAMPLE_MOD_FOLDER), mod)
    try:
        yield root
    finally:
        unlink_mod(mod)
        shutil.rmtree(str(root), ignore_errors=True)


def wait_for_end(manager, timeout=60):
    """
    Wait for the run to end, and answer the state it was left in.

    The wait is the one the manager gives a worker (worker_wait_stopped): the
    stopped event of the entry is set by every state an entry stops in, so a
    child that crashed ends the wait at once instead of running the budget out.

    The budget covers the first import of the sweep runtime in a fresh
    interpreter, which is what a spawn child pays and the test process does not.

    Args:
        manager (ConfigSweepManager): The manager of the test
        timeout (float): Seconds to wait for the run to end

    Returns:
        str: '' when the child stopped cleanly, and the state it is still in
            when the wait ran out
    """
    manager.worker_wait_stopped(SWEEP_NAME, timeout)
    state = manager.state.get(SWEEP_NAME, None)
    if state is None or state.state == 'idle':
        return ''
    return state.state


@pytest.fixture
def manager():
    """
    A fresh manager, closed on the way out.

    Yields:
        ConfigSweepManager: The manager of the test
    """
    ConfigSweepManager.singleton_clear()
    mgr = ConfigSweepManager()
    yield mgr
    mgr.close()


@pytest.fixture
def capture():
    """
    Collect the lines the manager logs.

    Yields:
        CaptureWriter: The writer that holds the lines
    """
    with logger.mock_capture_writer() as capture:
        yield capture


class TestExampleModInstall:
    """
    The sweep child, the shipped mod and a config file, all on the real disk.
    """

    def test_the_child_sweeps_the_shipped_mod_under_the_root_it_was_handed(
            self, manager, capture, monkeypatch, install_root):
        """The rows of the config are validated by the models of ExampleMod."""
        # The sweep validates the values on its own, so a cache written next to
        # the model files would only be a reading of them. The snapshot skips
        # the caches anyway.
        monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
        config_name = f'sweep_real_{os.getpid()}'
        db_file = make_config(install_root, config_name)
        mod_tree = install_root.joinpath(f'{EXAMPLE_MOD_FOLDER}/module/config')
        before = snapshot_tree(mod_tree)

        started, reason = manager.sweep_start((config_name,), project_root=str(install_root))
        assert (started, reason) == (True, 'Success')
        assert wait_for_end(manager) == '', capture.concat()

        result, = manager.take_results()
        assert (result.config, result.mod, result.error) == (config_name, EXAMPLE_MOD_NAME, '')
        assert (result.scanned, result.checked, result.validated, result.compacted,
                result.removed, result.failed, result.skipped) == (4, 3, 1, 1, 1, 0, 0)

        # One event per row that was written, removed or failed, in table order
        events = {(event.task, event.group): event for event in result.events}
        assert list(events) == [
            ('RestartDevice', 'Scheduler'),
            ('Alas', 'Game'),
            ('NoSuchTask', 'NoSuchGroup'),
        ]
        broken = events[('RestartDevice', 'Scheduler')]
        assert (broken.new, broken.removed) == (RESET, False)
        assert broken.errors, 'the malformed value must be reported'
        compacted = events[('Alas', 'Game')]
        assert (compacted.new, compacted.removed, compacted.errors) == (RESET, False, ())
        removed = events[('NoSuchTask', 'NoSuchGroup')]
        assert (removed.new, removed.removed) == (None, True)

        # The row the model rejected and the row it accepted are both the
        # bytes this model writes now, and the leftover is gone
        assert read_rows(db_file) == {
            ('RestartDevice', 'Scheduler'): RESET,
            ('Alas', 'Game'): RESET,
            ('Device', 'Emulator'): RESET,
        }

        lines = capture.concat()
        assert lines == f"""\
INFO | [ConfigSweep] Starting sweep: 1 configs
WARNING | Config data validated at "{config_name}" RestartDevice.Scheduler: MessagePack data is malformed: trailing characters (byte 1)
INFO | Config data compacted at "{config_name}" Alas.Game
INFO | Config data removed at "{config_name}" NoSuchTask.NoSuchGroup
INFO | [ConfigSweep] "{config_name}" (mod="{EXAMPLE_MOD_NAME}"): rows=4 checked=3 validated=1 compacted=1 removed=1 skipped=0 failed=0 {result.seconds:.2f}s
INFO | [WorkerManager] Worker stopped: config_sweep, exitcode=0
"""

        # The pass only read the mod: no model file rewritten there, and no
        # file added next to them
        assert snapshot_tree(mod_tree) == before
