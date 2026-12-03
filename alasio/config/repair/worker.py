"""
Repair the stored rows of one config in a thread of the worker process.

A worker starts a task with the values it has just read, and a repair writes
back exactly those values: the read path replaces an argument it cannot
validate with the model default, and a pass stores that object. The write-back
is therefore database hygiene, not preparation of the task, and it has no
reason to hold the task start. This module runs the pass beside the task
instead of before it.

The pass runs with ``compact=False``. A worker needs the rows it reads to be
valid; rewriting a row that only differs in the bytes a writer would produce
(a deleted arg, an entry restating a default) is the job of the background
sweep, because doing it here would take the write lock on every task start for
a row no reader can observe differently. The pass also never deletes: the
worker hands over a snapshot of the rows it read, and telling a leftover from a
live row needs a full table scan, which is the sweep's second job.
"""
from threading import Lock, Thread

from alasio.config.repair.core import ConfigRepair
from alasio.logger import logger


class WorkerRepair:
    """
    The repair of one config, run in a daemon thread of the worker process.

    The caller hands over the snapshot of the config table it already holds, so
    the pass never queries the table to find the rows: the worker read them to
    bind its groups anyway. A row that is already stored the way its model
    writes it needs no lock at all, so a clean config costs a decode per row in
    the background and nothing else.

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
        # Storage keys a settled pass has validated. Only the rows that
        # appeared since are handed to the next pass.
        self._checked = set()
        # The running pass, None before the first request
        self._thread = None
        # Guards both fields: the pass settles in another thread while the
        # caller may be asking for the next one
        self._lock = Lock()

    def request(self, rows):
        """
        Validate the rows no pass has seen yet, in a daemon thread.

        Returns immediately: the task starts with the values it has already
        read, and those are the values the pass would write. At most one pass
        runs at a time; a request that arrives while one is running is left to
        the next task start, which finds the rows the running pass did not
        cover.

        Args:
            rows (dict[tuple[str, str], bytes]): The rows of the config table,
                as the caller read them. The pending subset is copied here,
                because the caller drops its snapshot on the next release().

        Returns:
            bool: True when a pass was started.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                # A second pass would validate the same rows and fight the
                # first one for the same write lock
                return False
            pending = {key: value for key, value in rows.items() if key not in self._checked}
            if not pending:
                return False
            self._thread = Thread(
                target=self._run, args=(pending,),
                name=f'ConfigRepair-{self.config_name}', daemon=True)
            self._thread.start()
            return True

    def release(self):
        """
        Forget which rows were validated.

        Called when the caller drops the snapshot the rows were read into: the
        next task start hands over the rows it reads then, whatever a pass saw
        before.
        """
        with self._lock:
            self._checked.clear()

    def _run(self, rows):
        """
        Run one pass and write its events to the log of this process.

        A failure is logged and dropped: the values the task already holds are
        the ones the pass would have written, so a repair that cannot run must
        not take the task with it. The rows are not marked as checked then,
        and the next task start tries again.

        Args:
            rows (dict[tuple[str, str], bytes]): The pending rows, owned by
                this thread.
        """
        try:
            repair = ConfigRepair(
                self.mod, self.config_name, clean=False, compact=False).run(rows=rows)
        except Exception as e:
            logger.warning(f'Config data repair failed at "{self.config_name}": {e}')
            return
        # A pass is silent: only the rows it wrote, removed or failed produce a
        # line, and each event names its own reason
        for event in repair.events:
            event.log(self.config_name)
        with self._lock:
            # Rows that failed are checked too: a pass reached a verdict on
            # them, and the next task start must not retry the same rows on
            # every switch. release() is how that verdict is forgotten.
            self._checked.update(rows)
