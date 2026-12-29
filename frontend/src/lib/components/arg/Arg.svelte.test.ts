/**
 * Tests of Arg.svelte, the dt -> component registry of the settings rows.
 *
 * dt="input-line" is the single line text box: it is drawn like the textarea of
 * dt="textarea" but edited by an <input>, so a newline can not be typed and
 * never breaks the line. The backend gives it the vertical layout, where the
 * input takes the whole width of the card.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushEffects } from "$lib/test-utils/flush-effects";
import Arg from "./Arg.svelte";
import type { ArgData } from "./utils.svelte";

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
    group: "EmulatorInfo",
    arg: "Name",
    dt: "input-line",
    value: "some text",
    name: "Name",
    // the backend sets `layout: vert` for the textarea-like datatypes
    layout: "vert",
    ...overrides,
  };
}

async function mountArg(arg: ArgData) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const data = $state(arg);
  const handleEdit = vi.fn();
  const handleReset = vi.fn();
  mounted.push(mount(Arg, { target, props: { data, handleEdit, handleReset } }));
  await flushEffects();
  return { arg: data, target, handleEdit, handleReset };
}

function textInput(target: HTMLElement): HTMLInputElement {
  const input = target.querySelector("input");
  if (input === null) throw new Error("the row has no input");
  return input;
}

/** The bottom accent line dt="input" draws below the field */
function bottomLine(target: HTMLElement): Element | null {
  return target.querySelector(".border-b-2");
}

/**
 * The popup of a bits-ui select renders through the presence layer, which
 * settles after a frame the way the real page opens it.
 */
async function settle() {
  await flushEffects();
  await new Promise((resolve) => requestAnimationFrame(resolve));
  await flushEffects();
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

describe("TestArgInputLine", () => {
  it("edits the value with an input, not a textarea", async () => {
    const { target } = await mountArg(makeArg());

    expect(target.querySelector("textarea")).toBeNull();
    expect(textInput(target).type).toBe("text");
    expect(textInput(target).value).toBe("some text");
  });

  it("draws the textarea box instead of the bottom accent line", async () => {
    const { target } = await mountArg(makeArg());
    const input = textInput(target);

    // exact tokens: the base class of the shadcn input carries "file:border-0"
    expect(input.classList.contains("bg-accent")).toBe(true);
    expect(input.classList.contains("font-mono")).toBe(true);
    expect(input.classList.contains("border-0")).toBe(false);
    expect(bottomLine(target)).toBeNull();
  });

  it("keeps the flat row of dt=input unchanged", async () => {
    const { target } = await mountArg(makeArg({ dt: "input" }));
    const input = textInput(target);

    expect(input.classList.contains("border-0")).toBe(true);
    expect(input.classList.contains("bg-accent")).toBe(false);
    expect(bottomLine(target)).not.toBeNull();
  });

  it("drops the box in the desc layout, which shows plain text", async () => {
    const { target } = await mountArg(makeArg({ layout: "desc" }));
    const input = textInput(target);

    expect(input.classList.contains("bg-accent")).toBe(false);
    expect(input.classList.contains("border-0")).toBe(true);
  });

  it("shows a value with a newline on one line", async () => {
    const { target } = await mountArg(makeArg({ value: "first\nsecond" }));

    // <input type="text"> strips the newlines of its value, so the line never breaks
    expect(textInput(target).value).toBe("firstsecond");
  });

  it("does not rewrite a value with a newline when it is not edited", async () => {
    const { target, handleEdit } = await mountArg(makeArg({ value: "first\nsecond" }));
    const input = textInput(target);

    input.dispatchEvent(new Event("focus"));
    input.dispatchEvent(new Event("blur"));
    await flushEffects();

    expect(handleEdit).not.toHaveBeenCalled();
  });

  it("commits an edit on blur", async () => {
    const { arg, target, handleEdit } = await mountArg(makeArg());
    const input = textInput(target);

    input.value = "edited";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("blur"));
    await flushEffects();

    expect(arg.value).toBe("edited");
    expect(handleEdit).toHaveBeenCalledTimes(1);
  });
});

describe("TestArgCompactSelect", () => {
  it("maps select-compact and renders a single option as static", async () => {
    const { target } = await mountArg(
      makeArg({
        dt: "select-compact",
        layout: undefined,
        value: "auto",
        option: ["auto"],
        option_i18n: { auto: "Auto" },
      }),
    );

    expect(target.querySelector("[data-slot='select-trigger']")).toBeNull();
    expect(target.textContent).toContain("Auto");
  });

  it("maps select-compact and keeps the select for several options", async () => {
    const { target } = await mountArg(
      makeArg({ dt: "select-compact", layout: undefined, value: "auto", option: ["auto", "manual"] }),
    );

    expect(target.querySelector("[data-slot='select-trigger']")).not.toBeNull();
  });

  it("maps secondary-select-compact and renders a single group as a plain select", async () => {
    const { target } = await mountArg(
      makeArg({
        dt: "secondary-select-compact",
        layout: undefined,
        value: "a",
        option: undefined,
        option_group: { only: ["a", "b"] },
      }),
    );

    const trigger = target.querySelector<HTMLButtonElement>("[data-slot='select-trigger']");
    expect(trigger).not.toBeNull();

    trigger!.click();
    await settle();

    // The plain select shows the group name as its heading, not a group column
    expect(document.querySelector("[data-slot='select-group-heading']")?.textContent?.trim()).toBe("only");
    expect(document.querySelector("[data-slot='select-item']")).not.toBeNull();
    expect(document.querySelector('[role="tab"]')).toBeNull();
  });

  it("maps secondary-select-compact and renders several groups as the secondary select", async () => {
    const { target } = await mountArg(
      makeArg({
        dt: "secondary-select-compact",
        layout: undefined,
        value: "a",
        option: undefined,
        option_group: { g1: ["a", "b"], g2: ["c"] },
      }),
    );

    const trigger = target.querySelector<HTMLButtonElement>("[data-slot='select-trigger']");
    expect(trigger).not.toBeNull();

    trigger!.click();
    await settle();

    // The two column popup of the secondary select, a plain select renders select items instead
    expect(document.querySelector("[data-slot='select-item']")).toBeNull();
    expect([...document.querySelectorAll<HTMLElement>('[role="tab"]')].map((el) => el.textContent?.trim())).toEqual([
      "g1",
      "g2",
    ]);
  });
});
