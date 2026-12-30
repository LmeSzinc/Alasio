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

  it("marks the inactive row of a fully advanced card with the cog", async () => {
    const target = await mountPage();
    const row = navRow(target, "Full Advanced");

    // the cog marks the card, the label keeps the style of any other row
    expect(row.classList.contains("font-medium")).toBe(true);
    expect(row.classList.contains("text-foreground/80")).toBe(true);
    expect(row.classList.contains("text-muted-foreground/70")).toBe(false);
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

    expect(children).toEqual(["nav-advanced-cog", "nav-scheduler-badge"]);
  });

  it("paints the cog in the blue tone of the advanced setting", async () => {
    const target = await mountPage();
    const cog = navRow(target, "Full Advanced").querySelector('[data-slot="nav-advanced-cog"] svg')!;

    // the tone of the advanced setting, at the weight of the enabled scheduler
    // badge next to it (text-primary/70), so the mark does not outshout it
    expect(cog.getAttribute("class")).toContain("text-blue/70");
    expect(cog.classList.contains("text-muted-foreground/50")).toBe(false);
  });

  it("marks only the card of advanced settings, not the one with plain rows", async () => {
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

/**
 * The linkage demo: the navigation hides a card whose settings are all behind
 * the advanced toggle (the rule that folds the card into a bar on the page), the
 * same mock feeding both sides. Only a snapshot naming the displayed nav drives
 * the fold, the selected card keeps its row.
 */
describe("TestNavCardFoldLinkage", () => {
  /** The text a reader sees: the measuring layer of SafeBold is aria-hidden */
  function visibleText(element: HTMLElement): string {
    const clone = element.cloneNode(true) as HTMLElement;
    for (const hidden of clone.querySelectorAll('[aria-hidden="true"]')) {
      hidden.remove();
    }
    return clone.textContent?.trim() ?? "";
  }

  /** The row of one card of the mock fold linkage navigation, by its label */
  function linkageRow(target: HTMLElement, name: string): HTMLButtonElement | null {
    const nav = target.querySelector<HTMLElement>('nav[aria-label="Mock fold linkage navigation"]');
    const rows = [...(nav?.querySelectorAll<HTMLButtonElement>("button") ?? [])];
    return (
      rows.find((button) => {
        const label = button.querySelector<HTMLElement>('[data-slot="sidebar-label"]');
        return label ? visibleText(label) === name : false;
      }) ?? null
    );
  }
  /** Expands the folded card and ticks its level 1 row, which brings the card back */
  async function bringBackFoldedCard(target: HTMLElement) {
    const bar = target.querySelector<HTMLButtonElement>(
      '[data-slot="advanced-card-bar"][aria-controls="card-LinkageFold"]',
    );
    expect(bar).not.toBeNull();
    bar!.click();
    await settle();

    const card = target.querySelector<HTMLElement>("#card-LinkageFold")!;
    expect(card.textContent).toContain("level 1 row (default false)");
    card.querySelector<HTMLElement>('[data-slot="checkbox"]')!.click();
    await settle();
  }

  it("hides the row of the folded card and shows it once its level 1 row is changed", async () => {
    const target = await mountPage();

    expect(linkageRow(target, "Linkage · plain card")).not.toBeNull();
    expect(linkageRow(target, "Linkage · folded card")).toBeNull();
    // not rendered at all: the mock navigation holds no trace of the card
    const nav = target.querySelector<HTMLElement>('nav[aria-label="Mock fold linkage navigation"]')!;
    expect(nav.textContent).not.toContain("Linkage · folded card");

    // the card unfolds on the page and its row comes back in the navigation
    await bringBackFoldedCard(target);

    // the row it keeps is marked by the cog alone, its label reads as any other
    const row = linkageRow(target, "Linkage · folded card");
    expect(row).not.toBeNull();
    expect(row!.querySelector('[data-slot="nav-advanced-cog"] svg')!.getAttribute("class")).toContain("text-blue/70");
    expect(row!.classList.contains("text-foreground/80")).toBe(true);
  });

  it("falls back to the static mark for a snapshot of another nav", async () => {
    const target = await mountPage();
    await bringBackFoldedCard(target);
    expect(linkageRow(target, "Linkage · folded card")).not.toBeNull();

    // the snapshot no longer names the displayed nav: the static mark (advanced)
    // hides the row again
    target.querySelector<HTMLInputElement>('input[data-slot="linkage-nav-matches"]')!.click();
    await settle();

    expect(linkageRow(target, "Linkage · folded card")).toBeNull();
  });

  it("keeps the row of the selected card while it folds again", async () => {
    const target = await mountPage();
    await bringBackFoldedCard(target);

    linkageRow(target, "Linkage · folded card")!.click();
    await settle();
    // back at its default: the card folds, its row stays as the selected one
    target
      .querySelector<HTMLElement>("#card-LinkageFold")!
      .querySelector<HTMLElement>('[data-slot="checkbox"]')!
      .click();
    await settle();

    const row = linkageRow(target, "Linkage · folded card");
    expect(row).not.toBeNull();
    expect(row!.classList.contains("font-semibold")).toBe(true);
    expect(row!.querySelector('[data-slot="nav-advanced-cog"]')).not.toBeNull();
  });
});
