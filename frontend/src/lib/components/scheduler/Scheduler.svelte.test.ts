/**
 * Tests for the scheduler card (Scheduler.svelte)
 *
 * The worker state picks the button row of the card and, for a worker that is
 * stopping or parked for a graceful backend restart, the Restart topic phase
 * picks the variant within that row. The tests drive the phase through the
 * prop the dev page overrides; the prop-less mounts cover the production path
 * (the phase comes from the topic then).
 *
 * The action row is locked for a moment whenever its controls swap or one of
 * them is pressed; the guard tests drive the worker state through a reactive
 * props object, the way the layout's Worker topic does.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WORKER_STATE } from "$lib/components/aside/types";
import { t } from "$lib/i18n";
import { FakeWebSocket } from "$lib/test-utils/fake-websocket";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { websocketClient } from "$lib/ws";
import Scheduler from "./Scheduler.svelte";
import type { RestartPhase, TaskItem } from "./types";

vi.stubGlobal("WebSocket", FakeWebSocket);

// mount() is generic over the component's props/exports, so its return type
// cannot be spelled with ReturnType; the array only holds component handles
// for unmount.
let mounted: any[] = [];

/**
 * Mounts the card; an undefined phase reads the Restart topic like production.
 * The queue lists are the only source of the task rows and of the summary
 * counts, an empty queue renders the no-task placeholder instead.
 */
async function mountScheduler(
  workerState: WORKER_STATE,
  restartPhase?: RestartPhase | null,
  queue?: { pending?: TaskItem[]; waiting?: TaskItem[] },
  taskRunning?: string,
) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const component = mount(Scheduler, {
    target,
    props: {
      config_name: "TestConfig",
      workerState,
      restartPhase,
      taskRunning,
      taskPending: queue?.pending ?? [],
      taskWaiting: queue?.waiting ?? [],
    },
  });
  mounted.push(component);
  await flushEffects();
  return target;
}

/**
 * Mounts the card over a reactive props object, so a test can drive the worker
 * state the way the layout's Worker topic does.
 */
async function mountLiveScheduler(workerState: WORKER_STATE) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const props = $state({
    config_name: "TestConfig",
    workerState: workerState as WORKER_STATE,
    restartPhase: null as RestartPhase | null,
    taskPending: [] as TaskItem[],
    taskWaiting: [] as TaskItem[],
  });
  const component = mount(Scheduler, { target, props });
  mounted.push(component);
  await flushEffects();
  return { target, props };
}

/** `count` due tasks of a queue fixture */
function pendingTasks(count: number): TaskItem[] {
  const base = Math.floor(Date.now() / 1000);
  return Array.from({ length: count }, (_, i) => ({ TaskName: `Pending${i + 1}`, NextRun: base }));
}

/** `count` tasks scheduled later of a queue fixture */
function waitingTasks(count: number): TaskItem[] {
  const base = Math.floor(Date.now() / 1000) + 3600;
  return Array.from({ length: count }, (_, i) => ({ TaskName: `Waiting${i + 1}`, NextRun: base + 3600 * i }));
}

/** Buttons of the card in render order (an icon-only button has no text) */
function buttons(target: HTMLElement) {
  return Array.from(target.querySelectorAll("button"));
}

/** Labels of the buttons, icon-only ones keep an empty label */
function labels(target: HTMLElement) {
  return buttons(target).map((button) => button.textContent?.trim() ?? "");
}

/** True when the button renders the lucide icon of that name */
function hasIcon(button: HTMLElement, name: string) {
  return button.querySelector(`svg.lucide-${name}`) !== null;
}

/**
 * Task rows of the card in render order: the running row first, then the next
 * rows (the no-task placeholder comes through as a row without an icon)
 */
