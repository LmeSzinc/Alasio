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

describe("TestArgOptional", () => {
  /** The fixed input column of the title row: w-9/20 of the row, capped at max-w-50 */
  function inputColumn(target: HTMLElement): HTMLElement | null {
    return [...target.querySelectorAll<HTMLElement>("div")].find((div) => div.classList.contains("w-9/20")) ?? null;
  }

  it("maps the four optional datatypes to the field of the base datatype", async () => {
    const cases: [string, any][] = [
      ["input-optional", { enable: true, value: "text" }],
      ["input-line-optional", { enable: true, value: "text" }],
      ["input-int-optional", { enable: true, value: 30 }],
      ["input-float-optional", { enable: true, value: 0.5 }],
    ];
    for (const [dt, value] of cases) {
      const { target } = await mountArg(makeArg({ dt, layout: undefined, value }));

      expect(textInput(target).value, dt).toBe(String(value.value));
      expect(target.querySelector("button[aria-pressed]"), dt).not.toBeNull();
    }
  });

  it("keeps the width of the input column of a plain row", async () => {
    const plain = await mountArg(makeArg({ dt: "input-int", layout: undefined, value: 30 }));
    const optional = await mountArg(
      makeArg({ dt: "input-int-optional", layout: undefined, value: { enable: false, value: 30 } }),
    );

    const plainColumn = inputColumn(plain.target)!;
    const optionalColumn = inputColumn(optional.target)!;
    expect([...optionalColumn.classList].sort()).toEqual([...plainColumn.classList].sort());
    expect(optionalColumn.classList.contains("w-9/20")).toBe(true);
    expect(optionalColumn.classList.contains("max-w-50")).toBe(true);
  });

  it("holds the switch inside the input column, left of the inner input", async () => {
    const { target } = await mountArg(
      makeArg({ dt: "input-int-optional", layout: undefined, value: { enable: false, value: 30 } }),
    );

    const column = inputColumn(target)!;
    const toggle = target.querySelector("button[aria-pressed]")!;
    const input = textInput(target);
    expect(column.contains(toggle)).toBe(true);
    expect(column.contains(input)).toBe(true);
    // the switch comes first, the input takes the rest of the column
    expect(toggle.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps the input column the last cell of the title row", async () => {
    const { target } = await mountArg(
      makeArg({ dt: "input-int-optional", layout: undefined, value: { enable: false, value: 30 }, name: "RunCount" }),
    );
    const row = target.querySelector(".min-h-7")!;
    const children = [...row.children];

    expect(children[0].textContent).toContain("RunCount");
    expect(children[1].classList.contains("w-9/20")).toBe(true);
    expect(children[1].querySelector("button[aria-pressed]")).not.toBeNull();
    expect(children.length).toBe(2);
  });

  it("toggles the flag of the arg from the switch", async () => {
    const { arg, target, handleEdit } = await mountArg(
      makeArg({ dt: "input-int-optional", layout: undefined, value: { enable: false, value: 30 } }),
    );

    target.querySelector<HTMLButtonElement>("button[aria-pressed]")!.click();
    await flushEffects();

    expect(arg.value).toEqual({ enable: true, value: 30 });
    expect(handleEdit).toHaveBeenCalledTimes(1);
  });

  it("puts the switch of the vertical layout in the input row, not in the title row", async () => {
    const { target } = await mountArg(
      makeArg({
        dt: "input-line-optional",
        layout: "vert",
        value: { enable: false, value: "S9-E-315" },
        name: "Filter",
      }),
    );
    // the box of dt=input-line renders an <input>, the box style is kept
    const input = textInput(target);
    const toggle = target.querySelector("button[aria-pressed]")!;
    const field = toggle.parentElement!;
    expect(field.classList.contains("bg-muted/30")).toBe(true);
    const rows = target.querySelector("div.flex.flex-col")!.children;
    const titleRow = rows[0];
    // the arg has no help, so the input row is the last row of the layout
    const inputRow = rows[rows.length - 1];

    expect(titleRow.contains(toggle)).toBe(false);
    expect(inputRow.contains(toggle)).toBe(true);
    expect(inputRow.contains(field)).toBe(true);
    expect(toggle.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("draws the underline of the field across the switch and the text", async () => {
    const { target } = await mountArg(
      makeArg({ dt: "input-int-optional", layout: undefined, value: { enable: true, value: 30 } }),
    );

    const column = inputColumn(target)!;
    const toggle = target.querySelector("button[aria-pressed]")!;
    const field = toggle.parentElement!;
    const line = column.querySelector(".border-b-2")!;

    expect(line.parentElement).toBe(field);
    expect(field.contains(toggle)).toBe(true);
    expect(field.contains(textInput(target))).toBe(true);
    expect(line.classList.contains("border-primary")).toBe(true);
    expect(field.classList.contains("has-[:focus-visible]:ring-2")).toBe(true);
  });
});
