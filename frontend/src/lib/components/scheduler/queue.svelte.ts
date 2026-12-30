import type { WORKER_STATE } from "$lib/components/aside/types";
import { useTopic } from "$lib/ws";
import type { TaskItem, TaskQueueData, TaskQueueI18n, TaskRunningData } from "./types";

/**
 * The scheduler queues of one config, as the task widgets read them.
 *
 * Subscribes the four topics the Scheduler card and the task list page share:
 * Worker (state per config), TaskQueue (pending / waiting), TaskQueueI18n
 * (translated task names) and TaskRunning (the running task). `useTopic` is
 * one shared client, so mounting several consumers adds no connection.
 *
 * The values are exposed as getters: reading `queue.taskRunning` inside a
 * template or a `$derived` tracks it, while destructuring the result would
 * freeze the value at call time.
 *
 * Args:
 *     getConfigName (() => str): Current config name, read reactively
 *
 * Returns:
 *     dict: reactive views `workerState`, `taskRunning`, `taskPending`,
 *         `taskWaiting` (the task names of both lists already translated)
 */
export function useTaskQueue(getConfigName: () => string) {
  const workerClient = useTopic<Record<string, WORKER_STATE> | undefined>("Worker");
  const taskQueueClient = useTopic<TaskQueueData>("TaskQueue");
  const taskQueueI18nClient = useTopic<TaskQueueI18n>("TaskQueueI18n");
  const taskRunningClient = useTopic<TaskRunningData>("TaskRunning");

  // Translate task name
  function getTaskName(task: string | null | undefined): string {
    if (!task) {
      return "";
    }
    const i18n = taskQueueI18nClient.data;
    if (!i18n) {
      return task;
    }
    return i18n[task] || task;
  }

  const workerState = $derived<WORKER_STATE>(workerClient.data?.[getConfigName()] || "idle");
  const taskRunning = $derived(getTaskName(taskRunningClient.data));
  // The queue lists feed both the task rows and the summary counts of the
  // scheduler, so the two can never disagree
  const taskPending = $derived(
    (taskQueueClient.data?.pending || []).map((task) => ({ ...task, TaskName: getTaskName(task.TaskName) })),
  );
  const taskWaiting = $derived(
    (taskQueueClient.data?.waiting || []).map((task) => ({ ...task, TaskName: getTaskName(task.TaskName) })),
  );

  return {
    get workerState(): WORKER_STATE {
      return workerState;
    },
    get taskRunning(): string {
      return taskRunning;
    },
    get taskPending(): TaskItem[] {
      return taskPending;
    },
    get taskWaiting(): TaskItem[] {
      return taskWaiting;
    },
  };
}
