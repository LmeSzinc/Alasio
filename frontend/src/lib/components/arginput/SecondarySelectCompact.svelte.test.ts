/**
 * Tests for the dt=secondary-select-compact input (SecondarySelectCompact.svelte)
 *
 * Compact only picks the input component:
 * - one option in total renders as static;
 * - one group with several options renders a plain select, showing the group
 *   name as its heading;
 * - several groups keep the two column secondary select.
 *
 * The option_dict rules, the empty groups and the data structure are the same
 * as dt=secondary-select: an empty group is kept and counts as a group.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import SecondarySelectCompact from "./SecondarySelectCompact.svelte";

/** jsdom has no ResizeObserver, which the floating layers of bits-ui need */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function makeArg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "Campaign",
    arg: "Name",
    dt: "secondary-select-compact",
    value: "20261221_d2",
    option_dict: {
      "20261221": ["20261221_d1", "20261221_d2"],
      "20250520": ["20250520_d1", "20250520_d2"],
    },
    option_i18n: {
      "20261221": "2026-12-21 活动",
      "20250520": "2025-05-20 活动",
      "20261221_d1": "D1",
      "20261221_d2": "D2",
      "20250520_d1": "D1",
      "20250520_d2": "D2",
    },
    ...overrides,
  };
}

let mounted: any[] = [];

async function settle() {
  await flushEffects();
  await flushEffects();
  await vi.advanceTimersByTimeAsync(20);
  await flushEffects();
}

async function mountInput(arg: ArgData = makeArg()) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const handleEdit = vi.fn();
  mounted.push(mount(SecondarySelectCompact, { target, props: { data: arg, handleEdit } }));
  await settle();
  return { arg, target, handleEdit };
}

function selectTrigger(target: HTMLElement): HTMLButtonElement | null {
  return target.querySelector<HTMLButtonElement>("[data-slot='select-trigger']");
}

function popoverTrigger(target: HTMLElement): HTMLButtonElement | null {
  return target.querySelector<HTMLButtonElement>("[data-slot='popover-trigger']");
}

function popoverContent(): HTMLElement | null {
  return document.querySelector<HTMLElement>("[data-slot='popover-content']");
}

function selectItems(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>("[data-slot='select-item']")];
}

async function pickSelect(label: string) {
  const item = selectItems().find((el) => el.textContent?.trim() === label);
  expect(item, `no select option "${label}" in the popup`).toBeDefined();
  // bits-ui commits an item on pointerup, a click alone does not select it
  item!.dispatchEvent(new Event("pointerdown", { bubbles: true, cancelable: true }));
  item!.dispatchEvent(new Event("pointerup", { bubbles: true }));
  await settle();
}

async function openSecondary(target: HTMLElement) {
  popoverTrigger(target)!.click();
  await settle();
}

