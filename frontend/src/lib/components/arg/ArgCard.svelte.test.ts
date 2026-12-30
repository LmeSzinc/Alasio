/**
 * Tests for the dashboard groups of ArgCard.svelte.
 *
 * A dashboard group is one summary row: the value line of its datatype, the pair
 * summary of a Planner below it and the edit button right of the value. Every
 * editable arg of the group (the Value and Total of a record, the pairs of a
 * Planner, the settings of the group) lives in the dialog of that button, not in
 * extra rows of the card.
 *
 * A normal group keeps showing its rows in the card, where an arg marked as an
 * advanced setting stays hidden until the toggle of the card header is opened.
 * An advanced arg whose value differs from the default stays visible even with
 * the toggle closed, so a change the user made does not hide behind it.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { t } from "$lib/i18n";
import { flushEffects } from "$lib/test-utils/flush-effects";
import ArgCard from "./ArgCard.svelte";
import type { ArgData, CardData } from "./utils.svelte";
import { formatToLocal, tzOffset } from "../arginput/dateutils.svelte";

// The card dialog renders arg inputs, and bits-ui observes its floating layers
vi.mock("svelte-sonner", () => ({
  toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() },
}));

/** jsdom has no ResizeObserver; the dialog only needs one that exists */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function arg(group: string, argName: string, dt: string, value: any, extra: Partial<ArgData> = {}): ArgData {
  return { task: "Dashboard", group, arg: argName, dt, value, ...extra };
}

function makeCard(valueArg = "GreenValue", totalArg = "GreenTotal", pair = true): CardData {
  const pairArgs: Record<string, ArgData> = pair
    ? {
        [valueArg]: arg("Planner", valueArg, "input-int", 8, { ge: 0 }),
        [totalArg]: arg("Planner", totalArg, "input-int", 10, { ge: 0 }),
      }
    : {};
  return {
    _info: { group: "Card", arg: "_info", card: "card-Dashboard-Research", name: "Card" },
    Planner: {
      _info: {
        task: "Dashboard",
        group: "Planner",
        arg: "_info",
        dt: "dashboard-planner",
        dashboard: "Planner",
        name: "Planner",
        value: "",
      },
      Progress: arg("Planner", "Progress", "input-int", 80),
      Eta: arg("Planner", "Eta", "input", "5d"),
      ...pairArgs,
      Custom: arg("Planner", "Custom", "input", "hidden"),
      Time: arg("Planner", "Time", "datetime", "2026-10-26T00:00:00Z"),
    },
  } as unknown as CardData;
}

function makeAmountCard(): CardData {
  return {
    _info: { group: "Card", arg: "_info", card: "card-Main-Emotion", name: "Emotion" },
    Emotion1: {
      _info: {
        task: "Main",
        group: "Emotion1",
        arg: "_info",
        dt: "dashboard-amount",
        dashboard: "Amount",
        name: "Emotion1",
        value: "",
      },
      Time: arg("Emotion1", "Time", "datetime", "2026-11-26T08:00:00Z"),
      Value: arg("Emotion1", "Value", "input-int", 119, { ge: 0, le: 150 }),
      Control: arg("Emotion1", "Control", "select", "prevent_yellow_face", {
        option: ["keep_exp_bonus", "prevent_green_face", "prevent_yellow_face", "prevent_red_face"],
      }),
      Oath: arg("Emotion1", "Oath", "checkbox", false),
    },
  } as unknown as CardData;
}

/**
 * A card of the plain settings page: a scheduler, one group of ordinary rows
 * and one group whose only row is an advanced setting. The advanced rows carry
 * a level: 2 waits for the toggle, 1 also shows a value changed from the default
 */
function makeAdvancedCard(): CardData {
  return {
    _info: { group: "Card", arg: "_info", card: "card-Main-Main", name: "Card" },
    Scheduler: {
      Enable: arg("Main", "Enable", "enable", true, { name: "Scheduler" }),
      NextRun: arg("Main", "NextRun", "input", "2026-11-26 08:00:00", { name: "Next Run" }),
      // Level 2: only the toggle reveals it, a changed value is not enough
      Server: arg("Main", "Server", "select", "cn", { name: "Server", option: ["cn", "en"], advanced: 2 }),
    },
    Settings: {
      EnableTask: arg("Main", "EnableTask", "checkbox", true, { name: "Enable Task" }),
      // A plain row whose help stays folded behind the question mark
      Mode: arg("Main", "Mode", "select", "normal", {
        name: "Mode",
        option: ["normal", "hard"],
        fold_help: true,
        help: "Folded help of a plain row",
      }),
      // Level 1: also on screen while its value differs from the default
      AmbushEvade: arg("Main", "AmbushEvade", "checkbox", true, { name: "Ambush Evade", advanced: 1 }),
    },
    Tuning: {
      // A level 1 row with a folded help of its own: the toggle opens both
      Threshold: arg("Main", "Threshold", "input-int", 3, {
        name: "Threshold",
        advanced: 1,
        fold_help: true,
        help: "Folded help of an advanced row",
      }),
    },
  } as unknown as CardData;
}

/**
 * The advanced card with the defaults the backend sends: every level 1 row
 * starts at its own default, so only the toggle decides what is on screen.
 * A level 2 row carries no default, the backend does not send one.
 */