function taskRows(target: HTMLElement) {
  const list = [...target.querySelectorAll("div")].find((el) => el.classList.contains("grid-rows-[repeat(4,1rem)]"));
  if (!list) return [];
  return [...list.children]
    .filter((row) => !row.classList.contains("row-start-4"))
    .map((row) => {
      const svg = row.querySelector("svg");
      const icon = [...(svg?.classList ?? [])].find((name) => name.startsWith("lucide-") && name !== "lucide-icon");
      // a wrapper (ConfigState) may carry the spin class instead of the svg
      const spin =
        (svg?.classList.contains("animate-spin") ?? false) ||
        (svg?.parentElement?.classList.contains("animate-spin") ?? false);
      return { text: row.querySelector("span")?.textContent?.trim() ?? "", icon: icon ?? "", spin };
    });
}

/**
 * Cells of the queue summary row in render order -- pending (left) then waiting
 * (right); an empty array when the card renders no summary row
 */
function summaryCells(target: HTMLElement) {
  const row = [...target.querySelectorAll("div")].find((el) => el.classList.contains("row-start-4"));
  if (!row) return [];
  return [...row.querySelectorAll(":scope > div")].map((cell) => {
    const svg = cell.querySelector("svg");
    // lucide renders "lucide-icon lucide lucide-<name> ...": skip the generic ones
    const icon = [...(svg?.classList ?? [])].find((name) => name.startsWith("lucide-") && name !== "lucide-icon");
    return {
      text: cell.textContent?.trim() ?? "",
      icon: icon ?? "",
      spin: svg?.classList.contains("animate-spin") ?? false,
    };
  });
}

/**
 * True when the button is a bits-ui tooltip trigger (it marks one with a
 * `data-tooltip-trigger` attribute, also while the tooltip is closed)
 */
function hasTooltip(button: HTMLElement) {
  return button.hasAttribute("data-tooltip-trigger");
}

/** Args of the rpcs of `func` the last socket sent, in order */
function rpcCalls(func: string) {
  const ws = FakeWebSocket.last;
  if (!ws) return [];
  return ws.sent
    .map((raw) => JSON.parse(typeof raw === "string" ? raw : new TextDecoder().decode(raw)))
    .filter((message) => message.t === "Worker" && message.o === "rpc" && message.f === func)
    .map((message) => message.v);
}

/** Args of the kill rpcs the last socket sent, in order */
function killCalls() {
  return rpcCalls("kill");
}

beforeEach(() => {
  // The mounted card subscribes the topics: fake timers keep a pending
  // reconnect of the shared websocket client from firing into the next test.
  vi.useFakeTimers();
  FakeWebSocket.reset();
  vi.clearAllMocks();
});

afterEach(() => {
  // Unmount every component the test mounted, even on assertion failure: a
  // leaked component keeps its effects (the topic subscriptions) alive.
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  websocketClient.disconnect();
  vi.useRealTimers();
});

