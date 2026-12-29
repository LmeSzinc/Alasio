/**
 * Tests for the input of the optional datatypes (OptionalInput.svelte).
 *
 * The inner input is the plain Input.svelte of the base datatype, this
 * component wraps the { enable, value } pair around it and puts the state
 * switch in the same field row: the switch and the text share one underline
 * (or one box) and one focus ring. An edit only changes the inner value,
 * flipping the switch keeps the inner value and the draft the user is typing
 * (including a text the input refuses), and the reset button resets the whole
 * arg.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import OptionalInput from "./OptionalInput.svelte";

let mounted: any[] = [];

function makeArg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "StopCondition",
    arg: "RunCount",
    dt: "input-int-optional",
    value: { enable: false, value: 30 },
    name: "RunCount",
    ge: 0,
    le: 999,
    ...overrides,
  };
}

async function mountInput(arg: ArgData = makeArg()) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const data = $state(arg);
  const handleEdit = vi.fn();
  const handleReset = vi.fn();
  mounted.push(mount(OptionalInput, { target, props: { data, handleEdit, handleReset } }));
  await flushEffects();
  const input = textInput(target);
  const toggle = toggleButton(target);
  // the switch is the leading control of the field row, the row of the input
  return { arg: data, target, handleEdit, handleReset, input, toggle, field: toggle.parentElement! };
}

function toggleButton(target: HTMLElement): HTMLButtonElement {
  const button = target.querySelector<HTMLButtonElement>("button[aria-pressed]");
  if (button === null) throw new Error("the row has no switch");
  return button;
}

function textInput(target: HTMLElement): HTMLInputElement {
  const input = target.querySelector("input");
  if (input === null) throw new Error("the row has no input");
  return input;
}

/** Type a text and leave the input, the input commits on blur */
async function typeAndBlur(input: HTMLInputElement, text: string) {
  input.value = text;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("blur"));
  await flushEffects();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.useRealTimers();
});

describe("TestOptionalInputValue", () => {
  it("renders the inner value of an input-int-optional arg", async () => {
    const { input } = await mountInput();

    expect(input.type).toBe("text");
    expect(input.value).toBe("30");
  });

  it("edits only the inner value, the flag of the pair stays as it is", async () => {
    const { arg, handleEdit, input } = await mountInput();

    await typeAndBlur(input, "50");

    expect(arg.value).toEqual({ enable: false, value: 50 });
    expect(handleEdit).toHaveBeenCalledTimes(1);
    expect(handleEdit.mock.calls[0][0].value).toEqual({ enable: false, value: 50 });
  });

  it("uses the flag the switch set while the draft was in the input", async () => {
    const { arg, input } = await mountInput();

    // the switch flips the flag of the pair, the inner value is untouched
    arg.value = { enable: true, value: 30 };
    await flushEffects();
    await typeAndBlur(input, "50");

    expect(arg.value).toEqual({ enable: true, value: 50 });
  });

  it("keeps an invalid draft and its error when the switch flips", async () => {
    const { arg, handleEdit, target, input } = await mountInput();

    input.value = "3x";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("blur"));
    await flushEffects();

    // the invalid text stays in the input, nothing is committed
    expect(handleEdit).not.toHaveBeenCalled();
    expect(input.value).toBe("3x");
    expect(target.textContent).toContain("Please enter a valid integer");

    arg.value = { enable: true, value: 30 };
    await flushEffects();

    // the inner input was not rebuilt: the draft and the error are still there
    expect(input.value).toBe("3x");
    expect(target.textContent).toContain("Please enter a valid integer");

    await typeAndBlur(input, "50");
    expect(arg.value).toEqual({ enable: true, value: 50 });
  });

  it("follows a value replaced from outside", async () => {
    const { arg, input } = await mountInput();

    arg.value = { enable: true, value: 77 };
    await flushEffects();

    expect(input.value).toBe("77");
  });

  it("resets the whole arg with the reset button of the inner input", async () => {
    const { handleReset, input } = await mountInput();

    input.dispatchEvent(new Event("focus"));
    await flushEffects();
    const reset = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
      (button) => button.getAttribute("aria-label") === "Reset value",
    );
    expect(reset, "the inner input has no reset button").not.toBeUndefined();

    reset!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    reset!.click();
    await flushEffects();

    expect(handleReset).toHaveBeenCalledTimes(1);
    expect(handleReset.mock.calls[0][0].value).toEqual({ enable: false, value: 30 });
  });
});

