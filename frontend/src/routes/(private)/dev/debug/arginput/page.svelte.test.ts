/**
 * Tests for the advanced settings demo of the arg input page.
 *
 * The page shows two cards of the same content, one with a Scheduler group and
 * one without, so the cog of the card header can be checked in both header
 * shapes: an arg marked `advanced` stays out of the card until the cog is
 * opened, the rows it reveals carry a gray pill, and a card without an advanced
 * arg has no cog at all.
 *
 * The file name ends with `.svelte.test.ts`, so the svelte plugin compiles it
 * as a svelte module (runes are available) and vitest still picks it up as
 * `*.test.ts`.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { t } from "$lib/i18n";
import { flushEffects } from "$lib/test-utils/flush-effects";
import Page from "./+page.svelte";

vi.mock("svelte-sonner", () => ({
  toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() },
}));

/** jsdom has no ResizeObserver; the page only needs one that exists */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

/** jsdom has no IntersectionObserver either, and the card list measures with it */
class IntersectionObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
}

// mount() is generic over the component's props/exports, so its return type
// cannot be spelled with ReturnType; the array only holds component handles
// for unmount.
let mounted: any[] = [];

async function settle() {
  for (let i = 0; i < 2; i++) {
    await flushEffects();
    await new Promise((resolve) => requestAnimationFrame(resolve));
  }
  await flushEffects();
}

/** Mount the demo page and return its target element. */
async function mountPage() {
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(Page, { target }));
  await settle();
  return target;
}

/** One card of the list, keyed the way ArgCardList keys its cards */
function card(target: HTMLElement, cardKey: string): HTMLElement {
  const element = target.querySelector<HTMLElement>(`[data-group-key="${cardKey}"]`);
  expect(element, `no card "${cardKey}" on the page`).not.toBeNull();
  return element!;
}

/** The advanced settings toggle of a card */
function advancedToggle(element: HTMLElement): HTMLButtonElement | undefined {
  return [...element.querySelectorAll<HTMLButtonElement>("button")].find((button) =>
    button.textContent?.includes(t.Input.Advanced()),
  );
}