describe("TestSchedulerStopButtons", () => {
  it("renders the graceful actions and the cancel as ring icons", async () => {
    // The round buttons draw their ring with the border of the button itself
    // (border-2 rounded-full) and carry the glyph inside: the play of the
    // resume and lucide's own x for the cancel, never a rotated plus.
    const running = await mountScheduler("running", null);
    expect(hasIcon(buttons(running)[1], "circle-pause")).toBe(true);

    const stopping = await mountScheduler("scheduler-stopping", null);
    expect(hasIcon(buttons(stopping)[1], "play")).toBe(true);

    const parked = await mountScheduler("restarting", "stopping");
    const cancel = buttons(parked)[1];
    const cross = cancel.querySelector("svg.lucide-x");
    expect(cross).not.toBeNull();
    expect(cross!.classList.contains("rotate-45")).toBe(false);
    // the ring is the border of the button, not an svg circle stroke
    expect(cancel.classList.contains("rounded-full")).toBe(true);
    expect(cancel.classList.contains("border-destructive/60")).toBe(true);
  });

  it("keeps the plain scheduler stop without a restart", async () => {
    const target = await mountScheduler("scheduler-stopping", null);
    const [kill, continueRunning] = buttons(target);
    expect(labels(target)).toEqual([t.Scheduler.Kill(), ""]);
    expect(hasIcon(continueRunning, "play")).toBe(true);
    // A row that was rendered that way locks nothing: no control swapped under
    // the pointer, so both buttons answer at once
    expect(kill.disabled).toBe(false);
    expect(continueRunning.disabled).toBe(false);
  });

  it("swaps in the restart variants during a restart", async () => {
    // Both phases of the graceful stop (the workers are still stopping during
    // 'shutting-down') and a leftover stopping worker while the new backend
    // resumes keep the restart variants: a stop now still has a resume intent
    // to keep or to cancel. The row keeps the shape of the other states: one
    // wide button and one round X.
    for (const phase of ["stopping", "shutting-down", "resuming"] as const) {
      const target = await mountScheduler("scheduler-stopping", phase);
      const [keepResume, noResume] = buttons(target);
      expect(labels(target)).toEqual([t.Scheduler.KillKeepResume(), ""]);
      expect(hasIcon(noResume, "x")).toBe(true);
      // a stopping worker is not in the frozen resume list: both are live
      expect(keepResume.disabled).toBe(false);
      expect(noResume.disabled).toBe(false);
    }
  });

  it("stops a stopping worker with or without the resume from the restart row", async () => {
    const target = await mountScheduler("scheduler-stopping", "stopping");
    FakeWebSocket.last!.serverOpen();
    await flushEffects();

    const [keepResume, noResume] = buttons(target);
    // the wide button force-stops and keeps the auto-resume
    keepResume.click();
    await flushEffects();
    // the press locked the row: the other action waits for the guard to pass
    vi.advanceTimersByTime(400);
    await flushEffects();
    // the round X stops without resuming: the default kill cancels it
    noResume.click();
    await flushEffects();

    expect(killCalls()).toEqual([{ config: "TestConfig", restart_resume: true }, { config: "TestConfig" }]);
  });

  it("goes back to the plain stop once the restart is done", async () => {
    // 'done' is transient (pushed right before the topic is cleared) and does
    // not count as a restart in progress
    const target = await mountScheduler("scheduler-stopping", "done");
    expect(labels(target)).toEqual([t.Scheduler.Kill(), ""]);
    expect(hasIcon(buttons(target)[1], "play")).toBe(true);
  });
});

describe("TestSchedulerActionRowGuard", () => {
  // The guard window of the card (ROW_GUARD_MS): the row stays locked this long
  // after its controls swapped or after one of them was pressed
  const GUARD_MS = 400;

  it("locks the row when the stop swaps the controls in", async () => {
    const { target, props } = await mountLiveScheduler("running");
    expect(buttons(target).every((button) => !button.disabled)).toBe(true);

    props.workerState = "scheduler-stopping";
    await flushEffects();
    const [kill, continueRunning] = buttons(target);
    expect(hasIcon(continueRunning, "play")).toBe(true);
    expect(kill.disabled).toBe(true);
    expect(continueRunning.disabled).toBe(true);

    vi.advanceTimersByTime(GUARD_MS);
    await flushEffects();
    expect(buttons(target).every((button) => !button.disabled)).toBe(true);
  });

  it("locks the row when the continue swaps the controls back", async () => {
    // Stopping and continuing are the same hazard seen from the two sides: the
    // pause ring of the running row sits where the continue ring was, so the
    // second click of a double click would stop the worker again
    const { target, props } = await mountLiveScheduler("scheduler-stopping");
    props.workerState = "running";
    await flushEffects();
    const [kill, schedulerStop] = buttons(target);
    expect(hasIcon(schedulerStop, "circle-pause")).toBe(true);
    expect(kill.disabled).toBe(true);
    expect(schedulerStop.disabled).toBe(true);

    vi.advanceTimersByTime(GUARD_MS);
    await flushEffects();
    expect(buttons(target).every((button) => !button.disabled)).toBe(true);
  });

  it("locks the row when the worker settles into a parked entry", async () => {
    const { target, props } = await mountLiveScheduler("scheduler-stopping");
    props.workerState = "restarting";
    await flushEffects();
    // the cancel of the parked row is live, but the swap is guarded like every
    // other one
    expect(buttons(target)[1].disabled).toBe(true);
    vi.advanceTimersByTime(GUARD_MS);
    await flushEffects();
    expect(buttons(target)[1].disabled).toBe(false);
  });

  it("re-arms the guard on a press and swallows the second click", async () => {
    const target = await mountScheduler("scheduler-stopping", null);
    FakeWebSocket.last!.serverOpen();
    await flushEffects();

    buttons(target)[1].click();
    await flushEffects();
    // the command went out at once and the row shut behind it
    expect(rpcCalls("scheduler_continue")).toHaveLength(1);
    expect(buttons(target).every((button) => button.disabled)).toBe(true);

    // the second click of a double click never reaches a control
    buttons(target)[1].click();
    await flushEffects();
    expect(rpcCalls("scheduler_continue")).toHaveLength(1);

    vi.advanceTimersByTime(GUARD_MS);
    await flushEffects();
    expect(buttons(target).every((button) => !button.disabled)).toBe(true);
  });
});