function makeAdvancedCardWithDefaults(): CardData {
  const card = makeAdvancedCard();
  card.Settings.AmbushEvade.default = true;
  card.Tuning.Threshold.default = 3;
  return card;
}

let mounted: any[] = [];

async function settle() {
  for (let i = 0; i < 2; i++) {
    await flushEffects();
    await new Promise((resolve) => requestAnimationFrame(resolve));
  }
  await flushEffects();
}

async function mountCardState(
  card: CardData,
  handleMultiEdit?: (events: any[]) => void,
  parent: HTMLElement = document.body,
) {
  const data = $state(card);
  const target = document.createElement("div");
  parent.appendChild(target);
  mounted.push(
    mount(ArgCard, {
      target,
      props: { cardData: data, parentWidth: 800, handleEdit: () => {}, handleReset: () => {}, handleMultiEdit },
    }),
  );
  await settle();
  return { target, data };
}

async function mountCard(
  card: CardData,
  handleMultiEdit?: (events: any[]) => void,
  parent: HTMLElement = document.body,
) {
  const { target } = await mountCardState(card, handleMultiEdit, parent);
  return target;
}

function editButton(target: HTMLElement): HTMLButtonElement | null {
  return target.querySelector<HTMLButtonElement>(`button[aria-label="${t.Input.DashboardEdit()}"]`);
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[data-slot="dialog-content"]');
}

/** The advanced settings toggle of the card header */
function advancedToggle(target: HTMLElement): HTMLButtonElement | undefined {
  return [...target.querySelectorAll<HTMLButtonElement>("button")].find((button) =>
    button.textContent?.includes(t.Input.Advanced()),
  );
}

/** The wrapper of the toggle whose ::after draws the underline */
function underlineOf(button: HTMLButtonElement): HTMLElement {
  return button.querySelector("span")!;
}

/** The question mark that folds the help of a row */
function helpToggle(target: HTMLElement): HTMLButtonElement | undefined {
  return [...target.querySelectorAll<HTMLButtonElement>("button")].find(
    (button) => button.getAttribute("aria-label") === t.Input.ShowHelp(),
  );
}

/** The reset button of the card header, the other hover action beside the toggle */
function resetButton(target: HTMLElement): HTMLButtonElement {
  return [...target.querySelectorAll<HTMLButtonElement>("button")].find((button) =>
    button.textContent?.includes(t.Input.GroupResetTitle()),
  )!;
}

/** The arg of every row of the opened dialog, in order */
function dialogArgs(): string[] {
  return [...dialog()!.querySelectorAll<HTMLElement>('[data-slot="dashboard-edit-row"]')].map(
    (row) => row.dataset.arg ?? "",
  );
}

/**
 * A scroll port around the card, the way the config page wraps its cards.
 *
 * jsdom has no layout and no scrolling: the port keeps the offset written to it,
 * and the rect of an element is what a test makes of it (see rectTops).
 */
function scrollPort(scrollTop: number) {
  const port = document.createElement("div");
  port.style.overflowY = "auto";
  let offset = scrollTop;
  Object.defineProperty(port, "scrollTop", {
    configurable: true,
    get: () => offset,
    set: (value: number) => (offset = value),
  });
  document.body.appendChild(port);
  return {
    port,
    get offset() {
      return offset;
    },
  };
}

/** Report one rect per read, so a test says where an element travelled */
function rectTops(element: HTMLElement, tops: number[]) {
  let read = 0;
  Object.defineProperty(element, "getBoundingClientRect", {
    configurable: true,
    value: () =>
      ({
        top: tops[Math.min(read++, tops.length - 1)],
        bottom: 0,
        left: 0,
        right: 0,
        width: 0,
        height: 0,
        x: 0,
        y: 0,
      }) as DOMRect,
  });
}

