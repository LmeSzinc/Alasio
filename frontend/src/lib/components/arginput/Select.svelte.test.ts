/**
 * Tests for the dt=select input (Select.svelte)
 *
 * The popup is one column wide, so "width" is the popup width in input box
 * widths relative to the trigger: it can not be narrower than the trigger, so
 * 1 is both the minimum and the default that keeps the popup at the trigger
 * width.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import Select from "./Select.svelte";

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
    dt: "select",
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

async function mountInput(arg: ArgData = makeArg()) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const handleEdit = vi.fn();
  mounted.push(mount(Select, { target, props: { data: arg, handleEdit } }));
  await settle();
  return { arg, target, handleEdit };
}

function trigger(target: HTMLElement): HTMLButtonElement | null {
  return target.querySelector<HTMLButtonElement>("[data-slot='select-trigger']");
}

function content(): HTMLElement | null {
  return document.querySelector<HTMLElement>("[data-slot='select-content']");
}

/** Opens the popup the way a user does: a click on the trigger. */
async function openPopup(target: HTMLElement) {
  trigger(target)!.click();
  await settle();
}

/** Mounts, opens the popup and returns its content element. */
async function openWithWidth(width: ArgData["width"]): Promise<HTMLElement> {
  const arg = makeArg({ width });
  const { target } = await mountInput(arg);
  await openPopup(target);
  const element = content();
  if (!element) throw new Error("the popup did not open");
  return element;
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

describe("TestSelectWidth", () => {
  it("keeps the popup at the trigger width without a width", async () => {
    const popup = await openWithWidth(undefined);

    expect(popup.style.width).toBe("");
  });

  it("uses a single number as the popup width relative to the trigger", async () => {
    expect((await openWithWidth(2)).style.width).toBe("calc(var(--bits-floating-anchor-width) * 2)");
  });

  it("keeps a fractional width", async () => {
    expect((await openWithWidth(1.5)).style.width).toBe("calc(var(--bits-floating-anchor-width) * 1.5)");
  });

  it("accepts the maximum width", async () => {
    expect((await openWithWidth(5)).style.width).toBe("calc(var(--bits-floating-anchor-width) * 5)");
  });

  it("keeps the trigger width for the default width 1", async () => {
    expect((await openWithWidth(1)).style.width).toBe("");
  });

  it.each([
    ["the default width 1", 1],
    ["a width below the minimum", 0.9],
    ["a width above the maximum", 6],
    ["a non numeric width", "wide"],
    ["a column dict", { group: 1 }],
  ] as [string, ArgData["width"]][])("keeps the trigger width for %s", async (_name, width) => {
    expect((await openWithWidth(width)).style.width).toBe("");
  });
});
