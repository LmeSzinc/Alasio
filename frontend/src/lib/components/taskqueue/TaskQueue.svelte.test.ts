/**
 * Tests for the task queue component (TaskQueue.svelte)
 *
 * The queue is driven by the same props the Scheduler card receives: the
 * worker state, the running task name and the two translated queue lists.
 * It renders one card per time group (running, today, tomorrow, dates, later);
 * the running card is always present, holds the worker state and the total of
 * the page, and shows the no-task hint while it has no rows. Each row has four
 * columns: icon, short time (running / pending labels, clock for waiting),
 * name and the full right-aligned date-time. The cards follow a one second
 * clock, so the clock tests run under fake timers and move the system time.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WORKER_STATE } from "$lib/components/aside/types";
import { t } from "$lib/i18n";
import { flushEffects } from "$lib/test-utils/flush-effects";
import type { TaskItem } from "../scheduler/types";
import { formatFullTime } from "./agenda";
import TaskQueue from "./TaskQueue.svelte";

// jsdom has no ResizeObserver, which the component measures its width with
vi.stubGlobal(
  "ResizeObserver",
  class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

/** Local timestamp of a date-time */
function local(year: number, month: number, day: number, hour = 0, minute = 0, second = 0): number {
  return new Date(year, month - 1, day, hour, minute, second).getTime();
}

/** A queue item whose NextRun is an epoch second */
function task(name: string, ms: number): TaskItem {
  return { TaskName: name, NextRun: ms / 1000 };
}

/** 2026-12-30 12:00:00 local */
const NOW = local(2026, 12, 30, 12, 0, 0);

// mount() is generic over the component's props/exports, so its return type
// cannot be spelled with ReturnType; the array only holds component handles
// for unmount.
let mounted: any[] = [];

type QueueProps = {
  workerState?: WORKER_STATE;
  taskRunning?: string;
  taskPending?: TaskItem[];
  taskWaiting?: TaskItem[];
};

/** Mounts the queue at the frozen clock and returns its target */
async function mountQueue(props: QueueProps = {}): Promise<HTMLElement> {
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(TaskQueue, { target, props: { workerState: "idle", ...props } }));
  await flushEffects();
  return target;
}

