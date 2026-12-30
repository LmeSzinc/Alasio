import type { WORKER_STATE } from "$lib/components/aside/types";
import { t } from "$lib/i18n";

/**
 * Localized label of a worker state, as the status shown at the right of the
 * Scheduler card's title row and of the task list page.
 *
 * Shared by both so the two never disagree about what a state is called.
 * Unknown states fall back to their raw value.
 */
export function workerStateLabel(workerState: WORKER_STATE): string {
  if (workerState === "idle") return t.Scheduler.Idle();
  if (workerState === "starting") return t.Scheduler.Starting();
  if (workerState === "running") return t.Scheduler.Running();
  if (workerState === "disconnected") return t.Scheduler.Disconnected();
  if (workerState === "error") return t.Scheduler.Error();
  if (workerState === "scheduler-stopping") return t.Scheduler.SchedulerStopping();
  if (workerState === "scheduler-waiting") return t.Scheduler.SchedulerWaiting();
  if (workerState === "killing") return t.Scheduler.Killing();
  if (workerState === "force-killing") return t.Scheduler.ForceKilling();
  if (workerState === "restarting") return t.Scheduler.Restarting();
  if (workerState === "updating") return t.Scheduler.Updating();
  if (workerState === "resuming") return t.Scheduler.Resuming();
  return workerState;
}
