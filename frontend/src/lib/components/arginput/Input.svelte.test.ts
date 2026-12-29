/**
 * Tests of the `inactive` state of Input.svelte, the weakened look of the inner
 * input of a disabled optional arg.
 *
 * The row keeps its size and stays editable, only the colors change: muted
 * text, no underline / box border by default, a gray line (or border for the
 * box of dt=input-line) while the row is hovered or the input is focused. The
 * inputs without the flag keep the plain look.
 */
import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ArgData } from "$lib/components/arg/utils.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import Input from "./Input.svelte";

let mounted: any[] = [];

function makeArg(overrides: Partial<ArgData> = {}): ArgData {
  return {
    task: "Test",
    group: "EmulatorInfo",
    arg: "Name",
    dt: "input",
    value: "some text",
    name: "Name",
    ...overrides,
  };
}

async function mountInput(arg: ArgData = makeArg(), extraProps: Record<string, any> = {}) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const data = $state(arg);
  mounted.push(mount(Input, { target, props: { data, ...extraProps } }));
  await flushEffects();
  const input = target.querySelector("input");
  if (input === null) throw new Error("the row has no input");
  return { arg: data, target, input };
}

function bottomLine(target: HTMLElement): HTMLElement | null {
  return target.querySelector<HTMLElement>(".border-b-2");
}

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
});

describe("TestInputInactive", () => {
  it("weakens an underline row that is not active", async () => {
    const { target, input } = await mountInput(makeArg(), { inactive: true });

    expect(input.classList.contains("text-muted-foreground")).toBe(true);
    const line = bottomLine(target)!;
    expect(line.classList.contains("border-transparent")).toBe(true);
    expect(line.classList.contains("group-hover:border-muted-foreground/40")).toBe(true);
    expect(line.classList.contains("peer-focus-visible:border-muted-foreground/60")).toBe(true);
    expect(line.classList.contains("border-primary")).toBe(false);
  });

  it("keeps the plain look without the flag", async () => {
    const { target, input } = await mountInput(makeArg());

    expect(input.classList.contains("text-muted-foreground")).toBe(false);
    const line = bottomLine(target)!;
    expect(line.classList.contains("border-primary")).toBe(true);
    expect(line.classList.contains("peer-focus-visible:border-foreground/35")).toBe(true);
  });

  it("keeps the disabled input editable", async () => {
    const { input } = await mountInput(makeArg(), { inactive: true });

    expect(input.disabled).toBe(false);
    expect(input.readOnly).toBe(false);
  });

  it("weakens the box of dt=input-line with a transparent border", async () => {
    const { input } = await mountInput(makeArg({ dt: "input-line", value: "S9-E-315" }), { inactive: true });

    expect(input.classList.contains("bg-accent")).toBe(false);
    expect(input.classList.contains("bg-muted/30")).toBe(true);
    expect(input.classList.contains("border-transparent")).toBe(true);
    expect(input.classList.contains("text-muted-foreground")).toBe(true);
    expect(input.classList.contains("group-hover:border-muted-foreground/40")).toBe(true);
    expect(input.classList.contains("focus-visible:border-muted-foreground/60")).toBe(true);
    expect(bottomLine(document.body)).toBeNull();
  });

  it("keeps the box of an active dt=input-line unchanged", async () => {
    const { input } = await mountInput(makeArg({ dt: "input-line", value: "S9-E-315" }));

    expect(input.classList.contains("bg-accent")).toBe(true);
    expect(input.classList.contains("bg-muted/30")).toBe(false);
    expect(input.classList.contains("border-transparent")).toBe(false);
    expect(input.classList.contains("text-muted-foreground")).toBe(false);
  });

  it("changes only the text color in the desc layout", async () => {
    const { target, input } = await mountInput(makeArg(), { inactive: true, isDesc: true });

    // the desc row already has no underline until hover, the flag adds nothing
    const line = bottomLine(target)!;
    expect(line.classList.contains("border-transparent")).toBe(true);
    expect(line.classList.contains("group-hover:border-primary")).toBe(true);
    expect(input.classList.contains("text-muted-foreground")).toBe(true);
  });

  it("keeps the error ring of an inactive input", async () => {
    const { target, input } = await mountInput(makeArg({ dt: "input-int", value: 30, ge: 0, le: 10 }), {
      inactive: true,
    });

    input.value = "50";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("blur"));
    await flushEffects();

    expect(target.textContent).toContain("Value must be less than or equal to 10");
    expect(input.classList.contains("ring-2")).toBe(true);
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });
});