/** The cards of the queue, in render order */
function cardsOf(target: HTMLElement) {
  return [...target.querySelectorAll<HTMLElement>("[data-taskqueue-card]")].map((card) => {
    const name = (row: HTMLElement) => row.querySelector<HTMLElement>('[data-slot="agenda-name"]');
    return {
      kind: card.dataset.taskqueueCard ?? "",
      title: card.querySelector<HTMLElement>('[data-slot="card-title"]')?.textContent?.trim() ?? "",
      total: card.querySelector<HTMLElement>('[data-slot="taskqueue-total"]')?.textContent?.trim() ?? "",
      worker: card.querySelector<HTMLElement>('[data-slot="taskqueue-worker"]'),
      rows: [...card.querySelectorAll<HTMLElement>('[data-slot="agenda-row"]')].map((row) => {
        const svg = row.querySelector("svg");
        const icon =
          [...(svg?.classList ?? [])].find((name) => name.startsWith("lucide-") && name !== "lucide-icon") ?? "";
        const spin =
          (svg?.classList.contains("animate-spin") ?? false) ||
          (svg?.parentElement?.classList.contains("animate-spin") ?? false);
        return {
          short: row.querySelector<HTMLElement>('[data-slot="agenda-short"]')?.textContent?.trim() ?? "",
          name: name(row)?.textContent?.trim() ?? "",
          full: row.querySelector<HTMLElement>('[data-slot="agenda-full"]')?.textContent?.trim() ?? "",
          title: name(row)?.getAttribute("title"),
          icon,
          spin,
        };
      }),
      empty: card.querySelector<HTMLElement>('[data-slot="taskqueue-empty"]')?.textContent?.trim() ?? null,
    };
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.useRealTimers();
});

describe("TestTaskQueueRunningCard", () => {
  it("always renders the running card with the total and the worker state", async () => {
    const target = await mountQueue();
    const cards = cardsOf(target);

    expect(cards.map((card) => card.kind)).toEqual(["now"]);
    expect(cards[0].title).toBe(t.Scheduler.Running());
    expect(cards[0].rows).toEqual([]);
    expect(cards[0].total).toBe(t.TaskQueue.Total({ count: 0 }));
    const total = target.querySelector<HTMLElement>('[data-slot="taskqueue-total"]')!;
    expect(total.className).toContain("text-xs");
    // The total sits on the bottom edge of the title, in the same items-end row
    expect(total.parentElement?.className).toContain("items-end");
    const worker = cards[0].worker!;
    expect(worker.textContent?.trim()).toBe(t.Scheduler.Idle());
    expect(worker.className).toContain("text-primary");
  });

  it("shows the no-task hint only after half a second while the running card has no rows", async () => {
    const target = await mountQueue();
    expect(cardsOf(target)[0].empty).toBeNull();

    vi.advanceTimersByTime(499);
    await flushEffects();
    expect(cardsOf(target)[0].empty).toBeNull();

    vi.advanceTimersByTime(1);
    await flushEffects();
    expect(cardsOf(target)[0].empty).toBe(t.Scheduler.NoTask());
  });

  it("keeps the running card when only later rows exist", async () => {
    const target = await mountQueue({ taskWaiting: [task("Later", local(2027, 1, 15, 8, 0))] });
    vi.advanceTimersByTime(500);
    await flushEffects();

    const cards = cardsOf(target);
    expect(cards.map((card) => card.kind)).toEqual(["now", "later"]);
    expect(cards.map((card) => card.total)).toEqual([t.TaskQueue.Total({ count: 0 }), t.TaskQueue.Total({ count: 1 })]);
    expect(cards[0].rows).toEqual([]);
    expect(cards[0].empty).toBe(t.Scheduler.NoTask());
    expect(cards[1].rows[0]).toMatchObject({
      name: "Later",
      short: "08:00:00",
      full: "2027/1/15 08:00:00",
    });
  });

  it("shows running then pending in backend order, and drops a stale running name while the worker is idle", async () => {
    const running = await mountQueue({
      workerState: "running",
      taskRunning: "Run",
      taskPending: [task("PendingB", NOW - 1000), task("PendingA", NOW - 2000)],
    });
    const rows = cardsOf(running)[0].rows;
    expect(rows.map((row) => row.name)).toEqual(["Run", "PendingB", "PendingA"]);
    // The short column carries the state for running / pending rows; the full
    // column carries their NextRun (empty for the running task)
    expect(rows.map((row) => row.short)).toEqual([t.Scheduler.Running(), t.TaskQueue.Pending(), t.TaskQueue.Pending()]);
    expect(rows.map((row) => row.full)).toEqual(["", formatFullTime(NOW - 1000), formatFullTime(NOW - 2000)]);

    unmount(mounted.pop());
    document.body.innerHTML = "";

    const idle = await mountQueue({
      workerState: "idle",
      taskRunning: "Ghost",
      taskPending: [task("PendingA", NOW - 2000)],
    });
    const idleRows = cardsOf(idle)[0].rows;
    expect(idleRows.map((row) => row.name)).toEqual(["PendingA"]);
    expect(idleRows[0].short).toBe(t.TaskQueue.Pending());
    expect(idleRows[0].full).toBe(formatFullTime(NOW - 2000));
  });

  it("puts the worker state pill at the top of the running card only and paints errors destructive", async () => {
    const target = await mountQueue({
      workerState: "error",
      taskWaiting: [task("Tomorrow", local(2026, 12, 31, 8, 0))],
    });
    const cards = cardsOf(target);
    expect(cards[0].worker?.textContent?.trim()).toBe(t.Scheduler.Error());
    expect(cards[0].worker?.className).toContain("text-destructive");
    expect(cards[1].worker).toBeNull();
  });
});

describe("TestTaskQueueCards", () => {
  it("renders one card per non-empty time group, in order, with the total of every row", async () => {
    const target = await mountQueue({
      workerState: "running",
      taskRunning: "Run",
      taskPending: [task("P1", NOW - 1000), task("P2", NOW - 2000)],
      taskWaiting: [
        task("Later15", local(2027, 1, 15, 8, 0)),
        task("TwoDays", local(2027, 1, 1, 0, 0)),
        task("TodayLater", local(2026, 12, 30, 13, 0)),
        task("SevenDays", local(2027, 1, 6, 8, 30)),
        task("Tomorrow", local(2026, 12, 31, 8, 0)),
        task("SixDays", local(2027, 1, 5, 8, 30)),
      ],
    });

    const cards = cardsOf(target);
    expect(cards.map((card) => card.kind)).toEqual(["now", "today", "tomorrow", "date", "date", "later"]);
    expect(cards.map((card) => card.title)).toEqual([
      t.Scheduler.Running(),
      `${t.TaskQueue.Today()} 2026/12/30`,
      `${t.TaskQueue.Tomorrow()} 2026/12/31`,
      "2027/1/1",
      "2027/1/5",
      t.TaskQueue.Later(),
    ]);
    // Every card counts its own rows
    expect(cards.map((card) => card.total)).toEqual([
      t.TaskQueue.Total({ count: 3 }),
      t.TaskQueue.Total({ count: 1 }),
      t.TaskQueue.Total({ count: 1 }),
      t.TaskQueue.Total({ count: 1 }),
      t.TaskQueue.Total({ count: 1 }),
      t.TaskQueue.Total({ count: 2 }),
    ]);

    expect(cards[0].rows.map((row) => row.name)).toEqual(["Run", "P1", "P2"]);
    expect(cards[1].rows[0]).toMatchObject({
      name: "TodayLater",
      short: "13:00:00",
      full: "2026/12/30 13:00:00",
      title: "2026/12/30 13:00:00",
    });
    expect(cards[2].rows[0]).toMatchObject({ name: "Tomorrow", short: "08:00:00", full: "2026/12/31 08:00:00" });
    expect(cards[3].rows[0].name).toBe("TwoDays");
    expect(cards[4].rows[0]).toMatchObject({ name: "SixDays", short: "08:30:00", full: "2027/1/5 08:30:00" });
    // The later card keeps the clock in the short column and the full date on the right
    expect(cards[5].rows.map((row) => row.name)).toEqual(["SevenDays", "Later15"]);
    expect(cards[5].rows[0]).toMatchObject({
      short: "08:30:00",
      full: "2027/1/6 08:30:00",
      title: "2027/1/6 08:30:00",
    });
    expect(cards[5].rows[1]).toMatchObject({ short: "08:00:00", full: "2027/1/15 08:00:00" });
  });

  it("spins the due icon only while a task runs, never the hourglass", async () => {
    const withRun = await mountQueue({
      workerState: "running",
      taskRunning: "Run",
      taskPending: [task("P1", NOW - 1000)],
      taskWaiting: [task("Today", local(2026, 12, 30, 18, 0))],
    });
    const cards = cardsOf(withRun);
    expect(cards[0].rows[0]).toMatchObject({ name: "Run", icon: "lucide-circle-play", spin: true });
    expect(cards[0].rows[1]).toMatchObject({ name: "P1", icon: "lucide-circle-dot-dashed", spin: true });
    expect(cards[1].rows[0]).toMatchObject({ name: "Today", icon: "lucide-hourglass", spin: false });

    unmount(mounted.pop());
    document.body.innerHTML = "";

    const withoutRun = await mountQueue({ workerState: "idle", taskPending: [task("P1", NOW - 1000)] });
    expect(cardsOf(withoutRun)[0].rows[0]).toMatchObject({
      name: "P1",
      icon: "lucide-circle-dot-dashed",
      spin: false,
    });
  });
});

describe("TestTaskQueueClock", () => {
  it("ticks every second and moves a row into the running card when its NextRun passes", async () => {
    const target = await mountQueue({
      taskWaiting: [task("Soon", local(2026, 12, 30, 12, 0, 30)), task("Midnight", local(2026, 12, 31, 0, 0, 5))],
    });
    expect(cardsOf(target).map((card) => card.kind)).toEqual(["now", "today", "tomorrow"]);
    expect(cardsOf(target)[1].rows[0]).toMatchObject({
      name: "Soon",
      short: "12:00:30",
      full: "2026/12/30 12:00:30",
    });

    // The clock passes the NextRun of the first row: it moves to the running card
    vi.setSystemTime(local(2026, 12, 30, 12, 0, 31));
    vi.advanceTimersByTime(1000);
    await flushEffects();
    let cards = cardsOf(target);
    expect(cards.map((card) => card.kind)).toEqual(["now", "tomorrow"]);
    expect(cards[0].rows.map((row) => row.name)).toEqual(["Soon"]);
    // A stale waiting row keeps its clock in the short column
    expect(cards[0].rows[0]).toMatchObject({ short: "12:00:30", full: "2026/12/30 12:00:30" });

    // Midnight passes: the tomorrow card becomes a today card
    vi.setSystemTime(local(2026, 12, 31, 0, 0, 0));
    vi.advanceTimersByTime(1000);
    await flushEffects();
    cards = cardsOf(target);
    expect(cards.map((card) => card.kind)).toEqual(["now", "today"]);
    expect(cards[1].rows[0]).toMatchObject({
      name: "Midnight",
      short: "00:00:05",
      full: "2026/12/31 00:00:05",
    });
  });
});