describe("TestOptionalInputStyle", () => {
  it("weakens the inner input while the arg is disabled", async () => {
    const { input } = await mountInput();

    expect(input.classList.contains("text-muted-foreground")).toBe(true);
    const line = document.querySelector(".border-b-2");
    expect(line, "the disabled row has no underline").not.toBeNull();
    expect(line!.classList.contains("border-transparent")).toBe(true);
    expect(line!.classList.contains("group-hover:border-muted-foreground/40")).toBe(true);
    expect(line!.classList.contains("peer-focus-visible:border-muted-foreground/60")).toBe(true);
  });

  it("keeps the plain look of the inner input while the arg is enabled", async () => {
    const { input } = await mountInput(makeArg({ value: { enable: true, value: 30 } }));

    expect(input.classList.contains("text-muted-foreground")).toBe(false);
    const line = document.querySelector(".border-b-2");
    expect(line!.classList.contains("border-primary")).toBe(true);
  });

  it("draws the box of dt=input-line around the switch and the text", async () => {
    const { field, input } = await mountInput(
      makeArg({ dt: "input-line-optional", value: { enable: false, value: "S9-E-315" } }),
    );

    // the field row holds the box, the input next to the switch stays bare
    expect(field.classList.contains("rounded-md")).toBe(true);
    expect(field.classList.contains("border")).toBe(true);
    // the switch keeps a tighter left inset than the text of the box (px-2.5)
    expect(field.classList.contains("pl-2")).toBe(true);
    expect(field.classList.contains("border-transparent")).toBe(true);
    expect(field.classList.contains("bg-muted/30")).toBe(true);
    expect(field.classList.contains("group-hover:border-muted-foreground/40")).toBe(true);
    expect(field.classList.contains("has-[:focus-visible]:border-muted-foreground/60")).toBe(true);
    expect(input.classList.contains("border-0")).toBe(true);
    expect(input.classList.contains("bg-transparent")).toBe(true);
    expect(input.classList.contains("text-muted-foreground")).toBe(true);
    expect(document.querySelector(".border-b-2")).toBeNull();
  });

  it("keeps the box of an enabled dt=input-line in the theme color", async () => {
    const { field } = await mountInput(
      makeArg({ dt: "input-line-optional", value: { enable: true, value: "S9-E-315" } }),
    );

    expect(field.classList.contains("bg-accent")).toBe(true);
    expect(field.classList.contains("border-input")).toBe(true);
    expect(field.classList.contains("has-[:focus-visible]:border-ring")).toBe(true);
  });
});

describe("TestOptionalField", () => {
  it("puts the switch and the text in one field row, the switch first", async () => {
    const { field, toggle, input } = await mountInput();

    expect(field.contains(toggle)).toBe(true);
    expect(field.contains(input)).toBe(true);
    expect(toggle.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("starts the switch where the text of a plain field starts", async () => {
    const { field, input } = await mountInput();

    // dt=input text keeps px-2 from the left edge of its underline, the switch
    // takes the same inset through the padding of the row
    // the switch sits a little inside the left end of the underline (dt=input
    // text keeps px-2 from it), so the field stays compact
    expect(field.classList.contains("pl-1.5")).toBe(true);
    // the input drops the padding on the side the switch sits on, the gap
    // between the switch and the text is the gap of the row
    expect(input.classList.contains("pl-0")).toBe(true);
    expect(field.classList.contains("gap-x-1.5")).toBe(true);
  });

  it("draws one underline across the switch and the text", async () => {
    const { field, toggle } = await mountInput();

    const line = field.querySelector<HTMLElement>(".border-b-2");
    expect(line, "the field row has no underline").not.toBeNull();
    // the line spans the whole row, the switch included, and the switch draws
    // no underline of its own
    expect(line!.classList.contains("left-0")).toBe(true);
    expect(line!.classList.contains("right-0")).toBe(true);
    expect(toggle.className).not.toContain("border");
  });

  it("puts the focus ring of the input on the field row, not on the input", async () => {
    const { field, input } = await mountInput();

    for (const name of [
      "has-[:focus-visible]:ring-2",
      "has-[:focus-visible]:ring-ring",
      "has-[:focus-visible]:ring-offset-5",
      "has-[:focus-visible]:ring-offset-background",
    ]) {
      expect(field.classList.contains(name), name).toBe(true);
    }
    // the ring keeps the rounded corners of a plain input, not a square box
    expect(field.classList.contains("rounded-md")).toBe(true);
    // the input does not draw a second ring of its own
    expect(input.classList.contains("focus-visible:ring-2")).toBe(false);
    expect(input.classList.contains("focus-visible:ring-0")).toBe(true);
  });

  it("moves the error ring of an invalid text to the field row", async () => {
    const { field, input } = await mountInput();

    input.value = "3x";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("blur"));
    await flushEffects();

    expect(field.classList.contains("ring-2")).toBe(true);
    expect(field.classList.contains("ring-destructive")).toBe(true);
    expect(input.classList.contains("ring-2")).toBe(false);
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });

  it("shows the reset button for the input, not for a clicked switch", async () => {
    await mountInput();

    const reset = document.querySelector<HTMLButtonElement>('button[aria-label="Reset value"]');
    expect(reset, "the row has no reset button").not.toBeNull();
    expect(reset!.className).toContain("group-has-[input:focus]:opacity-100");
    expect(reset!.className).not.toContain("group-focus-within");
  });
});
