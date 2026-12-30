/**
 * Tests for the navigation of a config whose mod has no navigation data.
 *
 * Leaving a config whose mod has navigation data for one whose mod has none
 * rebinds the ConfigNav topic to an empty source. The backend states that the
 * topic has no data (`o: "del"` at the data root) instead of pushing a full,
 * so the client must drop the navigation of the previous config; otherwise it
 * would keep showing the previous config's groups and cards forever (an empty
 * snapshot is not pushed, so nothing would ever replace them).
 *
 * The test drives the real pipeline: the singleton ws client `useTopic` uses,
 * fed by FakeWebSocket exactly like the backend feeds it, with ConfigNav
 * mounted the way the config layout mounts it.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sidebarRowClass, sidebarRowIndicatorClass } from "$lib/components/sidebar-accordion";
import { FakeWebSocket } from "$lib/test-utils/fake-websocket";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { websocketClient } from "$lib/ws";
import { routeState } from "$lib/ws/route-state.svelte";
import ConfigNav from "./ConfigNav.svelte";
import ConfigNavHeaderFixture from "./ConfigNavHeaderFixture.svelte";
import { t } from "$lib/i18n";
import { uiState as ui } from "./state.svelte";

vi.stubGlobal("WebSocket", FakeWebSocket);

// The nav scrolls in a bits-ui ScrollArea, which measures its viewport with a
// ResizeObserver; jsdom has none.
vi.stubGlobal(
  "ResizeObserver",
  class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

/** Delivers the navigation of a mod: one group with one card. */
function deliverNav(group: string) {
  FakeWebSocket.last!.serverMessage(
    JSON.stringify({
      t: "ConfigNav",
      o: "full",
      v: { [group]: { _info: { i18n: group }, task1: { i18n: "Task 1" } } },
    }),
  );
}

/** Delivers the navigation with a name of multiple lines on the nav and card. */
function deliverMultilineNav() {
  FakeWebSocket.last!.serverMessage(
    JSON.stringify({
      t: "ConfigNav",
      o: "full",
      v: {
        main: { _info: { i18n: ["Main", "nav"] }, task1: { i18n: ["Task", "one"] } },
      },
    }),
  );
}

/**
 * The empty-state placeholder of the nav, or null when the nav has data. It is
 * laid out as a row of the sidebar family (the row metrics, the space of the
 * select indicator) and carries the style of the empty log panel
 * (LogDisplay.svelte): muted, small and italic.
 */
function emptyPlaceholder(target: HTMLElement): HTMLElement | null {
  return target.querySelector<HTMLElement>("span.italic");
}

/**
 * The rows of the label of a navigation row, a trigger or a card.
 *
 * A label may hold a measuring layer of SafeBold, which is aria-hidden and
 * carries the text twice: only what a reader sees is returned.
 */
function labelLines(row: HTMLElement): (string | undefined)[] {
  const label = row.querySelector<HTMLElement>('[data-slot="sidebar-label"]')!;
  return [...label.children].map((el) => {
    const visible = el.cloneNode(true) as HTMLElement;
    for (const hidden of visible.querySelectorAll('[aria-hidden="true"]')) {
      hidden.remove();
    }
    return visible.textContent?.trim();
  });
}

// mount() is generic over the component's props/exports, so its return type
// cannot be spelled with ReturnType; the array only holds component handles
// for unmount.
let mounted: any[] = [];

/** Mounts ConfigNav on an open connection and returns its target. */
async function mountNav(props: Record<string, any> = {}): Promise<HTMLElement> {
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(ConfigNav, { target, props }));
  await flushEffects();
  FakeWebSocket.last!.serverOpen();
  await flushEffects();
  return target;
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeWebSocket.reset();
  routeState.public = false;
  ui.setOverview();
  // Fresh session per test (see the overview Dashboard.svelte.test.ts): the
  // singleton client keeps its connection generation, and a stale one would
  // make the next serverOpen look like a reconnect.
  websocketClient.disconnect();
  websocketClient.connectionGeneration = 0;
});

