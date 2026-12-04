"""
The startup repair of the backend: wait for the startup work, then one child.

The repair is maintenance and it is CPU work, so it has to yield to everything
the user is waiting for: the bytecode compilation of the release and the warmup
of the models of every mod. The service therefore waits for those two background
jobs to end -- events, not a guessed delay -- and then for the startup flow,
which runs the update check (and may apply mod updates) before the process
serves its configs. Only then does it spawn the repair process.

The configs to repair are the ones the backend already knows about: the scan of
the config folder is what `ConfigScanSource` holds, and the lifespan runs it
before this service starts. Asking that source for a refresh reuses the cached
scan when it is still fresh, instead of maintaining a second list of the configs
of the install.

A failed run never reaches the lifespan: a repair that could not start or that
died leaves the configs exactly as they were, and the next start (or a worker
starting a task) repairs them.
"""
import time

import trio

from alasio.backend.app.restart.restart_manager import RESTART_MANAGER
from alasio.backend.config_repair.manager import CONFIG_REPAIR_MANAGER, REPAIR_NAME
from alasio.backend.pyc_warm.manager import PYC_WARM_MANAGER, WARMUP_NAME
from alasio.backend.topic.scan import ConfigScanSource
from alasio.config.entry.preload import MOD_PRELOAD
from alasio.config.repair.model import ConfigRepairResult
from alasio.ext import env
from alasio.logger import logger

# Seconds the run may answer nothing before it is treated as stuck. The budget
# restarts with every result: one child repairs every config of the install, so
# a large install legitimately takes longer than this, and only silence is
# evidence of a child that stopped making progress
STALL_TIMEOUT = 30.0