function advancedPills(element: HTMLElement): Element[] {
  return [...element.querySelectorAll('[data-slot="badge"]')];
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", ResizeObserverStub);
  vi.stubGlobal("IntersectionObserver", IntersectionObserverStub);
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("TestAdvancedDemo", () => {
  it("shows a cog on both demo cards", async () => {
    const target = await mountPage();

    expect(advancedToggle(card(target, "AdvancedScheduler"))).not.toBeUndefined();
    expect(advancedToggle(card(target, "AdvancedPlain"))).not.toBeUndefined();
  });

  it("keeps the advanced rows of the scheduler card out of sight", async () => {
    const target = await mountPage();
    const demo = card(target, "AdvancedScheduler");

    // the plain row and the scheduler badge are always on the card
    expect(demo.textContent).toContain("select (always shown)");
    expect(demo.textContent).toContain("ENABLED");
    expect(demo.textContent).not.toContain("scheduler arg (advanced)");
    expect(demo.textContent).not.toContain("input-int (advanced)");
    expect(demo.textContent).not.toContain("input-float (advanced)");
    expect(advancedPills(demo)).toHaveLength(0);
  });

  it("reveals the scheduler arg and the group of advanced args on a click", async () => {
    const target = await mountPage();
    const demo = card(target, "AdvancedScheduler");

    advancedToggle(demo)!.click();
    await settle();

    // a scheduler arg other than Enable / NextRun is behind the same toggle
    expect(demo.textContent).toContain("scheduler arg (advanced)");
    expect(demo.textContent).toContain("input-int (advanced)");
    // Tuning holds advanced args only, so it comes with them
    expect(demo.textContent).toContain("input-float (advanced)");
    expect(advancedPills(demo)).toHaveLength(4);
  });

  it("keeps the toggle of the plain card independent", async () => {
    const target = await mountPage();
    const withScheduler = card(target, "AdvancedScheduler");
    const plain = card(target, "AdvancedPlain");

    advancedToggle(withScheduler)!.click();
    await settle();

    // the other card is still closed, and its scheduler arg does not exist
    expect(plain.textContent).toContain("select (always shown)");
    expect(plain.textContent).not.toContain("scheduler arg (advanced)");
    expect(plain.textContent).not.toContain("input-int (advanced)");
    expect(advancedPills(plain)).toHaveLength(0);

    advancedToggle(plain)!.click();
    await settle();

    expect(plain.textContent).toContain("input-int (advanced)");
    expect(plain.textContent).toContain("input-float (advanced)");
    expect(advancedPills(plain)).toHaveLength(3);
  });

  it("expands the folded help of a plain row with the toggle", async () => {
    const target = await mountPage();
    const plain = card(target, "AdvancedPlain");
    const help = "Folded help: the question mark expands it, and so does opening the advanced settings";

    expect(plain.textContent).not.toContain(help);
    advancedToggle(plain)!.click();
    await settle();

    expect(plain.textContent).toContain(help);

    // the question mark stays on the row, so the help can be folded again
    // without closing the advanced settings
    const question = [...plain.querySelectorAll("button")].find(
      (button) => button.getAttribute("aria-label") === t.Input.ShowHelp(),
    );
    expect(question, "the question mark must survive the advanced toggle").not.toBeUndefined();
    question!.click();
    await settle();

    expect(plain.textContent).not.toContain(help);
  });

  it("offers no cog on a card without an advanced arg", async () => {
    const target = await mountPage();

    expect(advancedToggle(card(target, "Input"))).toBeUndefined();
  });
});

describe("TestFilterOrderDemo", () => {
  /** The pills rows of the FilterOrder card, in display order */
  function pillRows(target: HTMLElement): HTMLElement[] {
    return [...card(target, "FilterOrder").querySelectorAll<HTMLElement>('[data-slot="filter-order-pills"]')];
  }

  it("keeps every normal filter-order demo valid and every edge demo showing errors", async () => {
    const target = await mountPage();
    const invalid = `[aria-label="${t.Input.FilterOrderInvalid()}"]`;
    const rows = pillRows(target);
    // Order, OrderEdge, Item, ItemEdge, SelectGroup, SelectGroupEdge, Pair, PairEdge, Group, GroupEdge
    expect(rows).toHaveLength(10);
    expect(rows.map((row) => row.querySelectorAll(invalid).length > 0)).toEqual([
      false,
      true,
      false,
      true,
      false,
      true,
      false,
      true,
      false,
      true,
    ]);
  });
});

describe("TestSelectCompactDemo", () => {
  /** The row of one arg of a card, by the title it shows */
  function rowByTitle(cardElement: HTMLElement, title: string): HTMLElement {
    const titleEl = [...cardElement.querySelectorAll<HTMLElement>("p")].find((el) => el.textContent?.trim() === title);
    expect(titleEl, `no row titled "${title}"`).toBeDefined();
    // p -> I18nText -> name group -> top row -> LayoutHorizontal root
    return titleEl!.parentElement!.parentElement!.parentElement!.parentElement!;
  }

  it("shows compact rows with the component picked from their options", async () => {
    const target = await mountPage();
    const selectCard = card(target, "Select");

    // A single option has nothing to choose: static, no trigger at all
    const compactSingle = rowByTitle(selectCard, "select-compact (single)");
    expect(compactSingle.querySelector("[data-slot='select-trigger']")).toBeNull();
    expect(compactSingle.querySelector(".font-semibold")?.textContent?.trim()).toBe("Auto");

    const secondarySingle = rowByTitle(selectCard, "secondary-select-compact (single)");
    expect(secondarySingle.querySelector("[data-slot='select-trigger']")).toBeNull();
    expect(secondarySingle.querySelector(".font-semibold")?.textContent?.trim()).toBe("D3");

    // Several options render the normal select
    expect(
      rowByTitle(selectCard, "select-compact (multi)").querySelector("[data-slot='select-trigger']"),
    ).not.toBeNull();
  });

  it("shows the group name heading on a single group compact row", async () => {
    const target = await mountPage();
    const selectCard = card(target, "Select");
    const row = rowByTitle(selectCard, "secondary-select-compact (one group)");
    const trigger = row.querySelector<HTMLElement>("[data-slot='select-trigger']");
    expect(trigger).not.toBeNull();

    trigger!.click();
    await settle();

    expect(document.querySelector("[data-slot='select-group-heading']")?.textContent?.trim()).toBe("2026-12-21 活动");
    expect(
      [...document.querySelectorAll<HTMLElement>("[data-slot='select-item']")].map((el) => el.textContent?.trim()),
    ).toEqual(["D1", "D2", "D3", "SP"]);
  });

  it("keeps the empty group in the secondary select of a compact row", async () => {
    const target = await mountPage();
    const selectCard = card(target, "Select");
    const row = rowByTitle(selectCard, "secondary-select-compact (empty group)");
    const trigger = row.querySelector<HTMLElement>("[data-slot='select-trigger']");
    expect(trigger).not.toBeNull();

    trigger!.click();
    await settle();

    expect([...document.querySelectorAll<HTMLElement>('[role="tab"]')].map((el) => el.textContent?.trim())).toEqual([
      "2025-05-20 活动",
      "2026-12-21 活动",
    ]);
  });
});

describe("TestOptionalDemo", () => {
  /** The row of one arg of a card, by the title it shows */
  function row(cardElement: HTMLElement, title: string): HTMLElement {
    const titleEl = [...cardElement.querySelectorAll<HTMLElement>("p")].find((el) => el.textContent?.trim() === title);
    expect(titleEl, `no row titled "${title}"`).toBeDefined();
    // p -> I18nText -> name group -> top row -> LayoutHorizontal root
    return titleEl!.parentElement!.parentElement!.parentElement!.parentElement!;
  }

  it("shows the state switch of the optional rows with its state", async () => {
    const target = await mountPage();
    const optional = card(target, "Optional");

    const enabled = row(optional, "input-int-optional (enabled)");
    expect(enabled.querySelector("button[aria-pressed]")!.getAttribute("aria-pressed")).toBe("true");
    expect(enabled.querySelector("input")!.value).toBe("30");

    const disabled = row(optional, "input-int-optional (disabled)");
    expect(disabled.querySelector("button[aria-pressed]")!.getAttribute("aria-pressed")).toBe("false");
    expect(disabled.querySelector("input")!.value).toBe("30");

    const line = row(optional, "input-line-optional");
    expect(line.querySelector("button[aria-pressed]")!.getAttribute("aria-pressed")).toBe("false");
    expect(line.querySelector("input")!.value).toBe("S9-E-315");
  });

  it("keeps the inner value when the switch of the card is clicked", async () => {
    const target = await mountPage();
    const disabled = row(card(target, "Optional"), "input-int-optional (disabled)");
    const toggle = disabled.querySelector<HTMLButtonElement>("button[aria-pressed]")!;

    toggle.click();
    await settle();

    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(disabled.querySelector("input")!.value).toBe("30");
  });

  it("keeps the plain input row for the alignment comparison", async () => {
    const target = await mountPage();
    const plain = row(card(target, "Optional"), "input (plain row: the inputs line up with the optional rows)");
    const optional = row(card(target, "Optional"), "input-int-optional (disabled)");

    expect(plain.querySelector("button[aria-pressed]")).toBeNull();
    // the switch of an optional row is part of its input column: both rows
    // keep the same column box, the switch sits left of the inner input
    const column = (element: HTMLElement) =>
      [...element.querySelectorAll<HTMLElement>("div")].find((div) => div.classList.contains("w-9/20"))!;
    expect([...column(optional).classList].sort()).toEqual([...column(plain).classList].sort());
    expect(column(plain).querySelector("button[aria-pressed]")).toBeNull();
    const toggle = column(optional).querySelector("button[aria-pressed]")!;
    expect(toggle).not.toBeNull();
    expect(
      toggle.compareDocumentPosition(column(optional).querySelector("input")!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });
});