async function openDialog(target: HTMLElement) {
  editButton(target)!.click();
  await settle();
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

describe("TestArgCardTitle", () => {
  it("renders a title of one line", async () => {
    const target = await mountCard(makeCard());
    const title = target.querySelector('[data-slot="card-title"]')!;

    expect([...title.querySelectorAll("p")].map((el) => el.textContent)).toEqual(["Card"]);
  });

  it("renders a name of multiple lines as one row per line", async () => {
    const card = makeCard();
    card._info.name = ["The card", "of the task"];
    const target = await mountCard(card);
    const title = target.querySelector('[data-slot="card-title"]')!;

    expect([...title.querySelectorAll("p")].map((el) => el.textContent)).toEqual(["The card", "of the task"]);
    expect(target.textContent).not.toContain("The card,of the task");
  });
});

describe("TestArgCardOverlay", () => {
  /**
   * The header is a size container (`container-type: inline-size`) for its own
   * container queries. On Chromium before 129 that also made the header the
   * containing block of absolutely positioned descendants, so the enable layer
   * nested in it was pushed down by the card's top padding. The layer has to
   * stay a child of the card root, where its `inset-0` means the card box.
   */
  it("keeps the enable layer out of the size container header", async () => {
    const target = await mountCard(makeAdvancedCard());
    const card = target.querySelector<HTMLElement>('[data-slot="card"]')!;
    const header = card.querySelector<HTMLElement>('[data-slot="card-header"]')!;
    const overlay = card.querySelector<HTMLElement>('[data-slot="card-overlay"]')!;

    expect(overlay.parentElement).toBe(card);
    expect(header.contains(overlay)).toBe(false);
    // the corner controls of the settings page live in that layer
    expect(overlay.textContent).toContain(t.Input.GroupResetTitle());
    expect(overlay.textContent).toContain(t.Input.Advanced());
  });
});

describe("TestArgCardPlannerPair", () => {
  it("renders a prefixed Value/Total pair under the progress line", async () => {
    const target = await mountCard(makeCard());

    expect(target.textContent).toContain("80.00%");
    expect(target.textContent).toContain(">5d");
    expect(target.textContent).toContain("8 / 10");
  });

  it("shows no pair line when no pair is defined", async () => {
    const target = await mountCard(makeCard("", "", false));

    expect(target.textContent).toContain("80.00%");
    expect(target.textContent).toContain(">5d");
    expect(target.textContent).not.toContain("8 / 10");
  });
});

describe("TestArgCardDashboardEdit", () => {
  it("offers the record editor of a dashboard group", async () => {
    const target = await mountCard(makeAmountCard());

    expect(editButton(target)).not.toBeNull();
  });

  it("puts the edit button right of the value, not in the title row", async () => {
    const target = await mountCard(makeAmountCard());
    const button = editButton(target)!;

    // The button shares the box of the value (the input side of the compact
    // dashboard row), so it reads as an action on the number
    const box = button.parentElement!;
    expect(box.textContent).toContain("119");
    expect(box.textContent).not.toContain("Emotion1");
    const value = box.firstElementChild!;
    expect(value.textContent).toContain("119");
    expect(value.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps every editable arg of the group out of the card", async () => {
    // The card is one summary row: a row per arg would duplicate the dialog,
    // and the dialog is the only place an edit is saved from
    const target = await mountCard(makeAmountCard());

    expect(target.textContent).toContain("119");
    expect(target.textContent).not.toContain("Emotion1.Control");
    expect(target.textContent).not.toContain("Emotion1.Oath");
    expect(target.querySelector('[data-slot="checkbox"]')).toBeNull();
    // Value and Time are not rows of the card either
    expect(target.querySelector('input[value="119"]')).toBeNull();
  });

  it("edits every editable arg of the group in its dialog", async () => {
    const target = await mountCard(makeAmountCard());
    await openDialog(target);

    expect(dialogArgs()).toEqual(["Value", "Control", "Oath", "Time"]);
  });

  it("offers the editor of a Planner, whose plan numbers are editable too", async () => {
    const target = await mountCard(makeCard());
    await openDialog(target);

    expect(dialogArgs()).toEqual(["Progress", "Eta", "GreenValue", "GreenTotal", "Custom", "Time"]);
  });

  it("offers no editor when every row of the group is read-only", async () => {
    // A group of computed columns only: no record arg, and no editable row
    const card = {
      _info: { group: "Card", arg: "_info", card: "card-Dashboard-DynamicTotal", name: "Card" },
      DynamicTotal: {
        _info: {
          task: "Dashboard",
          group: "DynamicTotal",
          arg: "_info",
          dt: "dashboard-dynamic-total",
          dashboard: "DynamicTotal",
          name: "DynamicTotal",
          value: "",
        },
        Total: arg("DynamicTotal", "Total", "static", 40000),
        Time: arg("DynamicTotal", "Time", "datetime", "2026-11-26T08:00:00Z"),
      },
    } as unknown as CardData;

    const target = await mountCard(card);

    expect(editButton(target)).toBeNull();
  });
});

describe("TestArgCardDashboardExpand", () => {
  /** The emotion card of a dashboard group that expands its args into the card */
  function makeExpandCard(): CardData {
    const card = makeAmountCard();
    card.Emotion1._info.dashboard_expand = true;
    return card;
  }

  it("expands the settings of the group as rows below its summary row", async () => {
    const target = await mountCard(makeExpandCard());

    // the summary row stays: the value line and its edit action are still there
    expect(target.textContent).toContain("119");
    expect(editButton(target)).not.toBeNull();
    // the settings of the group are rows of the card of their own
    expect(target.textContent).toContain("Emotion1.Control");
    expect(target.textContent).toContain("Emotion1.Oath");
    expect(target.querySelector('[data-slot="checkbox"]')).not.toBeNull();
  });

  it("shows the record value and time once, in the summary row and the dialog", async () => {
    const target = await mountCard(makeExpandCard());

    // the value is the dashboard display of the summary row, not a row as well
    expect(target.textContent).toContain("119");
    expect(target.textContent).not.toContain("Emotion1.Value");
    const inputs = [...target.querySelectorAll<HTMLInputElement>("input")];
    expect(inputs.some((input) => input.value === "119")).toBe(false);
    expect(target.textContent).not.toContain("Emotion1.Time");
    await openDialog(target);
    expect(dialogArgs()).toEqual(["Value", "Control", "Oath", "Time"]);
  });

  it("keeps the advanced rows of an expanded group behind the toggle", async () => {
    const card = makeExpandCard();
    card.Emotion1.Oath.advanced = 2;
    const target = await mountCard(card);

    expect(advancedToggle(target)).not.toBeUndefined();
    expect(target.textContent).toContain("Emotion1.Control");
    expect(target.textContent).not.toContain("Emotion1.Oath");

    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Emotion1.Oath");
  });
});

describe("TestArgCardAdvanced", () => {
  it("keeps the advanced rows out of the card until the toggle is opened", async () => {
    const target = await mountCard(makeAdvancedCard());

    expect(target.textContent).toContain("Enable Task");
    expect(target.textContent).not.toContain("Ambush Evade");
    expect(target.textContent).not.toContain("Threshold");
    // scheduler args are hidden by the same toggle
    expect(target.textContent).not.toContain("Server");
  });

  it("reveals them on a click, each with a pill of its own", async () => {
    const target = await mountCard(makeAdvancedCard());
    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Ambush Evade");
    expect(target.textContent).toContain("Threshold");
    expect(target.textContent).toContain("Server");
    const badges = [...target.querySelectorAll('[data-slot="badge"]')];
    expect(badges.map((badge) => badge.textContent?.trim())).toEqual([
      t.Input.Advanced(),
      t.Input.Advanced(),
      t.Input.Advanced(),
    ]);
  });

  it("hides them again on a second click", async () => {
    const target = await mountCard(makeAdvancedCard());
    advancedToggle(target)!.click();
    await settle();
    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Enable Task");
    expect(target.textContent).not.toContain("Ambush Evade");
    expect(target.querySelector('[data-slot="badge"]')).toBeNull();
  });

  it("keeps a changed advanced row on screen while the toggle is closed", async () => {
    const card = makeAdvancedCardWithDefaults();
    card.Settings.AmbushEvade.value = false;

    const target = await mountCard(card);

    expect(target.textContent).toContain("Ambush Evade");
    // the unchanged advanced rows stay behind the toggle
    expect(target.textContent).not.toContain("Threshold");
    expect(target.textContent).not.toContain("Server");
    const badges = [...target.querySelectorAll('[data-slot="badge"]')];
    expect(badges.map((badge) => badge.textContent?.trim())).toEqual([t.Input.Advanced()]);
  });

  it("reveals a changed advanced row at once and hides it again at the default", async () => {
    const { target, data } = await mountCardState(makeAdvancedCardWithDefaults());
    expect(target.textContent).not.toContain("Ambush Evade");

    data.Settings.AmbushEvade.value = false;
    await settle();
    expect(target.textContent).toContain("Ambush Evade");

    data.Settings.AmbushEvade.value = true;
    await settle();
    expect(target.textContent).not.toContain("Ambush Evade");
  });

  it("keeps a changed row after the toggle is closed again", async () => {
    const card = makeAdvancedCardWithDefaults();
    card.Settings.AmbushEvade.value = false;
    const target = await mountCard(card);

    advancedToggle(target)!.click();
    await settle();
    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Ambush Evade");
    expect(target.textContent).not.toContain("Threshold");
  });

  it("reveals a changed scheduler arg and the group of a changed advanced row", async () => {
    const { target, data } = await mountCardState(makeAdvancedCardWithDefaults());
    expect(target.querySelectorAll("hr")).toHaveLength(1);

    data.Tuning.Threshold.value = 4;
    await settle();

    // the group of the only changed row brings its separator back
    expect(target.textContent).toContain("Threshold");
    expect(target.querySelectorAll("hr")).toHaveLength(2);
  });

  it("keeps a level 2 row behind the toggle even when its value is changed", async () => {
    const { target, data } = await mountCardState(makeAdvancedCardWithDefaults());

    data.Scheduler.Server.value = "en";
    await settle();

    expect(target.textContent).not.toContain("Server");
    advancedToggle(target)!.click();
    await settle();
    expect(target.textContent).toContain("Server");
  });

  it("marks the toggle as open with blue text and an underline under the icon", async () => {
    const target = await mountCard(makeAdvancedCard());
    const closed = advancedToggle(target)!;
    // outside a card hover the toggle is transparent and out of the way
    expect(closed.classList.contains("opacity-0")).toBe(true);
    expect(closed.classList.contains("pointer-events-none")).toBe(true);
    expect(underlineOf(closed).classList.contains("after:opacity-100")).toBe(false);

    closed.click();
    await settle();

    const opened = advancedToggle(target)!;
    expect(opened.getAttribute("aria-pressed")).toBe("true");
    expect(opened.classList.contains("text-blue")).toBe(true);
    // the fill belongs to the Enable badge, the toggle never competes with it
    expect(opened.classList.contains("bg-primary-static")).toBe(false);
    expect(opened.classList.contains("rounded-full")).toBe(false);
    expect(opened.classList.contains("opacity-100")).toBe(true);
    expect(opened.classList.contains("opacity-0")).toBe(false);
    expect(opened.classList.contains("pointer-events-none")).toBe(false);
    // the rule is drawn by the wrapper of icon and label, so it runs under both
    expect(underlineOf(opened).classList.contains("after:opacity-100")).toBe(true);
  });

  it("shifts the header icons down, off the line box centre", async () => {
    // the label ink of a 14px text sits below the line box centre, so an icon
    // centred on that box reads as too high next to it
    const target = await mountCard(makeAdvancedCard());
    const reset = resetButton(target);

    expect(reset.querySelector("svg")!.classList.contains("translate-y-px")).toBe(true);
    expect(advancedToggle(target)!.querySelector("svg")!.classList.contains("translate-y-px")).toBe(true);
  });

  it("keeps the label of the advanced pill next to the cog it belongs to", async () => {
    const target = await mountCard(makeAdvancedCard());
    advancedToggle(target)!.click();
    await settle();

    for (const badge of target.querySelectorAll('[data-slot="badge"]')) {
      expect(badge.querySelector("svg")).not.toBeNull();
      expect(badge.textContent?.trim()).toBe(t.Input.Advanced());
      expect(badge.classList.contains("text-blue")).toBe(true);
    }
  });

  it("keeps the open label responsive to hover", async () => {
    const target = await mountCard(makeAdvancedCard());
    const closed = advancedToggle(target)!;
    // the closed toggle answers the pointer in the tone it opens in
    expect(closed.classList.contains("hover:text-blue")).toBe(true);
    expect(closed.classList.contains("hover:text-foreground")).toBe(false);

    closed.click();
    await settle();

    // an open toggle must still answer the pointer: the ghost variant would
    // either repaint the label as foreground text or leave it inert
    const opened = advancedToggle(target)!;
    expect(opened.classList.contains("hover:text-blue/80")).toBe(true);
    expect(opened.classList.contains("hover:text-blue")).toBe(false);
    expect(opened.classList.contains("hover:text-foreground")).toBe(false);
    expect(opened.classList.contains("text-blue")).toBe(true);
  });

  it("gives the reset button the same rule, revealed on its own hover", async () => {
    const target = await mountCard(makeAdvancedCard());
    const reset = resetButton(target);
    const rule = underlineOf(reset);

    // the rule wraps icon and label, so it can run under both
    expect(rule.querySelector("svg")).not.toBeNull();
    expect(rule.classList.contains("after:absolute")).toBe(true);
    // hidden until the button itself is hovered, not when the card is
    expect(rule.classList.contains("after:opacity-0")).toBe(true);
    expect(rule.classList.contains("group-hover/button:after:opacity-100")).toBe(true);
    expect(rule.classList.contains("after:opacity-100")).toBe(false);
    // the reset keeps the foreground hover, the blue tone belongs to the toggle
    expect(reset.classList.contains("hover:text-foreground")).toBe(true);
    expect(reset.classList.contains("hover:text-blue")).toBe(false);
  });

  it("keeps the two hover buttons close, and their distance to the badge", async () => {
    const target = await mountCard(makeAdvancedCard());
    const toggle = advancedToggle(target)!;

    // Nothing sits between the two hover buttons, so only their own paddings
    // separate them: the narrower padding of the pair is what closes the gap.
    const pair = toggle.parentElement!;
    expect(pair.classList.contains("gap-x-1")).toBe(false);
    expect(pair.classList.contains("gap-x-0")).toBe(false);
    for (const button of [toggle, resetButton(target)]) {
      expect(button.classList.contains("px-1.5")).toBe(true);
      // the shadcn default of this size, which would widen the gap again
      expect(button.classList.contains("px-2.5")).toBe(false);
    }

    // The row gives that padding back on its other side, so the rightmost label
    // keeps the distance it had to the Enable badge.
    expect(pair.parentElement!.classList.contains("gap-x-2")).toBe(true);
  });

  it("keeps the other header buttons of the card on hover", async () => {
    const target = await mountCard(makeAdvancedCard());
    advancedToggle(target)!.click();
    await settle();

    // reset shares the header row but stays a hover action of its own
    const reset = resetButton(target);
    expect(reset.classList.contains("opacity-0")).toBe(true);
    expect(reset.classList.contains("group-hover/card:opacity-100")).toBe(true);
  });

  it("draws both header buttons with the same behaviour", async () => {
    const target = await mountCard(makeAdvancedCard());

    // one rule for the two of them: same wrapper, same hover reveal
    const rule = underlineOf(resetButton(target));
    const toggleRule = underlineOf(advancedToggle(target)!);
    expect([...rule.classList].sort()).toEqual([...toggleRule.classList].sort());

    // only the toggle carries a state of its own
    expect(resetButton(target).hasAttribute("aria-pressed")).toBe(false);
    expect(advancedToggle(target)!.getAttribute("aria-pressed")).toBe("false");
  });

  it("keeps the question mark of a folded help while the advanced settings are open", async () => {
    const target = await mountCard(makeAdvancedCard());
    const help = "Folded help of a plain row";

    // folded by default: only the question mark is on screen
    expect(target.textContent).not.toContain(help);
    expect(helpToggle(target)).not.toBeUndefined();

    advancedToggle(target)!.click();
    await settle();

    // opening the advanced settings expands the help …
    expect(target.textContent).toContain(help);
    // … and the question mark stays, so the row can be folded again
    expect(helpToggle(target)).not.toBeUndefined();
    helpToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Enable Task");
    expect(target.textContent).not.toContain(help);
  });

  it("opens the folded help of an advanced row together with the row", async () => {
    const target = await mountCard(makeAdvancedCard());
    const help = "Folded help of an advanced row";

    // one question mark belongs to the plain row, the second one is behind the
    // toggle and can not be seen yet
    expect(target.querySelectorAll(`button[aria-label="${t.Input.ShowHelp()}"]`)).toHaveLength(1);
    expect(target.textContent).not.toContain(help);

    advancedToggle(target)!.click();
    await settle();

    // the row and its revealed help arrive in the same pass
    expect(target.textContent).toContain("Threshold");
    expect(target.textContent).toContain(help);
    expect(target.querySelectorAll(`button[aria-label="${t.Input.ShowHelp()}"]`)).toHaveLength(2);
  });

  it("folds the help back when the advanced settings close", async () => {
    const target = await mountCard(makeAdvancedCard());
    advancedToggle(target)!.click();
    await settle();
    expect(target.textContent).toContain("Folded help of a plain row");

    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).not.toContain("Folded help of a plain row");
    expect(helpToggle(target)).not.toBeUndefined();
  });

  it("keeps the separator of a group of advanced rows only out of sight", async () => {
    const target = await mountCard(makeAdvancedCard());
    expect(target.querySelectorAll("hr")).toHaveLength(1);

    advancedToggle(target)!.click();
    await settle();

    expect(target.querySelectorAll("hr")).toHaveLength(2);
  });

  it("offers no toggle on a card without an advanced arg", async () => {
    const planner = await mountCard(makeCard());
    expect(advancedToggle(planner)).toBeUndefined();

    // a dashboard group edits its args in a dialog, the card holds no row of its own
    const amount = await mountCard(makeAmountCard());
    expect(advancedToggle(amount)).toBeUndefined();
  });
});

/**
 * Both toggles pin the page while they open or close what they hold: an update
 * that lands while the list is scrolled must not move the control under the
 * pointer, and the rows it reveals grow downward from there.
 */
describe("TestArgCardScrollAnchor", () => {
  it("scrolls the page with the advanced toggle when the update moves it", async () => {
    // jsdom does not lay the card out, so the test says what the toggle reads:
    // 20px lower after the click, the way rows landing above it would move it
    const page = scrollPort(1200);
    const target = await mountCard(makeAdvancedCard(), undefined, page.port);
    const toggle = advancedToggle(target)!;
    rectTops(toggle, [40, 60]);

    toggle.click();
    await settle();

    expect(page.offset).toBe(1220);
  });

  it("keeps the page still when the toggle folds the card into its bar", async () => {
    // Closing a card of advanced rows only replaces the whole card, its toggle
    // included, with the folded bar: the detached toggle reports a rect of
    // zeros, which must not pull the page up to where the card started
    const page = scrollPort(1200);
    const target = document.createElement("div");
    page.port.appendChild(target);
    const data = $state(makeFullAdvancedCard());
    mounted.push(
      mount(ArgCard, {
        target,
        props: {
          cardData: data,
          parentWidth: 800,
          handleEdit: () => {},
          handleReset: () => {},
        },
      }),
    );
    await settle();
    target.querySelector<HTMLButtonElement>('[data-slot="advanced-card-bar"]')!.click();
    await settle();
    const toggle = advancedToggle(target)!;
    rectTops(toggle, [640, 0]);

    toggle.click();
    await settle();

    expect(target.querySelector('[data-slot="advanced-card-bar"]')).not.toBeNull();
    expect(page.offset).toBe(1200);
  });

  it("scrolls the page with the question mark when the help opens", async () => {
    const page = scrollPort(1200);
    const target = await mountCard(makeAdvancedCard(), undefined, page.port);
    const toggle = helpToggle(target)!;
    rectTops(toggle, [40, 60]);

    toggle.click();
    await settle();

    expect(page.offset).toBe(1220);
  });
});

/**
 * A card with a plain group and a group whose rows carry the level of the
 * group: `advanced:` on a group is a shorthand the backend expands onto its
 * rows. Level 2 rows wait for the toggle, a level 1 row shows while it differs
 * from the default (LogLevel is changed from its default info).
 */
function makeGroupCard(): CardData {
  return {
    _info: { group: "GroupAdvanced", arg: "_info", card: "card-Main-GroupAdvanced", name: "Group Advanced" },
    Plain: {
      Mode: arg("Plain", "Mode", "checkbox", false, { name: "Plain row" }),
    },
    LevelTwo: {
      AmbushEvade: arg("LevelTwo", "AmbushEvade", "checkbox", true, { name: "Ambush Evade", advanced: 2 }),
      AutoSearch: arg("LevelTwo", "AutoSearch", "checkbox", false, { name: "AutoSearch", advanced: 2 }),
    },
    LevelOne: {
      LogLevel: arg("LevelOne", "LogLevel", "select", "debug", {
        name: "LogLevel",
        option: ["debug", "info"],
        default: "info",
        advanced: 1,
      }),
      DumpFrames: arg("LevelOne", "DumpFrames", "checkbox", false, {
        name: "DumpFrames",
        default: false,
        advanced: 1,
      }),
      DeepRow: arg("LevelOne", "DeepRow", "input-int", 3, { name: "DeepRow", advanced: 2 }),
    },
  } as unknown as CardData;
}

/** A card of a plain group and a dashboard group whose summary row carries level 2 */
function makeDashboardGroupCard(): CardData {
  return {
    _info: { group: "GroupAdvanced", arg: "_info", card: "card-Main-GroupAdvanced", name: "Group Advanced" },
    Plain: {
      Mode: arg("Plain", "Mode", "checkbox", false, { name: "Plain row" }),
    },
    DashboardAdv: {
      _info: arg("DashboardAdv", "_info", "dashboard-amount", "", {
        group: "DashboardAdv",
        arg: "_info",
        dashboard: "Amount",
        name: "Dashboard Adv",
        value: "",
        advanced: 2,
      }),
      Time: arg("DashboardAdv", "Time", "datetime", "2026-11-26T08:00:00Z"),
      Value: arg("DashboardAdv", "Value", "input-int", 119, { ge: 0, advanced: 2 }),
    },
  } as unknown as CardData;
}

/** A card whose every row is advanced, so it folds into the bar */
function makeFullAdvancedCard(): CardData {
  return {
    _info: { group: "FullAdvanced", arg: "_info", card: "card-Main-FullAdvanced", name: "Full Advanced" },
    WorkerGroup: {
      MaxThreads: arg("WorkerGroup", "MaxThreads", "input-int", 4, { name: "MaxThreads", advanced: 2 }),
    },
    CacheGroup: {
      CleanOnStart: arg("CacheGroup", "CleanOnStart", "checkbox", false, {
        name: "CleanOnStart",
        default: false,
        advanced: 1,
      }),
    },
  } as unknown as CardData;
}

async function mountFullCard(card: CardData, extra: Record<string, any> = {}) {
  const data = $state(card);
  const target = document.createElement("div");
  document.body.appendChild(target);
  mounted.push(
    mount(ArgCard, {
      target,
      props: { cardData: data, parentWidth: 800, handleEdit: () => {}, handleReset: () => {}, ...extra },
    }),
  );
  await settle();
  return { target, data };
}

describe("TestArgCardGroupAdvanced", () => {
  it("keeps the rows a group marked level 2 out of the card, with the separator of its block", async () => {
    const target = await mountCard(makeGroupCard());

    expect(target.textContent).toContain("Plain row");
    expect(target.textContent).not.toContain("Ambush Evade");
    expect(target.textContent).not.toContain("AutoSearch");
    // Plain and the level 1 group with its changed row have a separator each
    expect(target.querySelectorAll("hr")).toHaveLength(2);
  });

  it("shows the changed level 1 row and hides the one at its default", async () => {
    const target = await mountCard(makeGroupCard());

    expect(target.textContent).toContain("LogLevel");
    expect(target.textContent).not.toContain("DumpFrames");
    expect(target.textContent).not.toContain("DeepRow");
  });

  it("hides the level 1 row again when it is back at the default", async () => {
    const { target, data } = await mountCardState(makeGroupCard());
    expect(target.textContent).toContain("LogLevel");
    expect(target.querySelectorAll("hr")).toHaveLength(2);

    data.LevelOne.LogLevel.value = "info";
    await settle();

    expect(target.textContent).not.toContain("LogLevel");
    expect(target.textContent).not.toContain("DumpFrames");
    expect(target.querySelectorAll("hr")).toHaveLength(1);
  });

  it("keeps a level 2 row hidden while it is changed", async () => {
    const card = makeGroupCard();
    card.LevelTwo.AmbushEvade.default = true;
    card.LevelTwo.AmbushEvade.value = false;
    const target = await mountCard(card);

    expect(target.textContent).not.toContain("Ambush Evade");
  });

  it("shows every row with the pill of its own level once the toggle is opened", async () => {
    const target = await mountCard(makeGroupCard());
    advancedToggle(target)!.click();
    await settle();

    expect(target.textContent).toContain("Ambush Evade");
    expect(target.textContent).toContain("AutoSearch");
    expect(target.textContent).toContain("DumpFrames");
    expect(target.textContent).toContain("DeepRow");
    expect(target.querySelectorAll("hr")).toHaveLength(3);
    // the five advanced rows carry a pill each, the plain row carries none
    const badges = [...target.querySelectorAll('[data-slot="badge"]')];
    expect(badges).toHaveLength(5);
    expect(badges.every((badge) => badge.textContent?.trim() === t.Input.Advanced())).toBe(true);
  });

  it("hides the summary row of a dashboard group behind the level of the group", async () => {
    const target = await mountCard(makeDashboardGroupCard());

    expect(editButton(target)).toBeNull();
    expect(target.querySelectorAll("hr")).toHaveLength(1);
    expect(target.querySelector('[data-slot="badge"]')).toBeNull();

    advancedToggle(target)!.click();
    await settle();

    expect(editButton(target)).not.toBeNull();
    expect(target.querySelectorAll("hr")).toHaveLength(2);
    // the summary row wears the same advanced pill a row wears
    const badge = target.querySelector<HTMLElement>('[data-slot="badge"]')!;
    expect(badge).not.toBeNull();
    expect(badge.textContent?.trim()).toBe(t.Input.Advanced());
  });
});

describe("TestArgCardFullyAdvanced", () => {
  it("folds a card of advanced rows only into a bar", async () => {
    const target = await mountCard(makeFullAdvancedCard());

    const bar = target.querySelector<HTMLButtonElement>('[data-slot="advanced-card-bar"]')!;
    expect(bar).not.toBeNull();
    expect(bar.textContent).toContain("Full Advanced");
    expect(bar.getAttribute("aria-expanded")).toBe("false");
    expect(bar.getAttribute("aria-controls")).toBe("card-Main-FullAdvanced");
    // no card, no separator while folded
    expect(target.querySelector('[data-slot="card"]')).toBeNull();
    expect(target.querySelectorAll("hr")).toHaveLength(0);
  });

  it("expands the card on a click on the bar and closes it again from the toggle", async () => {
    const target = await mountCard(makeFullAdvancedCard());
    const bar = target.querySelector<HTMLButtonElement>('[data-slot="advanced-card-bar"]')!;

    bar.click();
    await settle();

    expect(target.querySelector('[data-slot="advanced-card-bar"]')).toBeNull();
    expect(target.querySelector('[data-slot="card"]')).not.toBeNull();
    expect(target.textContent).toContain("MaxThreads");
    expect(target.textContent).toContain("CleanOnStart");
    expect(advancedToggle(target)!.getAttribute("aria-pressed")).toBe("true");

    advancedToggle(target)!.click();
    await settle();

    expect(target.querySelector('[data-slot="advanced-card-bar"]')).not.toBeNull();
    expect(target.querySelector('[data-slot="card"]')).toBeNull();
  });

  it("never folds a card with a Scheduler group", async () => {
    const card = makeFullAdvancedCard();
    (card as any).Scheduler = {
      Enable: arg("Main", "Enable", "enable", true, { name: "Enable" }),
      NextRun: arg("Main", "NextRun", "input", "2026-11-26 08:00:00", { name: "Next Run" }),
    };
    const target = await mountCard(card);

    expect(target.querySelector('[data-slot="advanced-card-bar"]')).toBeNull();
    expect(target.querySelector('[data-slot="card"]')).not.toBeNull();
    expect(advancedToggle(target)).not.toBeUndefined();
  });

  it("expands a folded card before flashing it", async () => {
    const { target } = await mountFullCard(makeFullAdvancedCard(), { flashing: true });

    expect(target.querySelector('[data-slot="advanced-card-bar"]')).toBeNull();
    const card = target.querySelector<HTMLElement>('[data-slot="card"]')!;
    expect(card.classList.contains("animate-flash-primary")).toBe(true);
    // the expanded state stays after the flash ends
    expect(target.textContent).toContain("MaxThreads");
  });
});

/**
 * The time of a record reads like the time of a dashboard item: the tail of the
 * line that leads with the value ("8654 - 5m ago", the item reads
 * "Oil - 5m ago"), and the exact time stays in the tooltip of that tail. The
 * pairs of a Planner keep their line below the value.
 */
describe("TestArgCardDashboardTime", () => {
  /** A record of makeAmountCard recorded the given time ago */
  function makeRecordCard(msAgo: number): CardData {
    const card = makeAmountCard();
    card.Emotion1.Time.value = new Date(Date.now() - msAgo).toISOString();
    return card;
  }

  /** The box the value line and the edit button share, right of the row name */
  function valueBox(target: HTMLElement): HTMLElement {
    return editButton(target)!.parentElement!;
  }

  /** Root of the summary row: the value line and, for a Planner, its pairs below */
  function summaryRow(target: HTMLElement): HTMLElement {
    return target.querySelector<HTMLElement>('[data-slot="card-content"] > div')!;
  }

  it("carries the time of the record as the tail of the value line", async () => {
    const target = await mountCard(makeRecordCard(5 * 60 * 1000));
    const box = valueBox(target);
    const text = box.textContent!.replace(/\s+/g, " ").trim();

    expect(text).toContain("119");
    expect(text).toContain(t.Dashboard.MinutesAgo({ time: 5 }));
    // the value leads, the separator and the time follow it
    expect(text).toMatch(/^119\s*-\s*/);
  });

  it("keeps no absolute time on the card and no line of its own for it", async () => {
    const target = await mountCard(makeRecordCard(5 * 60 * 1000));

    expect(target.textContent).not.toMatch(/\d{4}-\d{2}-\d{2}/);
    // the value line is the whole summary row of a record
    expect(summaryRow(target).children).toHaveLength(1);
  });

  it("shows the exact time in the tooltip of the tail", async () => {
    const card = makeRecordCard(5 * 60 * 1000);
    const target = await mountCard(card);
    const tail = valueBox(target).querySelector<HTMLElement>('[class*="basis-[2.5em]"]')!;

    expect(tail).not.toBeNull();
    expect(tail.getAttribute("title")).toBe(`${formatToLocal(card.Emotion1.Time.value)} ${tzOffset}`);
  });

  it("shows no time tail on a record without a time", async () => {
    const card = makeRecordCard(5 * 60 * 1000);
    delete (card.Emotion1 as Record<string, any>).Time;
    const target = await mountCard(card);
    const text = valueBox(target).textContent!.replace(/\s+/g, " ").trim();

    expect(text).toBe("119");
  });

  it("keeps the pairs of a Planner below a value line that carries its time", async () => {
    const card = makeCard();
    card.Planner.Time.value = new Date(Date.now() - 5 * 60 * 1000).toISOString();
    const target = await mountCard(card);
    const box = valueBox(target);

    expect(box.textContent).toContain("80.00%");
    expect(box.textContent).toContain(">5d");
    expect(box.textContent).toContain(t.Dashboard.MinutesAgo({ time: 5 }));

    // the pairs are a line of their own under the value, without the time
    const rows = [...summaryRow(target).children];
    expect(rows).toHaveLength(2);
    expect(rows[1].textContent).toContain("8 / 10");
    expect(rows[1].textContent).not.toContain(t.Dashboard.MinutesAgo({ time: 5 }));
  });
});