class ConfigRepairService:
    """
    The one repair of this backend process, and the only handle on its child.

    The lifespan holds this object and nothing else of the repair: run() starts
    the work, close() releases the process whatever state it reached. The
    manager behind it is an implementation detail of those two calls.

    Attributes:
        manager (ConfigRepairManager): The child the run is spawned in.
    """

    def __init__(self, manager=CONFIG_REPAIR_MANAGER):
        """
        Args:
            manager (ConfigRepairManager): The manager of the repair process,
                the process-wide one unless a test hands in its own.
        """
        self.manager = manager

    async def run(self):
        """
        [trio] Wait for the startup work, then repair every config once.
        """
        try:
            await self._wait_idle()
            await self._wait_startup()
            await self.run_once()
        except Exception as e:
            # Maintenance: a failed run must never reach the lifespan
            logger.warning(f'[ConfigRepair] Run failed: {e}')
            logger.exception(e)

    def close(self):
        """
        Stop the repair process of this backend, if it is still running.

        A repair is a one-shot maintenance child: whatever it had not written
        when the backend stops is picked up by the next start, or by a worker
        that reads the config, so closing it loses nothing. The call belongs to
        the service rather than to the caller: this is the only object of the
        repair the backend holds, and a backend that closes the two ends
        separately would have to know which one owns the process.
        """
        self.manager.close()

    async def _wait_idle(self):
        """
        [trio] Wait until the startup CPU work of the backend ended.

        The bytecode warmup is waited for as long as it runs: it is the heaviest
        thing a fresh start does, and a repair started next to it would compete
        with the compilation for the same cores. A backend that is shutting down
        abandons the wait (the thread ends when the warmup child is closed).
        """
        await trio.to_thread.run_sync(
            lambda: PYC_WARM_MANAGER.worker_wait_stopped(WARMUP_NAME),
            abandon_on_cancel=True,
        )

        # The models and the json of every mod, two threads per mod in this
        # process. A whole install warms in well under a second; one that is
        # still not done after 30s is stuck (a slow disk, an antivirus reading
        # every file), and the repair starts without it: it loads the models it
        # needs by itself.
        with trio.move_on_after(30):
            await MOD_PRELOAD.wait_all()

    async def _wait_startup(self):
        """
        [trio] Wait for the startup flow, the update check included, to end.

        The startup flow owns the backend while it runs the full update, and a
        full update may replace the mod files whose models the repair reads. It
        also makes repair_start() refuse the child, so waiting here is what lets
        the one repair of this process happen instead of being skipped.

        `RESTART_MANAGER.startup_completed` is set when the startup ended and
        the process keeps running; there is no timeout, the repair simply runs
        once the backend is ready for it. A startup that applied an update hands
        the process over instead and never sets the event: this task ends with
        the process, and the new one runs its own repair.
        """
        await RESTART_MANAGER.startup_completed.wait()

    async def run_once(self):
        """
        [trio] Repair the configs the backend scans, in one child process.
        """
        jobs = await self._configs()
        if not jobs:
            logger.info('[ConfigRepair] No config to repair')
            return

        start = time.perf_counter()
        results = await self._repair(jobs)
        if results is None:
            # Never started: the log already says why, and a summary would read
            # as "repaired nothing" while the run never happened
            return
        ConfigRepairResult.log_finished(results, time.perf_counter() - start, expected=len(jobs))

    async def _configs(self):
        """
        [trio] The configs of the install, as the backend already scanned them.

        `ConfigScanSource` is the scan of the config folder the backend serves:
        it is built at startup (the lifespan creates the first config through
        it) and its refresh reuses a scan younger than its freshness window. The
        repair only reads the names off it -- rescans and the gui.db bookkeeping
        stay the scan's business.

        Returns:
            tuple[str, ...]: Config names to repair, in the order gui.db shows.
        """
        source = ConfigScanSource()
        await source.reinit()
        return tuple(source.data)

    async def _repair(self, jobs):
        """
        Start the one repair process, wait for it, and take its results.

        The child is spawned with the project root of this process: it is a
        fresh interpreter, so without the root it would resolve the config
        folder against the cwd it inherited, which is only the install by
        accident of how the backend was started.

        Args:
            jobs (tuple[str, ...]): Config names to repair.

        Returns:
            list[ConfigRepairResult] | None: None when the run never started.
        """
        try:
            started, reason = await trio.to_thread.run_sync(
                self.manager.repair_start, jobs, str(env.PROJECT_ROOT))
        except Exception as e:
            logger.warning(f'[ConfigRepair] Failed to start: {e}')
            return None
        if not started:
            logger.info(f'[ConfigRepair] Skip this run: {reason}')
            return None

        # The repair reads a few dozen rows per config, so a run that answers
        # nothing for STALL_TIMEOUT seconds is stuck (a lock held by another
        # process, a disk that stopped answering), not slow. Every result the
        # child sends restarts the budget: a config that took minutes to repair
        # is still a run that moves, and the run is killed only when the child
        # goes quiet for the whole budget.
        #
        # Nothing here is polled. wait_progress() blocks on the condition the
        # recv thread notifies when it decodes a result, and on the end of the
        # entry: the timeout is the longest silence accepted, not a look at a
        # counter every second.
        #
        # abandon_on_cancel: a backend shutdown must not hold this task. The
        # abandoned thread leaves as soon as the run ends, which close() does
        # on the way out (it kills the child and marks the run over).
        answered = 0
        while True:
            progress, ended = await trio.to_thread.run_sync(
                lambda: self.manager.wait_progress(answered, STALL_TIMEOUT),
                abandon_on_cancel=True,
            )
            if ended:
                break
            if progress != answered:
                # A result arrived: the child is moving, so the silence that
                # would be a stall starts again from this one
                answered = progress
                continue
            logger.warning(
                f'[ConfigRepair] No result for {STALL_TIMEOUT:g}s, killed')
            await trio.to_thread.run_sync(self.manager.worker_force_kill, REPAIR_NAME)
            break
        return self.manager.take_results()


CONFIG_REPAIR = ConfigRepairService()
