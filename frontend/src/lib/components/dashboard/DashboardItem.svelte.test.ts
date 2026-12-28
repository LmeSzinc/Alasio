/**
 * Tests for the flash of DashboardItem.svelte
 *
 * The item highlights for one second when one of the values it displays
 * changes; an update that lands during that window restarts it, so the
 * highlight always ends one second after the last update. Only an update of
 * the record the item already shows does that: a record that is replaced by
 * another one (a view delivered anew, e.g. switching config) is a starting
 * point. That case needs the item re-rendered with the new record, so it is
 * covered by the overview's Dashboard.svelte.test.ts, which drives the whole
 * pipeline from the websocket message to the item. `overrideFlash` pins the
 * state for a caller that wants it fixed (the debug page uses it to show the
 * highlight).
 *
 * The dot of a flashing item hands its place over to an arrow of the direction
 * the value moved: up from the bottom edge of the row for a value that grew,
 * down from the top edge for one that shrank. An update that lands while the
 * arrow still travels replays the motion from the edge.
 *
 * The colors transition into the highlight and are replaced at once when it
 * ends: the row, its text, the dot and the arrow all return in the same frame,
 * so the row is never left half lit next to an already restored dot.
 *
 * Props of a mounted component cannot be reassigned from the outside, so
 * the tests mount the item over a `$state` object and mutate that object:
 * svelte's deep proxy makes the mutation visible to the derived value and
 * the effect that drive the flash, exactly like the websocket client
 * feeding the dashboard topic at runtime. The runes are compiled by the
 * svelte plugin, hence the `.svelte.test.ts` file name, which vitest still
 * picks up as `*.test.ts` (and the i18n scan still ignores as a test).
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushEffects } from "$lib/test-utils/flush-effects";
import type { ArgData } from "../arg/utils.svelte";
import DashboardItem from "./DashboardItem.svelte";

// One dashboard group, of the `Total` type: the value line shows a value over
// its limit, which gives the item both a primary and a muted text.
function makeItem(value: unknown): Record<string, ArgData> {
  return {
    _info: {
      group: "Oil",
      arg: "_info",
      task: "Dashboard",
      dt: "dashboard-total",
      dashboard: "Total",
      dashboard_color: "#7f7f7f",
      name: "Oil",
      value: "",
    },
    Value: { task: "Dashboard", group: "Oil", arg: "Value", dt: "input-int", value, ge: 0, le: 25000 },
    Time: { task: "Dashboard", group: "Oil", arg: "Time", dt: "datetime", value: "2020-01-01T00:00:00" },
  };
}

// One dashboard group of the `Planner` type: the value line reads `Progress`
// and `Eta` instead of `Value`.
function makePlannerItem(progress: number, eta: string): Record<string, ArgData> {
  return {
    _info: {
      group: "Research",
      arg: "_info",
      task: "Dashboard",
      dt: "dashboard-planner",
      dashboard: "Planner",
      dashboard_color: "#7f7f7f",
      name: "Research",
      value: "",
    },
    Progress: { task: "Dashboard", group: "Research", arg: "Progress", dt: "input-int", value: progress },
    Eta: { task: "Dashboard", group: "Research", arg: "Eta", dt: "input", value: eta },
    Time: { task: "Dashboard", group: "Research", arg: "Time", dt: "datetime", value: "2020-01-01T00:00:00" },
  };
}

// mount() is generic over the component's props/exports, so its return type
// cannot be spelled with ReturnType; the array only holds component handles
// for unmount.
let mounted: any[] = [];

/** Mounts an item over the given data and returns its root element. */
async function mountItem(data: Record<string, ArgData>, overrideFlash?: boolean) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(DashboardItem, { target, props: { data, overrideFlash } }));
  await flushEffects();
  return { root: target.firstElementChild as HTMLElement };
}

/**
 * True when the item is highlighted. The markup marks the flash with a data
 * attribute so the tests follow the state, not the colors it happens to use.
 */
