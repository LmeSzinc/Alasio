import { DEFAULT_TIME_DISPLAY, DEFAULT_TIME_MS } from "../arg/utils.svelte";
import type { TaskItem } from "../scheduler/types";

/** Where an agenda row comes from */
export type AgendaRowKind = "running" | "pending" | "waiting";

/** How far the scheduled time of a group is from now */
export type AgendaKind = "now" | "today" | "tomorrow" | "date" | "later";

export interface AgendaRow {
  /** Task name, already translated by the caller */
  name: string;
  kind: AgendaRowKind;
  /**
   * Short time column: `HH:mm:ss` of the NextRun. Null for the running and
   * pending rows, whose label follows from the kind ("running" / "queued").
   */
  shortTime: string | null;
  /**
   * Full date-time column, `YYYY/M/D HH:mm:ss`; the default time sentinel
   * (a task never scheduled) keeps its own display; empty for a running task
   */
  fullTime: string;
}

export interface AgendaGroup {
  kind: AgendaKind;
  /** Unique key of the group; `date:YYYY/M/D` for a date group */
  key: string;
  /** Date of a day group (today / tomorrow / date), `YYYY/M/D`; null for now / later */
  date: string | null;
  rows: AgendaRow[];
}

export interface AgendaInput {
  /** Name of the running task, empty when no task is running */
  taskRunning?: string | null;
  /** Due tasks of the queue (NextRun reached) */
  taskPending?: TaskItem[];
  /** Tasks scheduled later (NextRun in the future) */
  taskWaiting?: TaskItem[];
}

/** Day distance from today that moves a waiting task into the `later` group */
export const LATER_DAYS = 7;

const DAY_MS = 24 * 60 * 60 * 1000;

interface Planned {
  row: AgendaRow;
  at: number;
}

interface DayBucket {
  diff: number;
  date: string;
  entries: Planned[];
}

/** Epoch milliseconds of a NextRun value (epoch seconds or an ISO string) */
function toEpochMs(value: number | string): number {
  const ms = typeof value === "number" ? value * 1000 : Date.parse(value);
  return Number.isFinite(ms) ? ms : Number.NaN;
}

/**
 * Calendar day number of the local date of a timestamp.
 *
 * The local year / month / day are re-read through Date.UTC so the arithmetic
 * happens on a 24 hour grid without DST: comparing two calendar days is exact
 * even across a 23 or 25 hour local day.
 */
function dayNumber(ms: number): number {
  const date = new Date(ms);
  return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY_MS);
}

const pad = (value: number) => String(value).padStart(2, "0");

/** Clock of the default time display, `00:00:00` */
const DEFAULT_TIME_CLOCK = DEFAULT_TIME_DISPLAY.slice(-8);

/**
 * Whether a timestamp is the default time sentinel of the config layer.
 *
 * The sentinel is the fixed instant `2020-01-01T00:00:00Z` of a task that was
 * never scheduled; it is shown as its own wall clock instead of being shifted
 * into the local timezone.
 */
function isDefaultTime(ms: number): boolean {
  return ms === DEFAULT_TIME_MS;
}