describe("TestSchedulerCancelResume", () => {
  it("cancels the auto-resume of a stopped worker", async () => {
    const target = await mountScheduler("restarting", "stopping");
    const [start, cancel] = buttons(target);
    expect(start.textContent?.trim()).toBe(t.Scheduler.Start());
    expect(start.disabled).toBe(true);
    expect(hasIcon(cancel, "x")).toBe(true);
    expect(cancel.disabled).toBe(false);
  });

  it("refuses the cancel once the resume list is frozen (F4)", async () => {
    // 'shutting-down' is the point of no return: the resume file is written
    // from the frozen list, the backend refuses a cancel from there on
    const target = await mountScheduler("restarting", "shutting-down");
    const [start, cancel] = buttons(target);
    expect(start.disabled).toBe(true);
    expect(hasIcon(cancel, "x")).toBe(true);
    expect(cancel.disabled).toBe(true);
  });

  it("cancels a queued resume of the new backend", async () => {
    // 'resuming' has no process yet, a stop always cancels the queue entry
    // (the frozen list of the previous restart does not apply to it)
    const target = await mountScheduler("resuming", "shutting-down");
    const [start, cancel] = buttons(target);
    expect(start.disabled).toBe(true);
    expect(hasIcon(cancel, "x")).toBe(true);
    expect(cancel.disabled).toBe(false);
  });
});

describe("TestSchedulerTaskSummary", () => {
  it("shows the pending and waiting counts of the queue", async () => {
    const target = await mountScheduler("running", null, { pending: pendingTasks(4), waiting: waitingTasks(3) });
    expect(summaryCells(target)).toEqual([
      { text: t.Scheduler.PendingCount({ count: 4 }), icon: "lucide-circle-dot-dashed", spin: false },
      { text: t.Scheduler.WaitingCount({ count: 3 }), icon: "lucide-hourglass", spin: false },
    ]);
  });

  it("drops a zero side of the summary", async () => {
    const pendingOnly = await mountScheduler("running", null, { pending: pendingTasks(4) });
    expect(summaryCells(pendingOnly)).toEqual([
      { text: t.Scheduler.PendingCount({ count: 4 }), icon: "lucide-circle-dot-dashed", spin: false },
    ]);

    const waitingOnly = await mountScheduler("running", null, { waiting: waitingTasks(3) });
    expect(summaryCells(waitingOnly)).toEqual([
      { text: t.Scheduler.WaitingCount({ count: 3 }), icon: "lucide-hourglass", spin: false },
    ]);
  });

  it("spins the pending icon with the task rows, never the hourglass", async () => {
    const target = await mountScheduler(
      "running",
      null,
      { pending: pendingTasks(4), waiting: waitingTasks(3) },
      "Pending1",
    );
    const [pendingHalf, waitingHalf] = summaryCells(target);
    expect(pendingHalf.spin).toBe(true);
    expect(waitingHalf.spin).toBe(false);
  });

  it("renders no summary for an empty queue", async () => {
    const target = await mountScheduler("running", null, undefined, "Pending1");
    expect(summaryCells(target)).toEqual([]);
  });

  it("reserves the height of 4 rows, the summary in the last one", async () => {
    // The block keeps its 4 row tracks (3 tasks + the summary row) whether the
    // queue is full or short, so the card height never follows the content; the
    // summary is pinned to the last track, so nothing renders below it.
    const target = await mountScheduler("running", null, { pending: pendingTasks(4), waiting: waitingTasks(3) });
    const list = [...target.querySelectorAll("div")].find((el) => el.classList.contains("grid-rows-[repeat(4,1rem)]"));
    expect(list).toBeDefined();
    const summaryRow = [...(list?.children ?? [])].find((el) => el.classList.contains("row-start-4"));
    expect(summaryRow).toBeDefined();
  });
});