afterEach(() => {
  for (const component of mounted) {
    unmount(component);
  }
  mounted = [];
  document.body.innerHTML = "";
  websocketClient.disconnect();
  vi.useRealTimers();
});

describe("TestConfigNavEmptyConfig", () => {
  it("drops the previous config's navigation when the topic has no data", async () => {
    const target = await mountNav();

    // The config of a mod with navigation data: its groups are displayed
    deliverNav("main");
    await flushEffects();
    expect(target.textContent).toContain("main");

    // Switch to a config whose mod has no navigation data: the backend states
    // the topic has no data, the previous navigation must not stay
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigNav", o: "del" }));
    await flushEffects();
    expect(target.textContent).not.toContain("main");

    // ... the placeholder replaces it, in the style of the empty log panel.
    // The order is the one prettier sorts the classes into.
    const placeholder = emptyPlaceholder(target);
    expect(placeholder?.textContent).toBe("No navigation data");
    expect(placeholder?.className).toBe("text-sm text-muted-foreground italic");

    // ... laid out as a row of the sidebar family: the metrics of a row and
    // the space of the select indicator before the label, so the placeholder
    // lines up with the entries above instead of being a paragraph of its own
    const row = placeholder?.parentElement;
    expect(row?.className).toContain(sidebarRowClass);
    const indicator = row?.querySelector<HTMLElement>('div[aria-hidden="true"]');
    expect(indicator?.className).toContain(sidebarRowIndicatorClass);
  });

  it("displays the navigation of the config opened after an empty one", async () => {
    const target = await mountNav();

    deliverNav("main");
    await flushEffects();
    FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigNav", o: "del" }));
    await flushEffects();
    expect(emptyPlaceholder(target)).not.toBeNull();

    // The next config has navigation data: its groups replace the placeholder
    deliverNav("opsi");
    await flushEffects();
    expect(target.textContent).toContain("opsi");
    expect(emptyPlaceholder(target)).toBeNull();
  });
});

describe("TestConfigNavMultilineName", () => {
  it("shows the lines of a nav name and of a card name one under the other", async () => {
    const target = await mountNav();
    deliverMultilineNav();
    await flushEffects();

    // The nav name is the label of the accordion trigger, one row per line
    const trigger = target.querySelector<HTMLElement>('[data-slot="accordion-trigger"]')!;
    expect(labelLines(trigger)).toEqual(["Main", "nav"]);

    // The cards are the content of the accordion, shown once its nav opens
    trigger.click();
    await flushEffects();
    const card = target.querySelector<HTMLElement>('[data-slot="accordion-content"] [data-slot="button"]')!;
    expect(labelLines(card)).toEqual(["Task", "one"]);

    // ... each line keeps its own row, so nothing is joined into one
    expect(target.textContent).not.toContain("Main nav");
    expect(target.textContent).not.toContain("Task one");
  });
});

/**
 * The navigation hides a card whose settings are all behind the advanced toggle
 * (viewCardAdvanced()). The static `advanced` mark of the generated index is
 * the fallback; the live snapshot of the displayed nav decides once it is here.
 */
function deliverFoldNav() {
  FakeWebSocket.last!.serverMessage(
    JSON.stringify({
      t: "ConfigNav",
      o: "full",
      v: {
        main: {
          _info: { i18n: "main" },
          "card-Plain": { i18n: "Plain" },
          "card-Adv": { i18n: "Advanced", advanced: true },
        },
      },
    }),
  );
}

/** A ConfigArg snapshot: the cards of one nav, named by `_info.nav` */
function deliverArgs(nav: string, cards: Record<string, unknown>) {
  FakeWebSocket.last!.serverMessage(JSON.stringify({ t: "ConfigArg", o: "full", v: { _info: { nav }, ...cards } }));
}

/**
 * A card whose only row is a level 1 advanced row: folded while the row is at
 * its default, back on screen once its value differs from the default.
 */
function foldCard(value: boolean) {
  return {
    _info: { group: "Fold", arg: "_info", card: "card-Adv" },
    Fold: {
      Row: { task: "T", group: "Fold", arg: "Row", dt: "checkbox", value, default: false, advanced: 1 },
    },
  };
}