function isFlashing(root: HTMLElement): boolean {
  return root.dataset.flashing === "true";
}

/** The muted half of the value line (`/ 25000`), which flashes with the text. */
function tail(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('[class*="text-[0.8em]"]');
}

/** The color dot of the item. */
function dot(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>("div[style]");
}

/** The arrow of the flash, which takes the place of the dot (see FlashArrow). */
function arrow(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>(".flash-arrow");
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  // Unmount every component the test mounted, even on assertion failure: a
  // leaked component keeps its effects (and its flash timer) alive.
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.useRealTimers();
});

describe("TestDashboardItemFlash", () => {
  it("does not flash for the value it is mounted with", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    // The first value of an item is its starting point, not a change
    expect(root.textContent).toContain("1234");
    expect(isFlashing(root)).toBe(false);
    expect(root.classList.contains("text-primary-foreground")).toBe(false);
    expect(tail(root)?.classList.contains("text-muted-foreground")).toBe(true);
    // The color transition belongs to the highlight only: a steady item
    // carries none, so the end of a flash replaces its colors at once
    expect(root.classList.contains("transition-colors")).toBe(false);
    expect(tail(root)?.classList.contains("transition-colors")).toBe(false);
  });

  it("flashes for one second when a value changes", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1235;
    await flushEffects();
    expect(isFlashing(root)).toBe(true);
    expect(root.classList.contains("text-primary-foreground")).toBe(true);
    expect(tail(root)?.classList.contains("text-primary-foreground")).toBe(true);
    // The colors transition into the highlight ...
    expect(root.classList.contains("transition-colors")).toBe(true);
    expect(tail(root)?.classList.contains("transition-colors")).toBe(true);

    // ... and are back to plain one second later, not before, at once: the
    // end of the flash replaces them in the same frame
    vi.advanceTimersByTime(999);
    await flushEffects();
    expect(isFlashing(root)).toBe(true);

    vi.advanceTimersByTime(1);
    await flushEffects();
    expect(isFlashing(root)).toBe(false);
    expect(root.classList.contains("text-primary-foreground")).toBe(false);
    expect(tail(root)?.classList.contains("text-muted-foreground")).toBe(true);
    expect(root.classList.contains("transition-colors")).toBe(false);
    expect(tail(root)?.classList.contains("transition-colors")).toBe(false);
  });

  it("keeps the value the item shows as the only trigger", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    // A dashboard update moves the value and the timestamp together; the
    // timestamp alone must never flash, and neither may the static metadata
    data.Time.value = "2020-01-01T00:00:01";
    await flushEffects();
    expect(isFlashing(root)).toBe(false);

    data._info.value = "changed";
    await flushEffects();
    expect(isFlashing(root)).toBe(false);
  });

  it("does not flash when an update carries the same value", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1234;
    await flushEffects();
    expect(isFlashing(root)).toBe(false);
    expect(arrow(root)).toBeNull();
  });

  it("flashes the dot alone when another value changes and the leading value stays", async () => {
    const data = $state({
      ...makeItem(1234),
      Total: { task: "Dashboard", group: "Oil", arg: "Total", dt: "input-int", value: 25000, ge: 0, le: 25000 },
    });
    const { root } = await mountItem(data);

    data.Total.value = 24000;
    await flushEffects();
    expect(isFlashing(root)).toBe(true);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);
    expect(dot(root)?.classList.contains("invisible")).toBe(false);
  });

  it("flashes the dot alone for non-number values", async () => {
    const cases: [unknown, unknown][] = [
      ["abc", "def"],
      ["12abc", "13def"],
      [Number.NaN, 42],
      [Infinity, 1],
      [null, "1"],
      [undefined, 1],
    ];
    for (const [before, after] of cases) {
      const data = $state(makeItem(before));
      const { root } = await mountItem(data);

      data.Value.value = after;
      await flushEffects();
      expect(isFlashing(root)).toBe(true);
      expect(arrow(root)).toBeNull();
      expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);
      expect(dot(root)?.classList.contains("invisible")).toBe(false);
    }
  });

  it("flashes the dot alone when a number turns into a non-number", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = "abc";
    await flushEffects();
    expect(isFlashing(root)).toBe(true);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);
  });

  it("restarts the second when another update lands during the flash", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1235;
    await flushEffects();
    vi.advanceTimersByTime(600);

    // The second update lands while the item still flashes: the first
    // deadline (1000ms after the first change) must not end the flash
    data.Value.value = 1236;
    await flushEffects();
    vi.advanceTimersByTime(600);
    await flushEffects();
    expect(isFlashing(root)).toBe(true);

    // The flash ends one second after the last update
    vi.advanceTimersByTime(400);
    await flushEffects();
    expect(isFlashing(root)).toBe(false);
  });

  it("stays lit while the values keep changing", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    // Updates every 400ms, i.e. always within the flash of the previous one
    for (let i = 0; i < 10; i++) {
      data.Value.value = 1235 + i;
      await flushEffects();
      vi.advanceTimersByTime(400);
      await flushEffects();
      expect(isFlashing(root)).toBe(true);
    }
  });

  it("pins the flash state of the item with overrideFlash", async () => {
    const data = $state(makeItem(1234));
    const lit = await mountItem(data, true);
    expect(isFlashing(lit.root)).toBe(true);
    expect(tail(lit.root)?.classList.contains("text-primary-foreground")).toBe(true);

    // A pinned plain item stays plain, its values do not flash it
    const plain = $state(makeItem(1234));
    const plainRoot = (await mountItem(plain, false)).root;
    plain.Value.value = 1235;
    await flushEffects();
    expect(isFlashing(plainRoot)).toBe(false);
  });

  it("gives the dot the color of the config, and the flash foreground while it flashes", async () => {
    const data = $state(makePlannerItem(80, "01:23:45"));
    const { root } = await mountItem(data);
    // The config color travels in a custom property the dot paints with, so a
    // color class can take over from it
    expect(dot(root)?.getAttribute("style")).toBe("--dot-color: #7f7f7f;");
    expect(dot(root)?.classList.contains("bg-(--dot-color)")).toBe(true);
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(false);

    // A change without a direction (the Eta moves, the progress stays) keeps
    // the dot in its place: it joins the flash color on its own
    data.Eta.value = "01:23:46";
    await flushEffects();
    expect(arrow(root)).toBeNull();
    // The flash class replaces the config color (tailwind-merge)
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);
    expect(dot(root)?.classList.contains("bg-(--dot-color)")).toBe(false);
  });
});

