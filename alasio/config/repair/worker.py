"""
Repair the stored rows of one config once per worker process.

A worker starts a task with the values it has just read, and a repair writes
back exactly those values: the read path replaces an argument it cannot
validate with the model default, and a pass stores that object. The write-back
is therefore database hygiene, not preparation of the task, and it has no
reason to hold the task start. This module runs the pass beside the task
instead of before it.

The pass runs once, at the first task the worker starts, and never again in
that process. The worker scheduler requests it explicitly after it binds the
task, so a config constructed directly, by a test or a dev tool, never writes
back; the worker itself is built on that same request. A later task start
reads whatever the database then holds: a row that is broken again is still
answered by the fallback of the read path, so a second write-back changes
nothing a task does, and the process is not worth the extra lock on every task
switch. The one pass covers every row of the config, not the groups of the task
it happened to start with.

The pass runs with ``compact=True``, the same repair and compaction as the
background sweep: an older row is rewritten into the bytes this model writes at
the first task start of the process, instead of waiting for the sweep. Writing
it back changes no value a reader sees, and a row that is already stored the
way its model writes it produces no plan, so a clean config takes no lock and
pays only one decode per row in the background. The pass never deletes: the
worker hands over a snapshot of the rows it read, and telling a leftover from a
live row needs a full table scan, which is the sweep's job.
"""
from threading import Lock, Thread

from alasio.config.repair.core import ConfigRepair
from alasio.logger import logger


class WorkerRepair:
    """
    The repair of one config, run in a daemon thread at the first task start.

    The caller hands over the snapshot of the config table it already holds, so
    the pass never queries the table to find the rows: the worker read them to
    bind its groups anyway. A row that is already stored the way its model
    writes it needs no lock at all, so a clean config costs one decode per row
    in the background and nothing else. A row that is not is written back once,
    at the first task start of the process: a later task start hands over
    nothing, so the same process never writes a row twice.

    Nothing of the snapshot stays here: the thread is dropped when it ends, and
    a second task start does not hand the rows over again.

    Attributes:
        mod (ModBase): The mod that owns the config, provides the index and
            models.
        config_name (str): Config database name.
    """

    def __init__(self, mod, config_name):
        """
        Args:
            mod (ModBase): The mod that owns the config.
            config_name (str): Config database name.
        """
        self.mod = mod
        self.config_name = config_name
        # True once a pass was started: this process repairs its config once
        self._started = False
        # The running pass, None before the first request and after it ends
        self._thread = None
        # Guards the fields above: the pass settles in another thread while the
        # caller may be asking for the next one
        self._lock = Lock()

    def request(self, rows):
        """
        Repair the config from this snapshot, if this process has not done so.

        Returns immediately: the task starts with the values it has already
        read, and those are the values the pass would write. A request after
        the first one starts nothing, whether the pass is running or done.

        Args:
            rows (dict[tuple[str, str], bytes]): The rows of the config table,
                as the caller read them. The pass gets a shallow copy, taken
                here on the caller's thread: the caller keeps its snapshot and
                drops it on release(), which clears the very dict it passed
                in, and the thread drops its copy when the pass ends. The
                values are bytes, so the copy only duplicates the keys and
                the pointers, not the rows themselves.

        Returns:
            bool: True when a pass was started.
        """
        if self._started:
            # The flag only ever goes from False to True, so a read outside the
            # lock can answer for every start after the first one: the common
            # case of a task switch never takes the lock
            return False
        with self._lock:
            # A second caller can have read the flag before the first one set
            # it, so the answer is taken again under the lock
            if self._started:
                return False
            self._started = True
            # The caller releases the config right after the task start, which
            # clears the snapshot it handed over: the pass reads its own copy,
            # so a release can never leave it with an empty or half table.
            # request_repair() calls this under the config lock and
            # release() takes the same lock, so the copy cannot interleave with
            # a clear
            snapshot = dict(rows)
            self._thread = Thread(
                target=self._run, args=(snapshot,),
                name=f'ConfigRepair-{self.config_name}', daemon=True)
            self._thread.start()
            return True

    def wait(self, timeout=None):
        """
        Wait for the pass that is running, if any.

        Nothing in the runtime waits: the task starts with the values it has
        already read, and the write-back is hygiene. This exists for a caller
        that has to observe the write-back before it goes on, which is what a
        test of this class does.

        Args:
            timeout (float): Seconds to wait, None to wait as long as the pass
                runs.

        Returns:
            bool: True when no pass is running any more.
        """
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _run(self, rows):
        """
        Run the one pass, then drop the rows it was handed.

        A failure is logged and dropped as well: the values the task already
        holds are the ones the pass would have written, so a repair that cannot
        run must not take the task with it. There is no retry: the next task
        start reads the fallback value anyway.

        Args:
            rows (dict[tuple[str, str], bytes]): The rows of the config table.
        """
        try:
            self._repair(rows)
        finally:
            with self._lock:
                # A thread object keeps the arguments it was started with, and
                # those arguments hold the bytes of every row of the snapshot.
                # The pass is done with them, and this process will not run
                # another one, so the last reference to the whole config table
                # goes with the thread
                self._thread = None

    def _repair(self, rows):
        """
        Run the pass and write its events to the log of this process.

        Args:
            rows (dict[tuple[str, str], bytes]): The rows of the config table.
        """
        try:
            repair = ConfigRepair(
                self.mod, self.config_name, clean=False, compact=True).run(rows=rows)
        except Exception as e:
            logger.warning(f'Config data repair failed at "{self.config_name}": {e}')
            return
        # A pass is silent: only the rows it wrote, removed or failed produce a
        # line, and each event names its own reason
        for event in repair.events:
            event.log(self.config_name)