/** The text a reader sees: the measuring layer of SafeBold is aria-hidden */
function visibleText(element: HTMLElement): string {
  const clone = element.cloneNode(true) as HTMLElement;
  for (const hidden of clone.querySelectorAll('[aria-hidden="true"]')) {
    hidden.remove();
  }
  return clone.textContent?.trim() ?? "";
}

/** The card rows of the navigation, found by the label of their button */
function navCard(target: HTMLElement, name: string): HTMLButtonElement | undefined {
  return [...target.querySelectorAll<HTMLButtonElement>("button")].find((button) => {
    const label = button.querySelector<HTMLElement>('[data-slot="sidebar-label"]');
    return label ? visibleText(label) === name : false;
  });
}

describe("TestConfigNavAdvancedFold", () => {
  it("hides the row of a card whose settings are all advanced", async () => {
    const target = await mountNav();
    deliverFoldNav();
    ui.setNav("main", "card-Plain");
    await flushEffects();

    expect(navCard(target, "Plain")).toBeDefined();
    expect(navCard(target, "Advanced")).toBeUndefined();
  });

  it("reveals the card on the live snapshot of the displayed nav", async () => {
    const target = await mountNav();
    deliverFoldNav();
    ui.setNav("main", "card-Plain");
    await flushEffects();
    expect(navCard(target, "Advanced")).toBeUndefined();

    // the level 1 row is changed away from its default: the card is no longer
    // folded and its row comes back, carrying the cog of a card whose settings
    // are all behind the toggle
    deliverArgs("main", { "card-Adv": foldCard(true) });
    await flushEffects();

    const row = navCard(target, "Advanced");
    expect(row).toBeDefined();
    expect(row!.querySelector('[data-slot="nav-advanced-cog"]')).not.toBeNull();
    // the cog alone marks the card, the label keeps its normal style
    expect(row!.className).toContain("text-foreground/80");
    expect(row!.className).not.toContain("text-muted-foreground/70");

    // the card of plain settings keeps its row and carries no cog
    const plain = navCard(target, "Plain");
    expect(plain!.querySelector('[data-slot="nav-advanced-cog"]')).toBeNull();
  });

  it("ignores the snapshot of another nav", async () => {
    const target = await mountNav();
    deliverFoldNav();
    ui.setNav("main", "card-Plain");
    await flushEffects();

    // a snapshot of another nav carries a card of the same key: it may not
    // drive the fold state of this nav
    deliverArgs("other", { "card-Adv": foldCard(true) });
    await flushEffects();

    expect(navCard(target, "Advanced")).toBeUndefined();
  });

  it("keeps the row of the selected card while it is folded", async () => {
    const target = await mountNav();
    deliverFoldNav();
    ui.setNav("main", "card-Adv");
    await flushEffects();

    const row = navCard(target, "Advanced");
    expect(row).toBeDefined();
    // the folded card keeps its cog as the mark of the card
    expect(row!.querySelector('[data-slot="nav-advanced-cog"]')).not.toBeNull();
  });

  it("auto-selects the first card that is not folded", async () => {
    const onCardClick = vi.fn();
    const target = await mountNav({ onCardClick });
    // the folded card is listed first: opening the nav selects the plain card
    FakeWebSocket.last!.serverMessage(
      JSON.stringify({
        t: "ConfigNav",
        o: "full",
        v: {
          main: {
            _info: { i18n: "main" },
            "card-Adv": { i18n: "Advanced", advanced: true },
            "card-Plain": { i18n: "Plain" },
          },
        },
      }),
    );
    await flushEffects();
    ui.opened_nav = "main";
    await flushEffects();

    expect(onCardClick).toHaveBeenCalledWith("main", "card-Plain");
  });
});

/**
 * The overview row carries the entry of the task list page: an icon button at
 * its right end. It is a sibling of the row button, so a click on the icon
 * opens the task list instead of the overview, and it fills with the theme
 * color while the task list page is the current one.
 */
function tasksEntry(target: HTMLElement): HTMLButtonElement {
  return target.querySelector<HTMLButtonElement>('[data-slot="taskqueue-entry"]')!;
}

