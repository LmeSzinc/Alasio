/**
 * Tests for the group level advanced demo of the config display page.
 *
 * The page shows the generated rows of an advanced group: the level of the
 * group is written on its rows, an arg level overrides it, and the summary row
 * of a dashboard group carries the level on its `_info` row. The second card
 * holds advanced rows only, which folds into a bar while the toggle is closed.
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

/** jsdom has no IntersectionObserver either */
class IntersectionObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
}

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

/** The advanced settings toggle of a card */
function advancedToggle(element: HTMLElement): HTMLButtonElement | undefined {
  return [...element.querySelectorAll<HTMLButtonElement>("button")].find((button) =>
    button.textContent?.includes(t.Input.Advanced()),
  );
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

describe("TestGroupAdvancedDemo", () => {
  it("keeps the level 2 rows, the dashboard summary and the default level 1 row hidden", async () => {
    const target = await mountPage();
    const demo = target.querySelector<HTMLElement>("#card-GroupAdvanced")!;
    expect(demo).not.toBeNull();

    expect(demo.textContent).toContain("group advanced: none");
    expect(demo.textContent).not.toContain("group advanced: 2");
    expect(demo.textContent).not.toContain("AutoSearch");
    expect(demo.textContent).not.toContain("dashboard group advanced: 2");
    // the level 1 row the user changed stays on screen, the one at its default does not
    expect(demo.textContent).toContain("changed row (default: info)");
    expect(demo.textContent).not.toContain("row at its default");
    expect(demo.textContent).not.toContain("row advanced: 2");
  });

  it("reveals every advanced row and the dashboard summary on the toggle", async () => {
    const target = await mountPage();
    const demo = target.querySelector<HTMLElement>("#card-GroupAdvanced")!;

    advancedToggle(demo)!.click();
    await settle();

    expect(demo.textContent).toContain("group advanced: 2");
    expect(demo.textContent).toContain("AutoSearch");
    expect(demo.textContent).toContain("row at its default");
    expect(demo.textContent).toContain("row advanced: 2");
    expect(demo.textContent).toContain("dashboard group advanced: 2");
  });

  it("folds the Full Advanced card into a bar and expands it on a click", async () => {
    const target = await mountPage();
    const bar = target.querySelector<HTMLButtonElement>(
      '[data-slot="advanced-card-bar"][aria-controls="card-FullAdvanced"]',
    )!;

    expect(bar).not.toBeNull();
    expect(bar.textContent).toContain("Full Advanced");
    expect(target.querySelector("#card-FullAdvanced")).toBeNull();

    bar.click();
    await settle();

    const expanded = target.querySelector<HTMLElement>("#card-FullAdvanced")!;
    expect(expanded).not.toBeNull();
    expect(expanded.textContent).toContain("MaxThreads");
    expect(expanded.textContent).toContain("CleanOnStart (default false)");

    // the toggle of the expanded card folds it back into the bar
    advancedToggle(expanded)!.click();
    await settle();

    expect(target.querySelector("#card-FullAdvanced")).toBeNull();
    expect(target.querySelector('[data-slot="advanced-card-bar"][aria-controls="card-FullAdvanced"]')).not.toBeNull();
  });
});

describe("TestNavSidebarDemo", () => {
  /** The button of one row of the mock configuration navigation, by its label */
  function navRow(target: HTMLElement, name: string): HTMLButtonElement {
    const label = [...target.querySelectorAll<HTMLElement>('nav [data-slot="sidebar-label"]')].find(
      (element) => element.querySelector(":scope > div > div:last-child")?.textContent?.trim() === name,
    );
    expect(label, `no nav row "${name}"`).toBeDefined();
    return label!.closest("button")!;
  }

  it("weakens the inactive row of a fully advanced card", async () => {
    const target = await mountPage();
    const row = navRow(target, "Full Advanced");

    expect(row.classList.contains("font-normal")).toBe(true);
    expect(row.classList.contains("text-muted-foreground/70")).toBe(true);
    expect(row.querySelector('[data-slot="nav-advanced-cog"]')).not.toBeNull();
    // the card does not display a Scheduler group, so it carries no badge
    expect(row.querySelector('[data-slot="nav-scheduler-badge"]')).toBeNull();
  });

  it("keeps the cog left of the scheduler badge of an advanced task", async () => {
    const target = await mountPage();
    const row = navRow(target, "Full Advanced · task");
    const children = [...row.querySelectorAll('[data-slot^="nav-"]')].map((element) =>
      element.getAttribute("data-slot"),
    );

    expect(row.classList.contains("text-muted-foreground/70")).toBe(true);
    expect(children).toEqual(["nav-advanced-cog", "nav-scheduler-badge"]);
  });

  it("does not weaken the row of a card with plain settings", async () => {
    const target = await mountPage();
    const row = navRow(target, "Group Advanced");

    expect(row.classList.contains("font-medium")).toBe(true);
    expect(row.classList.contains("text-foreground/80")).toBe(true);
    expect(row.querySelector('[data-slot="nav-advanced-cog"]')).toBeNull();
    // the mock row is not a task, so it carries no scheduler badge
    expect(row.querySelector('[data-slot="nav-scheduler-badge"]')).toBeNull();
  });

  it("keeps the full style of the active row, advanced or not", async () => {
    const target = await mountPage();
    const activeAdvanced = navRow(target, "Advanced active card");
    const activePlain = navRow(target, "Current card");

    for (const row of [activeAdvanced, activePlain]) {
      expect(row.classList.contains("font-semibold")).toBe(true);
      expect(row.classList.contains("text-primary")).toBe(true);
    }
    // the cog is the mark of the card, it stays while the row is active
    expect(activeAdvanced.querySelector('[data-slot="nav-advanced-cog"]')).not.toBeNull();
    expect(activePlain.querySelector('[data-slot="nav-advanced-cog"]')).toBeNull();
  });
});
