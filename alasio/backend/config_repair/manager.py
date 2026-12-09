"""
The one-shot repair process of the backend, in the lifecycle of a worker.

The backend repairs every config of the install once after it starts, and it must
not do that work on its own loop: a pass decodes every row of every config, which
is CPU work that would compete with the API for the GIL and would keep a heap of
decoded rows alive in a process that serves requests for hours. So the backend
spawns one process, hands it the list of configs, and only replays the results.

The process is a WorkerManager child rather than a hand rolled subprocess: the
manager already owns the three ways a child has to die with its parent (explicit
close(), daemon, and the pipe EOF a child sees when the backend is killed
outright), see alasio.backend.worker.manager. The repair only answers the process
it wants and what to do with an incoming result; the pipe, the "starting"
window, the recv thread and the terminate/kill escalation are inherited.

One process for every config, not one per config: the number of processes is the
CPU ceiling of the run, and a single threaded child at the lowest priority is
"work that only runs when nobody else wants the CPU". One config at a time also
means the models of a mod stay loaded for the configs of that mod.
"""
import threading

from alasio.backend.app.restart.restart_manager import RESTART_MANAGER
from alasio.backend.config_repair.entry import config_repair_entry
from alasio.backend.worker.manager import WORKER_STOPPED_STATE, WORKER_STOPPING_STATE, WorkerManager, WorkerState, \
    WORKER_STATE
from alasio.config.repair.model import ConfigRepairResult
from alasio.logger import logger

# Name of the single entry of the manager: the repair runs once per backend
# process, it is not a per-config resource like a worker
REPAIR_NAME = 'config_repair'