/** Short time column: local `HH:mm:ss`, `00:00:00` for the default time */
export function formatClock(ms: number): string {
  if (isDefaultTime(ms)) return DEFAULT_TIME_CLOCK;
  const date = new Date(ms);
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** Local `YYYY/M/D` of a timestamp (the date of a day group) */
export function formatDate(ms: number): string {
  const date = new Date(ms);
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`;
}

/** Full time column: local `YYYY/M/D HH:mm:ss`, the default time as `2020-01-01 00:00:00` */
export function formatFullTime(ms: number): string {
  if (isDefaultTime(ms)) return DEFAULT_TIME_DISPLAY;
  const date = new Date(ms);
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()} ${formatClock(ms)}`;
}

/** Ascending by time; entries without a usable time go last */
function sortByAt(entries: Planned[]): Planned[] {
  const order = (value: number) => (Number.isFinite(value) ? value : Number.POSITIVE_INFINITY);
  return [...entries].sort((a, b) => order(a.at) - order(b.at));
}

/**
 * Groups the queues of the scheduler into the agenda of the task queue page.
 *
 * The groups follow the time distance, not the queue a task comes from: a
 * task whose NextRun has passed (running, pending and stale waiting rows) is
 * shown under `now`; the waiting tasks split by local calendar day into
 * `today`, `tomorrow`, one `date` group per day up to LATER_DAYS - 1 days
 * ahead, and a single `later` group from LATER_DAYS days on. Empty groups are
 * left out, `now` included.
 *
 * Every timestamped row carries both columns: the short clock time and the
 * full date-time; the running and pending rows leave the short column to
 * their kind ("running" / "queued").
 *
 * A NextRun carrying the default time sentinel of the config layer (a task
 * never scheduled) keeps the sentinel wall clock `2020-01-01 00:00:00`
 * instead of being converted into the local timezone.
 *
 * Args:
 *     now (int): Epoch milliseconds of the current time (Date.now())
 *     input (AgendaInput): Running task name and the two queue lists, names
 *         already translated
 *
 * Returns:
 *     AgendaGroup[]: groups in display order, rows ascending by time
 */
export function buildAgenda(now: number, input: AgendaInput = {}): AgendaGroup[] {
  const nowMs = Number.isFinite(now) ? now : Date.now();
  const todayNumber = dayNumber(nowMs);

  const runningRows: AgendaRow[] = input.taskRunning
    ? [{ name: input.taskRunning, kind: "running", shortTime: null, fullTime: "" }]
    : [];

  const pendingRows: AgendaRow[] = (input.taskPending ?? []).map((task) => {
    const at = toEpochMs(task.NextRun);
    return {
      name: task.TaskName,
      kind: "pending",
      shortTime: null,
      fullTime: Number.isFinite(at) ? formatFullTime(at) : String(task.NextRun),
    };
  });

  const expired: Planned[] = [];
  const dayBuckets = new Map<number, DayBucket>();
  const later: Planned[] = [];

  for (const task of input.taskWaiting ?? []) {
    const at = toEpochMs(task.NextRun);
    const name = task.TaskName;
    // A row without a usable time cannot be placed on the calendar; it is
    // kept visible at the top instead of being dropped
    if (!Number.isFinite(at)) {
      expired.push({ row: { name, kind: "waiting", shortTime: null, fullTime: String(task.NextRun) }, at });
      continue;
    }
    const waitingRow = (): AgendaRow => ({
      name,
      kind: "waiting",
      shortTime: formatClock(at),
      fullTime: formatFullTime(at),
    });
    if (at <= nowMs) {
      expired.push({ row: waitingRow(), at });
      continue;
    }
    const diff = dayNumber(at) - todayNumber;
    if (diff >= LATER_DAYS) {
      later.push({ row: waitingRow(), at });
      continue;
    }
    const day = dayNumber(at);
    let bucket = dayBuckets.get(day);
    if (!bucket) {
      bucket = { diff, date: formatDate(at), entries: [] };
      dayBuckets.set(day, bucket);
    }
    bucket.entries.push({ row: waitingRow(), at });
  }

  const groups: AgendaGroup[] = [];

  // Running first, then the due queue in its backend order, then the stale
  // waiting rows ascending by time (same rule as the scheduler card)
  const nowRows = [...runningRows, ...pendingRows, ...sortByAt(expired).map((entry) => entry.row)];
  if (nowRows.length > 0) {
    groups.push({ kind: "now", key: "now", date: null, rows: nowRows });
  }

  const buckets = [...dayBuckets.values()].sort((a, b) => a.diff - b.diff);
  for (const bucket of buckets) {
    const kind: AgendaKind = bucket.diff <= 0 ? "today" : bucket.diff === 1 ? "tomorrow" : "date";
    groups.push({
      kind,
      key: kind === "date" ? `date:${bucket.date}` : kind,
      date: bucket.date,
      rows: sortByAt(bucket.entries).map((entry) => entry.row),
    });
  }

  if (later.length > 0) {
    groups.push({ kind: "later", key: "later", date: null, rows: sortByAt(later).map((entry) => entry.row) });
  }

  return groups;
}
