/**
 * Tests for the dt=select-compact input (SelectCompact.svelte)
 *
 * Compact only picks the input component: a single option renders as static,
 * several options render the normal select. The option rules and the data
 * structure are the same as dt=select.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import SelectCompact from "./SelectCompact.svelte";

/** jsdom has no ResizeObserver, which the floating layer of bits-ui needs */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function makeArg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "Campaign",
    arg: "Mode",
    dt: "select-compact",
    value: "auto",
    option: ["auto", "manual", "disabled"],
    option_i18n: { auto: "Auto", manual: "Manual", disabled: "Disabled" },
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

async function mountInput(arg: ArgData = makeArg(), extraProps: Record<string, any> = {}) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const handleEdit = vi.fn();
  mounted.push(mount(SelectCompact, { target, props: { data: arg, handleEdit, ...extraProps } }));
  await settle();
  return { arg, target, handleEdit };
}

function trigger(target: HTMLElement): HTMLButtonElement | null {
  return target.querySelector<HTMLButtonElement>("[data-slot='select-trigger']");
}

function items(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>("[data-slot='select-item']")];
}

async function pick(label: string) {
  const item = items().find((el) => el.textContent?.trim() === label);
  expect(item, `no option "${label}" in the popup`).toBeDefined();
  // bits-ui commits an item on pointerup, a click alone does not select it
  item!.dispatchEvent(new Event("pointerdown", { bubbles: true, cancelable: true }));
  item!.dispatchEvent(new Event("pointerup", { bubbles: true }));
  await settle();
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

describe("TestSelectCompactRender", () => {
  it("renders a single option as static with its translated label", async () => {
    const { target } = await mountInput(makeArg({ value: "auto", option: ["auto"] }));

    expect(trigger(target)).toBeNull();
    expect(target.querySelector(".font-semibold")?.textContent?.trim()).toBe("Auto");
  });

  it("renders several options as the normal select", async () => {
    const { target } = await mountInput();

    expect(trigger(target)?.textContent?.trim()).toBe("Auto");
  });

  it("passes class and isDesc through to the chosen component", async () => {
    const { target } = await mountInput(makeArg(), { class: "custom-class", isDesc: true });

    expect(target.querySelector(".custom-class")).not.toBeNull();
    // isDesc makes the bottom line transparent until hover
    const line = target.querySelector(".border-b-2");
    expect(line?.classList.contains("border-transparent")).toBe(true);
  });
});

describe("TestSelectCompactSelect", () => {
  it("lists the options of data.option and commits the picked one", async () => {
    const { arg, target, handleEdit } = await mountInput();

    trigger(target)!.click();
    await settle();

    expect(items().map((el) => el.textContent?.trim())).toEqual(["Auto", "Manual", "Disabled"]);

    await pick("Manual");

    expect(handleEdit).toHaveBeenCalledTimes(1);
    expect(handleEdit.mock.calls[0][0].value).toBe("manual");
    expect(arg.value).toBe("manual");
    expect(trigger(target)?.textContent?.trim()).toBe("Manual");
  });

  it("does not render a group heading", async () => {
    const { target } = await mountInput();

    trigger(target)!.click();
    await settle();

    expect(document.querySelector("[data-slot='select-group-heading']")).toBeNull();
  });
});