/** The underline indicator below the entry icon */
function tasksEntryIndicator(target: HTMLElement): HTMLElement {
  return tasksEntry(target).querySelector<HTMLElement>('[data-slot="sidebar-icon-button-indicator"]')!;
}

/** The overview row button: the row that carries the select indicator */
function overviewRow(target: HTMLElement): HTMLButtonElement {
  const row = Array.from(target.querySelectorAll<HTMLButtonElement>("button")).find((button) =>
    button.querySelector(':scope > div[aria-hidden="true"]'),
  );
  return row!;
}

/** Mounts the shell fixture, which renders the header the nav declares */
async function mountHeaderNav(): Promise<HTMLElement> {
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(mount(ConfigNavHeaderFixture, { target }));
  await flushEffects();
  FakeWebSocket.last!.serverOpen();
  await flushEffects();
  return target;
}

describe("TestConfigNavTaskQueueEntry", () => {
  it("renders the entry icon at the right end of the overview row", async () => {
    const target = await mountNav();

    const entry = tasksEntry(target);
    expect(entry).not.toBeNull();
    expect(entry.getAttribute("aria-label")).toBe(t.TaskQueue.Title());
    expect(entry.getAttribute("title")).toBe(t.TaskQueue.Title());
    expect(entry.querySelector("svg.lucide-calendar")).not.toBeNull();
    // muted while another page is current: no theme fill, no underline, no aria-current
    expect(entry.className).not.toContain("bg-primary");
    expect(tasksEntryIndicator(target).className).toContain("bg-transparent");
    // the indicator is the thick rounded bar of the overview row, and the
    // button is as tall as a sidebar row so the whole line answers clicks
    expect(tasksEntryIndicator(target).className).toContain("h-1");
    expect(tasksEntryIndicator(target).className).toContain("rounded-full");
    expect(entry.className).toContain("min-h-8");
    expect(entry.getAttribute("aria-current")).toBeNull();
    // the entry sits beside the row instead of floating over it: the two
    // hit boxes share the width of the line and never overlap
    const row = overviewRow(target);
    expect(entry.parentElement).toBe(row.parentElement);
    expect(row.parentElement!.className).toContain("flex");
    expect(row.className).toContain("flex-1");
    expect(entry.className).not.toContain("absolute");
  });

  it("opens the task list from the icon without firing the overview row", async () => {
    const onTaskQueueClick = vi.fn();
    const onOverviewClick = vi.fn();
    const target = await mountNav({ onTaskQueueClick, onOverviewClick });

    tasksEntry(target).click();
    expect(onTaskQueueClick).toHaveBeenCalledTimes(1);
    expect(onOverviewClick).not.toHaveBeenCalled();

    overviewRow(target).click();
    expect(onOverviewClick).toHaveBeenCalledTimes(1);
  });

  it("marks the entry with a theme underline on the task list page", async () => {
    const target = await mountNav();
    // overview is the current page: the row is bold theme text
    expect(overviewRow(target).className).toContain("font-semibold");

    ui.setTaskQueue();
    await flushEffects();

    const entry = tasksEntry(target);
    expect(entry.className).toContain("text-primary");
    expect(entry.getAttribute("aria-current")).toBe("page");
    // the entry is not filled: the underline below the icon marks the page
    expect(tasksEntryIndicator(target).className).toContain("bg-primary");
    // the overview row is no longer the current row
    expect(overviewRow(target).className).toContain("font-medium");
    expect(overviewRow(target).className).not.toContain("font-semibold");
    // its indicator is transparent
    const indicator = overviewRow(target).querySelector<HTMLElement>('div[aria-hidden="true"]')!;
    expect(indicator.className).toContain("bg-transparent");
  });

  it("shows the task list title in the header on the task list page", async () => {
    const target = await mountHeaderNav();
    const header = target.querySelector<HTMLElement>('[data-slot="header"]')!;
    expect(header.textContent?.trim()).toBe(t.Overview.OverviewTitle());

    ui.setTaskQueue();
    await flushEffects();
    expect(header.textContent?.trim()).toBe(t.TaskQueue.Title());
  });
});