describe("TestDashboardItemFlashArrow", () => {
  it("raises an up arrow from the bottom for a value that grew", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);
    expect(arrow(root)).toBeNull();

    data.Value.value = 1235;
    await flushEffects();
    const up = arrow(root);
    expect(up).not.toBeNull();
    expect(up?.classList.contains("flash-arrow-up")).toBe(true);
    expect(up?.classList.contains("flash-arrow-down")).toBe(false);
    // Decorative: the value line already carries the new number
    expect(up?.getAttribute("aria-hidden")).toBe("true");
    // The dot steps aside for the arrow without fading or recoloring: it is
    // back in the color of the config the moment the arrow leaves
    expect(dot(root)?.classList.contains("invisible")).toBe(true);
    expect(dot(root)?.classList.contains("bg-(--dot-color)")).toBe(true);
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(false);
    expect(dot(root)?.classList.contains("opacity-0")).toBe(false);

    // The arrow stays on the dot for the whole flash, not only while it travels
    vi.advanceTimersByTime(999);
    await flushEffects();
    expect(arrow(root)).toBe(up);

    // The flash ends in the same frame for everything it shows: the arrow
    // leaves and the dot returns, in the color of the config and without any
    // fade of its own
    vi.advanceTimersByTime(1);
    await flushEffects();
    expect(isFlashing(root)).toBe(false);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("invisible")).toBe(false);
    expect(dot(root)?.classList.contains("bg-(--dot-color)")).toBe(true);
    expect(dot(root)?.classList.contains("opacity-0")).toBe(false);
  });

  it("drops a down arrow from the top for a value that shrank", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1200;
    await flushEffects();
    expect(arrow(root)?.classList.contains("flash-arrow-down")).toBe(true);
    expect(arrow(root)?.classList.contains("flash-arrow-up")).toBe(false);
  });

  it("replays the arrow when an update lands while it still travels", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1235;
    await flushEffects();
    const first = arrow(root);
    expect(first).not.toBeNull();
    vi.advanceTimersByTime(200);

    // The second update remounts the arrow, which is what restarts its CSS
    // animation from the edge of the row
    data.Value.value = 1236;
    await flushEffects();
    const second = arrow(root);
    expect(second).not.toBeNull();
    expect(second).not.toBe(first);

    // The flash still ends one second after the last update, together with
    // the arrow
    vi.advanceTimersByTime(999);
    await flushEffects();
    expect(arrow(root)).toBe(second);
    vi.advanceTimersByTime(1);
    await flushEffects();
    expect(arrow(root)).toBeNull();
  });

  it("turns the arrow around when the next update goes the other way", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data);

    data.Value.value = 1235;
    await flushEffects();
    expect(arrow(root)?.classList.contains("flash-arrow-up")).toBe(true);

    data.Value.value = 1200;
    await flushEffects();
    expect(arrow(root)?.classList.contains("flash-arrow-down")).toBe(true);
    expect(arrow(root)?.classList.contains("flash-arrow-up")).toBe(false);
  });

  it("keeps the dot alone for a change without a number to follow", async () => {
    const data = $state(makePlannerItem(80, "01:23:45"));
    const { root } = await mountItem(data);

    // The Eta moves while the progress stays: the item flashes, but there is
    // no direction the arrow could show
    data.Eta.value = "01:23:46";
    await flushEffects();
    expect(isFlashing(root)).toBe(true);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);
    expect(dot(root)?.classList.contains("invisible")).toBe(false);

    // The progress of the planner is the number it leads with, so a change of
    // it does carry a direction
    data.Progress.value = 85;
    await flushEffects();
    expect(arrow(root)?.classList.contains("flash-arrow-up")).toBe(true);
  });

  it("shows no arrow on a pinned flash", async () => {
    const data = $state(makeItem(1234));
    const { root } = await mountItem(data, true);
    expect(isFlashing(root)).toBe(true);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("invisible")).toBe(false);
  });

  it("follows Progress for a Planner, not a Value/Total pair it also carries", async () => {
    const data = $state<Record<string, ArgData>>({
      ...makePlannerItem(80, "01:23:45"),
      Value: { task: "Dashboard", group: "Research", arg: "Value", dt: "input-int", value: 10, ge: 0 },
      Total: { task: "Dashboard", group: "Research", arg: "Total", dt: "input-int", value: 100, ge: 0 },
    });
    const { root } = await mountItem(data);

    // The pair is not the number the value line leads with: changing it
    // flashes the dot alone
    data.Value.value = 20;
    await flushEffects();
    expect(isFlashing(root)).toBe(true);
    expect(arrow(root)).toBeNull();
    expect(dot(root)?.classList.contains("bg-primary-foreground")).toBe(true);

    vi.advanceTimersByTime(1000);
    await flushEffects();

    // Progress decides the direction, even when the pair moves the other way
    data.Progress.value = 75;
    data.Value.value = 30;
    await flushEffects();
    expect(arrow(root)?.classList.contains("flash-arrow-down")).toBe(true);
    expect(arrow(root)?.classList.contains("flash-arrow-up")).toBe(false);
  });
});