function labels(selector: string): string[] {
  return [...document.querySelectorAll(selector)].map((el) => el.textContent?.trim() ?? "");
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  vi.stubGlobal("ResizeObserver", ResizeObserverStub);
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("TestSecondarySelectCompactStatic", () => {
  it("renders a single option as static", async () => {
    const { target } = await mountInput(
      makeArg({ value: "20261221_d2", option_dict: { "20261221": ["20261221_d2"] } }),
    );

    expect(selectTrigger(target)).toBeNull();
    expect(popoverTrigger(target)).toBeNull();
    expect(target.querySelector(".font-semibold")?.textContent?.trim()).toBe("D2");
  });

  it("shows the translated label of the only option", async () => {
    const { target } = await mountInput(
      makeArg({
        value: "20261221_sp",
        option_dict: { "20261221": ["20261221_sp"] },
        option_i18n: { "20261221_sp": "SP stage" },
      }),
    );

    expect(target.textContent).toContain("SP stage");
  });

  it("is static even when other groups are empty", async () => {
    const { target } = await mountInput(
      makeArg({ value: "20261221_d2", option_dict: { "20261221": ["20261221_d2"], "20250520": [] } }),
    );

    expect(selectTrigger(target)).toBeNull();
    expect(popoverTrigger(target)).toBeNull();
  });
});

describe("TestSecondarySelectCompactOneGroup", () => {
  const oneGroup = () =>
    makeArg({
      value: "20261221_d2",
      option_dict: { "20261221": ["20261221_d1", "20261221_d2", "20261221_d3"] },
      option_i18n: {
        "20261221": "2026-12-21 活动",
        "20261221_d1": "D1",
        "20261221_d2": "D2",
        "20261221_d3": "D3",
      },
    });

  it("renders a plain select without the secondary columns", async () => {
    const { target } = await mountInput(oneGroup());

    expect(selectTrigger(target)).not.toBeNull();
    expect(popoverTrigger(target)).toBeNull();
    expect(selectTrigger(target)?.textContent?.trim()).toBe("D2");
  });

  it("shows the translated group name as the heading of the popup", async () => {
    const { target } = await mountInput(oneGroup());

    selectTrigger(target)!.click();
    await settle();

    expect(document.querySelector("[data-slot='select-group-heading']")?.textContent?.trim()).toBe("2026-12-21 活动");
    expect(selectItems().map((el) => el.textContent?.trim())).toEqual(["D1", "D2", "D3"]);
  });

  it("commits the picked option of the group", async () => {
    const { arg, target, handleEdit } = await mountInput(oneGroup());

    selectTrigger(target)!.click();
    await settle();
    await pickSelect("D3");

    expect(handleEdit).toHaveBeenCalledTimes(1);
    expect(handleEdit.mock.calls[0][0].value).toBe("20261221_d3");
    expect(arg.value).toBe("20261221_d3");
    expect(selectTrigger(target)?.textContent?.trim()).toBe("D3");
  });

  it("writes an int option back as a number", async () => {
    const { arg, target, handleEdit } = await mountInput(
      makeArg({
        value: 1,
        option_dict: { only: [1, 2, 3] },
        option_i18n: {},
      }),
    );

    selectTrigger(target)!.click();
    await settle();
    await pickSelect("2");

    expect(handleEdit.mock.calls[0][0].value).toBe(2);
    expect(arg.value).toBe(2);
  });
});

describe("TestSecondarySelectCompactMultiGroup", () => {
  it("keeps the two column secondary select", async () => {
    const { target } = await mountInput();

    expect(selectTrigger(target)).toBeNull();
    expect(popoverTrigger(target)).not.toBeNull();

    await openSecondary(target);
    // Date-like group names are integer keys in a JS object: Object.keys orders
    // them by numeric value (ascending date), not by the declared order
    expect(labels('[role="tab"]')).toEqual(["2025-05-20 活动", "2026-12-21 活动"]);
    expect(labels('[role="option"]')).toEqual(["D1", "D2"]);
  });

  it("commits an option from the secondary select", async () => {
    const { arg, target, handleEdit } = await mountInput();
    await openSecondary(target);

    const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
      (el) => el.textContent?.trim() === "D1",
    );
    option!.click();
    await settle();

    expect(handleEdit).toHaveBeenCalledTimes(1);
    expect(arg.value).toBe("20261221_d1");
    expect(popoverContent()).toBeNull();
  });

  it("keeps an empty group in the group column and still counts it as a group", async () => {
    const { target } = await mountInput(
      makeArg({
        value: "20261221_d2",
        option_dict: { "20261221": ["20261221_d1", "20261221_d2"], "20250520": [] },
        option_i18n: { "20261221": "2026-12-21 活动", "20250520": "2025-05-20 活动" },
      }),
    );

    // Two groups, one of them empty: not collapsed to a plain select
    expect(selectTrigger(target)).toBeNull();
    expect(popoverTrigger(target)).not.toBeNull();

    await openSecondary(target);
    expect(labels('[role="tab"]')).toEqual(["2025-05-20 活动", "2026-12-21 活动"]);

    // Previewing the empty group shows no options
    const emptyTab = [...document.querySelectorAll<HTMLElement>('[role="tab"]')].find(
      (el) => el.textContent?.trim() === "2025-05-20 活动",
    )!;
    emptyTab.click();
    await settle();
    expect(labels('[role="option"]')).toEqual([]);
  });

  it("keeps an empty first group in the group column", async () => {
    const { target } = await mountInput(
      makeArg({
        value: "20261221_d2",
        option_dict: { "20250520": [], "20261221": ["20261221_d1", "20261221_d2"] },
        option_i18n: { "20261221": "2026-12-21 活动", "20250520": "2025-05-20 活动" },
      }),
    );

    await openSecondary(target);
    expect(labels('[role="tab"]')).toEqual(["2025-05-20 活动", "2026-12-21 活动"]);
  });
});

describe("TestSecondarySelectCompactEmpty", () => {
  it("falls back to the secondary select empty state without option_dict", async () => {
    const { target } = await mountInput(makeArg({ option_dict: undefined }));

    expect(popoverTrigger(target)).not.toBeNull();
    await openSecondary(target);
    expect(document.body.textContent).toContain("No options available");
  });
});
