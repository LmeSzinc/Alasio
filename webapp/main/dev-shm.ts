/**
 * Linux /dev/shm diagnostics for crashed Chromium processes.
 *
 * Chromium creates the shared memory files of its renderer and GPU processes
 * in /dev/shm by default. When the directory is missing, not a directory or
 * not writable, the renderer aborts before painting its first frame and the
 * window never appears. Nothing is checked at normal startup: the directory is
 * only inspected after a Chromium process crashed, so the normal path pays no
 * extra I/O and the check sees the state the crash happened in.
 */
import * as fs from "fs";

export const DEV_SHM_DIR = "/dev/shm";

function describeError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Check whether the shared memory directory is usable.
 *
 * Args:
 *     dir (str): Directory to check, defaults to /dev/shm
 *     stat (function): Directory stat, defaults to fs.statSync
 *     access (function): Access check, defaults to fs.accessSync
 *
 * Returns:
 *     str | null: Reason why the directory is unusable, null when usable
 */
export function checkDevShm(
  dir: string = DEV_SHM_DIR,
  stat: (path: string) => { isDirectory: () => boolean } = fs.statSync,
  access: (path: string, mode: number) => void = fs.accessSync,
): string | null {
  try {
    if (!stat(dir).isDirectory()) {
      return `${dir} is not a directory`;
    }
  } catch (error) {
    return `${dir} is not usable: ${describeError(error)}`;
  }
  try {
    access(dir, fs.constants.W_OK | fs.constants.X_OK);
  } catch (error) {
    return `${dir} is not usable: ${describeError(error)}`;
  }
  return null;
}

/**
 * Diagnose a Chromium process crash: whether it happened because /dev/shm is
 * unusable.
 *
 * Only Linux without --disable-dev-shm-usage creates shared memory in
 * /dev/shm; a clean exit or a process the app killed itself is not a crash
 * this report is about. The directory is only checked after the crash.
 *
 * Args:
 *     reason (str): Crash reason of the process-gone event (`crashed`,
 *         `abnormal-exit`, `oom`, ...)
 *     platform (str): Current platform, defaults to `process.platform`
 *     disableDevShmUsage (bool): True when the caller already passed
 *         --disable-dev-shm-usage. Defaults to False
 *     check (function): Directory check, defaults to checkDevShm
 *
 * Returns:
 *     str | null: Reason why /dev/shm is unusable, null when the crash is not
 *         about /dev/shm
 */
export function shouldReportDevShmCrash(
  reason: string,
  platform: NodeJS.Platform = process.platform,
  disableDevShmUsage = false,
  check: () => string | null = checkDevShm,
): string | null {
  if (platform !== "linux") return null;
  if (disableDevShmUsage) return null;
  if (reason === "clean-exit" || reason === "killed") return null;
  return check();
}

/**
 * Message shown when the shared memory directory is unusable.
 *
 * Args:
 *     reason (str): Reason returned by checkDevShm()
 *
 * Returns:
 *     str: Multi-line message with the fix hints
 */
export function devShmErrorMessage(reason: string): string {
  return [
    `Alasio cannot start: ${reason}.`,
    "Chromium needs a writable /dev/shm to create shared memory for its renderer processes.",
    "Mount a tmpfs there (sudo mount -t tmpfs -o mode=1777 tmpfs /dev/shm) or fix its permissions (sudo chmod 1777 /dev/shm), then start Alasio again.",
  ].join("\n");
}
