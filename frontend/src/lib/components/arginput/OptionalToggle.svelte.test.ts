/**
 * Tests for the state switch of the optional inputs (OptionalToggle.svelte).
 *
 * The switch is the leading control of the field of a dt="input-*-optional"
 * arg: it flips the enable flag and keeps the inner value. Enabled shows a
 * filled disc with a cut out check mark in the theme color, disabled the same
 * disc with a minus in a faint muted color. The switch draws neither an
 * underline nor a ring of its own: the field row around it draws both, across
 * the switch and the text together (see Input.svelte, OptionalInput.svelte).
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { t } from "$lib/i18n";
import { flushEffects } from "$lib/test-utils/flush-effects";
import OptionalToggle from "./OptionalToggle.svelte";

/** jsdom has no ResizeObserver, which the floating layer of bits-ui needs */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

let mounted: any[] = [];

function makeArg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "StopCondition",
    arg: "RunCount",
    dt: "input-int-optional",
    value: { enable: false, value: 30 },
    name: "RunCount",
    ...overrides,
  };
}

async function mountToggle(arg: ArgData = makeArg()) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const data = $state(arg);
  const handleEdit = vi.fn();
  mounted.push(mount(OptionalToggle, { target, props: { data, handleEdit } }));
  await flushEffects();
  const button = target.querySelector("button");
  if (button === null) throw new Error("the switch is not rendered");
  return { arg: data, target, handleEdit, button };
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", ResizeObserverStub);
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("TestOptionalToggleState", () => {
  it("shows the faint minus disc while disabled", async () => {
    const { button } = await mountToggle();

    expect(button.getAttribute("aria-pressed")).toBe("false");
    expect(button.getAttribute("aria-label")).toBe(t.Input.OptionalEnable({ name: "RunCount" }));
    expect(button.classList.contains("text-muted-foreground/25")).toBe(true);
    expect(button.classList.contains("h-7")).toBe(true);
    expect(button.classList.contains("w-3.5")).toBe(true);
    // the button is as wide as the icon, the pseudo element widens the hit area
    expect(button.classList.contains("after:-inset-x-1")).toBe(true);
    expect(button.querySelector("svg.lucide-circle-minus")).not.toBeNull();
    expect(button.querySelector("svg.lucide-circle-check")).toBeNull();
  });

  it("shows the theme check disc while enabled", async () => {
    const { button } = await mountToggle(makeArg({ value: { enable: true, value: 30 } }));

    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(button.classList.contains("text-primary/70")).toBe(true);
    expect(button.querySelector("svg.lucide-circle-check")).not.toBeNull();
    expect(button.querySelector("svg.lucide-circle-minus")).toBeNull();
  });

  it("draws neither an underline nor a ring of its own, the field row does", async () => {
    const { button } = await mountToggle(makeArg({ value: { enable: true, value: 30 } }));

    // the underline and the focus ring belong to the field row around the
    // switch: the switch and the text share them
    expect(button.className).not.toContain("border");
    expect(button.className).not.toContain("ring");
  });

  it("cuts the symbol out of the disc like the task mark of the navigation", async () => {
    const { button } = await mountToggle(makeArg({ value: { enable: true, value: 30 } }));
    const icon = button.querySelector("svg")!;

    expect(icon.classList.contains("size-3.5")).toBe(true);
    expect(icon.classList.contains("[&>circle]:fill-current")).toBe(true);
    expect(icon.classList.contains("[&>circle]:stroke-none")).toBe(true);
    expect(icon.classList.contains("[&>path]:stroke-card")).toBe(true);
  });
});

describe("TestOptionalToggleClick", () => {
  it("flips the flag and keeps the value", async () => {
    const { arg, handleEdit, button } = await mountToggle();

    button.click();
    await flushEffects();

    expect(arg.value).toEqual({ enable: true, value: 30 });
    expect(handleEdit).toHaveBeenCalledTimes(1);
    expect(handleEdit.mock.calls[0][0].value).toEqual({ enable: true, value: 30 });
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(button.classList.contains("text-primary/70")).toBe(true);
  });

  it("keeps the value when switched off again", async () => {
    const { arg, handleEdit, button } = await mountToggle(makeArg({ value: { enable: true, value: 77 } }));

    button.click();
    await flushEffects();
    expect(arg.value).toEqual({ enable: false, value: 77 });

    button.click();
    await flushEffects();
    expect(arg.value).toEqual({ enable: true, value: 77 });
    expect(handleEdit).toHaveBeenCalledTimes(2);
  });

  it("names the arg of the row when no translated name is set", async () => {
    const { button } = await mountToggle(makeArg({ name: undefined }));

    expect(button.getAttribute("aria-label")).toBe(t.Input.OptionalEnable({ name: "StopCondition.RunCount" }));
  });

  it("is a button, so keyboard activation toggles it", async () => {
    const { arg, button } = await mountToggle();

    expect(button.getAttribute("type")).toBe("button");
    // a native button activates on Enter and Space, which fires a click
    button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flushEffects();
    expect(arg.value.enable).toBe(true);
  });
});

describe("TestOptionalToggleTooltip", () => {
  /** Hover the switch the way a pointer does: bits-ui opens the tooltip on pointer enter */
  async function hover(element: HTMLElement) {
    element.dispatchEvent(new MouseEvent("pointerenter", { bubbles: false }));
    element.dispatchEvent(new MouseEvent("pointermove", { bubbles: true }));
    await flushEffects();
    await flushEffects();
  }

  function tooltipText(): string {
    return document.querySelector<HTMLElement>('[data-slot="tooltip-content"]')?.textContent?.trim() ?? "";
  }

  it("is the tooltip trigger of its state", async () => {
    const { button } = await mountToggle();

    expect(button.hasAttribute("data-tooltip-trigger")).toBe(true);
  });

  it("names the disabled state on hover", async () => {
    const { button } = await mountToggle();

    await hover(button);

    expect(tooltipText()).toBe(t.Input.OptionalDisabled());
  });

  it("names the enabled state on hover", async () => {
    const { button } = await mountToggle(makeArg({ value: { enable: true, value: 30 } }));

    await hover(button);

    expect(tooltipText()).toBe(t.Input.OptionalEnabled());
  });
});