describe("TestSchedulerTaskRowIcons", () => {
  it("keeps the circle on due rows and the static hourglass on later rows", async () => {
    // Running: the running row (ConfigState circle) plus at most 2 next rows,
    // so the second due task and the first waiting task are listed
    const target = await mountScheduler(
      "running",
      null,
      { pending: pendingTasks(2), waiting: waitingTasks(2) },
      "Pending1",
    );
    expect(taskRows(target)).toEqual([
      { text: "Pending1", icon: "lucide-circle-play", spin: true },
      { text: "Pending2", icon: "lucide-circle-dot-dashed", spin: true },
      { text: "Waiting1", icon: "lucide-hourglass", spin: false },
    ]);
  });

  it("never spins the later rows without a running task", async () => {
    const target = await mountScheduler("idle", null, { pending: pendingTasks(1), waiting: waitingTasks(2) });
    expect(taskRows(target)).toEqual([
      { text: "Pending1", icon: "lucide-circle-dot-dashed", spin: false },
      { text: "Waiting1", icon: "lucide-hourglass", spin: false },
      { text: "Waiting2", icon: "lucide-hourglass", spin: false },
    ]);
  });
});

describe("TestSchedulerTooltips", () => {
  it("keeps the tooltip on the icon-only buttons only", async () => {
    // A button that shows its own name as its label needs no tooltip repeating
    // it; an icon-only button has no other place for its name, so its tooltip
    // is the name.
    const running = await mountScheduler("running", null);
    const [kill, schedulerStop] = buttons(running);
    expect(hasTooltip(kill)).toBe(false);
    expect(hasTooltip(schedulerStop)).toBe(true);

    const idle = await mountScheduler("idle", null);
    expect(hasTooltip(buttons(idle)[0])).toBe(false);

    const stopping = await mountScheduler("scheduler-stopping", null);
    const [killStopping, continueRunning] = buttons(stopping);
    expect(hasTooltip(killStopping)).toBe(false);
    expect(hasTooltip(continueRunning)).toBe(true);
  });
});

describe("TestSchedulerRestartTopic", () => {
  it("reads the phase from the Restart topic without a phase prop", async () => {
    const target = await mountScheduler("scheduler-stopping");
    const ws = FakeWebSocket.last!;
    ws.serverOpen();

    // no restart in progress: the plain stop
    expect(labels(target)).toEqual([t.Scheduler.Kill(), ""]);

    ws.serverMessage(JSON.stringify({ t: "Restart", o: "full", v: { phase: "stopping" } }));
    await flushEffects();
    expect(labels(target)).toEqual([t.Scheduler.KillKeepResume(), ""]);
    expect(hasIcon(buttons(target)[1], "x")).toBe(true);

    // the queue was processed: the topic holds 'done' until it is cleared
    ws.serverMessage(JSON.stringify({ t: "Restart", o: "full", v: { phase: "done" } }));
    await flushEffects();
    expect(labels(target)).toEqual([t.Scheduler.Kill(), ""]);
  });

  it("freezes the cancel of a parked worker on the shutting-down phase", async () => {
    const target = await mountScheduler("restarting");
    const ws = FakeWebSocket.last!;
    ws.serverOpen();

    expect(buttons(target)[1].disabled).toBe(false);

    ws.serverMessage(JSON.stringify({ t: "Restart", o: "full", v: { phase: "shutting-down" } }));
    await flushEffects();
    expect(buttons(target)[1].disabled).toBe(true);
  });
});