class ConfigRepairManager(WorkerManager):
    """
    The repair subprocess of this backend, in the lifecycle of a worker.

    Only repair_start() and the inherited close() are used: the worker entry
    points (worker_start / worker_kill / the restart flow) are not, a repair has
    no config to schedule and no state to resume. They are inherited rather than
    removed because the lifecycle that matters -- the pipe, the recv thread, the
    disconnect handler and close() -- is exactly the worker one.

    The results of a run are kept until the service takes them: they are the
    summary of a run that is over, not a state of this object.
    """

    # The repair is a one-shot child: it closes its pipe when the whole install
    # has been repaired, so the wait of the disconnect handler starts at the very
    # end of a run that took minutes. The budget of a worker (0.5s) is tuned for
    # the moment a stopped worker is shown as stopped, and it reads a child that
    # is only slow to be reaped as one that crashed; here nothing waits on that
    # number, so a repair is given the room a process needs to be reaped on a
    # busy machine
    exit_wait_timeout = 5.0

    def __init__(self):
        super().__init__()
        # Jobs handed to the child. Written under the lock before the spawn and
        # read by _spawn_process; the spawn copies them, so repair_start() drops
        # them as soon as the process exists
        self._jobs = ()
        # Results of the run in flight, appended by the recv thread in the order
        # the child sent them and taken by take_results. One per config, because
        # a job is a config and a config is repaired once per run
        self._results = []
        # How many of them the run has answered, and whether it is over: a
        # caller waits on this condition instead of asking again and again, see
        # wait_progress(). The condition is also the lock of the results, so a
        # result and the wake-up of its waiter are one step
        self._progress = 0
        self._run_ended = False
        self._results_lock = threading.Condition()
        # Set by close(): a manager that is going away does not collect a result
        # that arrives while it shuts down
        self._closed = False

    def repair_start(self, jobs, project_root=''):
        """
        Start the repair process of this backend.

        A repair started while the backend is restarting would be killed by the
        restart and never resumed (it is not a worker), so it is refused instead
        of being queued.

        Args:
            jobs (tuple[str, ...]): Config names to repair, in order.
            project_root (str): Root of the install, the tree the mods declare in.

        Returns:
            tuple[bool, str]: Whether started, and the reason when it was not.
        """
        with self._lock:
            if RESTART_MANAGER.frozen or RESTART_MANAGER.flow_running or self.restarting:
                return False, 'backend is restarting'
            state = self.state.get(REPAIR_NAME, None)
            if state is None:
                state = WorkerState(mod=REPAIR_NAME, config=REPAIR_NAME, state='idle')
                self.state[REPAIR_NAME] = state
            if state.state not in ('idle', 'error'):
                return False, f'already running, state="{state.state}"'
            self._jobs = tuple(jobs)
            with self._results_lock:
                self._results = []
                self._progress = 0
                self._run_ended = False
                self._closed = False
            state.pending_restart = False
            child_conn = self._mark_starting_locked(state)

        self.on_worker_info(REPAIR_NAME, f'[ConfigRepair] Starting repair: {len(self._jobs)} configs')
        try:
            return self._worker_start_process(
                state, REPAIR_NAME, REPAIR_NAME, child_conn, project_root=project_root)
        except Exception as e:
            # _worker_start_process already returned the entry to a stopped
            # state: the repair is maintenance, a spawn that fails is a warning
            logger.warning(f'[ConfigRepair] Failed to start: {e}')
            return False, str(e)
        finally:
            # The child was built with the tuple as it was at that moment and
            # the spawn pickled it before start() returned, so the names of the
            # run are the input of one spawn, not a state of this manager
            self._jobs = ()

    def _spawn_process(self, mod, config, child_conn, project_root='', mod_root='', path_main=''):
        """
        Create the repair process of this backend, without starting it.

        The target is declared in a module that imports nothing at module level,
        so the backend keeps a light reference to it, see
        alasio/backend/config_repair/entry.py.

        Args:
            mod (str): Name of the entry, not a mod
            config (str): Name of the entry, not a config
            child_conn (Connection): The child end of the pipe
            project_root (str): Root of the install
            mod_root (str): Unused, the repair runs no mod entry file
            path_main (str): Unused, the repair runs no mod entry file

        Returns:
            multiprocessing.Process: The process, not started yet
        """
        return self._ctx.Process(
            target=config_repair_entry,
            args=(self._jobs, child_conn, project_root),
            name=REPAIR_NAME,
            daemon=True,
        )

    @staticmethod
    def _recv_thread_name(config):
        """
        The thread of the repair is named after the run, not after a config.

        Args:
            config (str): Unused, the repair runs once

        Returns:
            str: Name of the thread
        """
        return REPAIR_NAME

    def _handle_config_event(self, data, worker):
        """
        Keep the result of one config, and log it now.

        A whole run of a large install takes minutes; logging each config as its
        result arrives is what makes the run visible while it happens instead of
        only at the end.

        The result names its own config, so the entry it arrived on is not what
        places it: a repair has one entry and every config of the run is a job of
        that entry.

        Args:
            data (bytes): The msgpack result of one config
            worker (WorkerState): The entry the data came from, unused
        """
        result = ConfigRepairResult.decode(data)
        if result is None:
            return
        with self._results_lock:
            if not self._closed:
                self._results.append(result)
                self._progress += 1
                # A caller waiting on the run moves now, not at its next look
                self._results_lock.notify_all()
        result.log()

    def on_worker_state(self, config: str, state: WORKER_STATE):
        """
        Mark the run over when its entry stops, and wake the waiter.

        The repair child answers by results, not by state: the only states of
        its entry are the ones this manager sets, and the last of them means no
        more result can arrive. A caller waiting on the run leaves at once, a
        crash and a close during shutdown included.

        Args:
            config (str): Entry that changed state
            state (WORKER_STATE): The state it reached
        """
        super().on_worker_state(config, state)
        if config != REPAIR_NAME:
            return
        if state not in WORKER_STOPPED_STATE and state not in WORKER_STOPPING_STATE:
            return
        with self._results_lock:
            self._run_ended = True
            self._results_lock.notify_all()

    def wait_progress(self, seen, timeout=None):
        """
        Block until the run answers another result, ends, or the budget runs out.

        Nothing is polled: the recv thread wakes the caller the moment a result
        is decoded, and the entry ends the wait when it stops, so a wait of 30
        seconds is a silence of 30 seconds rather than 30 looks at a counter.

        Args:
            seen (int): Results the caller has already accounted for.
            timeout (float): Longest silence to accept, None to wait until a
                result arrives or the run ends.

        Returns:
            tuple[int, bool]: Results the run has answered so far, and whether
                it ended. ``(seen, False)`` means the budget ran out with the
                child silent.
        """
        with self._results_lock:
            if not self._run_ended and self._progress == seen:
                # wait_for, not wait: a wake-up that is not one of the two the
                # caller waits for must not read as a budget that ran out
                self._results_lock.wait_for(
                    lambda: self._run_ended or self._progress != seen, timeout)
            return self._progress, self._run_ended

    def take_results(self):
        """
        Pop the results of the last run: taking them is dropping them.

        A result is a one-shot outcome, not a state of the manager. The list is
        swapped for an empty one, so the events of every config of the run stop
        being reachable from here as soon as the caller has them.

        Returns:
            list[ConfigRepairResult]: One per config that answered, in the order
                the child sent them. Empty when the run ended without a result.
        """
        with self._results_lock:
            results, self._results = self._results, []
            return results

    def close(self):
        """
        Stop the child, and drop what the run left behind.

        The inherited close() terminates the process; this class adds the two
        pieces that belong to one run rather than to the manager -- the names
        handed to the child and the results nobody took, which is exactly the
        case of a backend that shuts down while the repair runs.
        """
        super().close()
        with self._results_lock:
            self._closed = True
            self._results = []
            # A backend that shuts down leaves no run to wait for, whatever
            # state the entry was in when it was cleared
            self._run_ended = True
            self._results_lock.notify_all()
        self._jobs = ()


CONFIG_REPAIR_MANAGER = ConfigRepairManager()
