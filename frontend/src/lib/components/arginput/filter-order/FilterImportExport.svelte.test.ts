/**
 * Tests for the import / export page of the ordered filter editors
 * (FilterImportExport.svelte)
 *
 * The page is a textarea over the draft of its editor, with a clipboard driven
 * copy / paste and a summary that must stay on a single line. The editor itself
 * (order view, save, cancel) is covered by FilterOrder.svelte.test.ts.
 *
 * The file name ends with `.svelte.test.ts`, so the svelte plugin compiles it as
 * a svelte module: the tests can use runes (`$state`) directly.
 */
import { mount, unmount } from "svelte";
import { toast } from "svelte-sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { t } from "$lib/i18n";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { copyText, readText } from "./clipboard";
import FilterImportExport from "./FilterImportExport.svelte";
import { formatFilterText, parseFilterText } from "./filterOrder";

// The toast and the clipboard are side effects, the tests assert on the calls
vi.mock("svelte-sonner", () => ({
  toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() },
}));
vi.mock("./clipboard", () => ({ copyText: vi.fn(), readText: vi.fn() }));
// A partial mock: the real parser runs, its calls are counted
vi.mock("./filterOrder", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./filterOrder")>();
  return { ...actual, parseFilterText: vi.fn(actual.parseFilterText) };
});

const copyMock = vi.mocked(copyText);
const readMock = vi.mocked(readText);
const parseMock = vi.mocked(parseFilterText);

/** True for the items the test treats as not in the candidate set */
function isInvalid(item: string): boolean {
  return item.startsWith("Bad");
}

/** True for the items the test treats as decodable but outside the level tables */
function isMisfit(item: string): boolean {
  return item.startsWith("Odd");
}

let mounted: any[] = [];

async function mountPage(
  value: string[] = ["Fleet-1", "Fleet-2"],
  props: { isMisfit?: (item: string) => boolean } = {},
) {
  const target = document.createElement("div");
  document.body.appendChild(target);
  const onImport = vi.fn();
  const onBack = vi.fn();
  mounted.push(mount(FilterImportExport, { target, props: { value, isInvalid, onImport, onBack, ...props } }));
  await flushEffects();
  return { target, onImport, onBack };
}

function textarea(): HTMLTextAreaElement {
  const area = document.querySelector<HTMLTextAreaElement>('[data-slot="filter-import-export-textarea"]');
  expect(area, "no textarea on the page").not.toBeNull();
  return area!;
}

/** The total count of the summary, the first segment */
function summary(): string {
  const el = document.querySelector<HTMLElement>('[data-slot="filter-import-export-summary-text"]');
  expect(el, "no summary on the page").not.toBeNull();
  return el!.textContent?.trim() ?? "";
}

function summaryBox(): HTMLElement {
  return document.querySelector<HTMLElement>('[data-slot="filter-import-export-summary"]')!;
}

/** The text of one segment of the summary, empty when it is not rendered */
function segment(kind: "invalid" | "duplicate" | "misfit" | "valid"): string {
  const el = summaryBox().querySelector<HTMLElement>(`[data-slot="filter-import-export-summary-${kind}"]`);
  return el?.textContent?.replace(/\s+/g, " ").trim() ?? "";
}

function slot(name: string): HTMLButtonElement {
  const el = document.querySelector<HTMLButtonElement>(`[data-slot="${name}"]`);
  expect(el, `no ${name} button`).not.toBeNull();
  return el!;
}

/** The clipboard notice next to the buttons, empty when it is not shown */
function notice(): string {
  const el = document.querySelector<HTMLElement>('[data-slot="filter-import-export-notice"]');
  return el?.textContent?.trim() ?? "";
}

/** The trigger of the export format select, and the label it shows */
function formatTrigger(): HTMLButtonElement {
  const el = document.querySelector<HTMLButtonElement>('[data-slot="filter-import-export-format"]');
  expect(el, "no export format select").not.toBeNull();
  return el!;
}

function formatLabel(): string {
  const el = formatTrigger().querySelector<HTMLElement>('[data-slot="filter-import-export-format-value"]');
  return el?.textContent?.trim() ?? "";
}

/**
 * Wait for a popup to settle
 *
 * jsdom runs no CSS animations, but the floating layer of bits-ui still mounts
 * over more than one tick. A real timer is used instead of requestAnimationFrame:
 * the describes above swap in fake timers, and a frame that a fake clock owns
 * would never fire here.
 */
async function settle() {
  for (let i = 0; i < 2; i++) {
    await flushEffects();
    await new Promise((resolve) => setTimeout(resolve, 16));
  }
  await flushEffects();
}

/** Pick a format from the select popup, as a pointer would */
async function chooseFormat(label: string) {
  formatTrigger().click();
  await settle();
  const item = [...document.querySelectorAll<HTMLElement>('[data-slot="select-item"]')].find(
    (el) => el.textContent?.trim() === label,
  );
  expect(item, `no format option "${label}" in the popup`).toBeDefined();
  // bits-ui commits an item on pointerup, a click alone does not select it
  item!.dispatchEvent(new Event("pointerdown", { bubbles: true, cancelable: true }));
  item!.dispatchEvent(new Event("pointerup", { bubbles: true }));
  await settle();
}

/** Type into the textarea the way a keystroke would */
async function type(value: string) {
  const area = textarea();
  area.value = value;
  area.dispatchEvent(new Event("input", { bubbles: true }));
  await flushEffects();
}

beforeEach(() => {
  copyMock.mockReset();
  readMock.mockReset();
  parseMock.mockClear();
  vi.mocked(toast.info).mockClear();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

afterEach(async () => {
  for (const component of mounted) await unmount(component);
  mounted = [];
  vi.useRealTimers();
  document.body.innerHTML = "";
});

describe("TestFilterImportExportOpen", () => {
  it("shows the draft as text and summarises it at once", async () => {
    await mountPage(["Fleet-1", "Fleet-2"]);
    // The default format is one item per line, every line after the first
    // prefixed with the separator
    expect(textarea().value).toBe("Fleet-1\n> Fleet-2");
    // The initial summary does not wait for the debounce
    expect(summary()).toBe(t.Input.FilterOrderImportSummary({ count: 2 }));
    expect(summaryBox().textContent).toContain(t.Input.FilterOrderImportAllValid());
    expect(segment("invalid")).toBe("");
    expect(segment("duplicate")).toBe("");
  });
  it("opens without focusing the text", async () => {
    // Importing / exporting runs through the clipboard: typing is the rare
    // path, so the page must not steal the focus (and scroll to the caret)
    await mountPage(["Fleet-1", "Fleet-2"]);
    expect(document.activeElement).not.toBe(textarea());
  });
  it("shows the empty state for an empty draft", async () => {
    await mountPage([]);
    expect(textarea().value).toBe("");
    expect(summary()).toBe(t.Input.FilterOrderImportEmpty());
    // An empty text has nothing valid to report
    expect(summaryBox().textContent).not.toContain(t.Input.FilterOrderImportAllValid());
  });
});

describe("TestFilterImportExportSummary", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it("writes one segment per problem, each with its own mark", async () => {
    await mountPage([]);
    await type("Fleet-1 > Bad-1 > Fleet-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(summary()).toBe(t.Input.FilterOrderImportSummary({ count: 3 }));
    // The mark separates the counts, so no punctuation between the segments
    const text = summaryBox().textContent ?? "";
    expect(text).not.toContain("·");
    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 1 }));
    expect(segment("duplicate")).toBe(t.Input.FilterOrderImportDuplicate({ count: 1 }));
    // The tokens live in the tooltip, never in the line
    expect(text).not.toContain("Bad-1");
    expect(text).not.toContain("Fleet-1");
  });

  it("uses the same mark icons as the rows", async () => {
    await mountPage([]);
    await type("Bad-1 > Fleet-1 > Fleet-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    const invalid = summaryBox().querySelector('[data-slot="filter-import-export-summary-invalid"]')!;
    const duplicate = summaryBox().querySelector('[data-slot="filter-import-export-summary-duplicate"]')!;
    // Same icon and colour as FilterItemMarks.svelte
    expect(invalid.querySelector(".text-red")).not.toBeNull();
    expect(duplicate.querySelector(".text-orange")).not.toBeNull();
  });

  it("marks a clean text with a green check", async () => {
    await mountPage(["Fleet-1"]);
    await type("Fleet-1 > Fleet-2");
    vi.advanceTimersByTime(50);
    await flushEffects();

    const valid = summaryBox().querySelector('[data-slot="filter-import-export-summary-valid"]');
    expect(valid, "no success segment on a clean text").not.toBeNull();
    expect(valid!.textContent).toContain(t.Input.FilterOrderImportAllValid());
    // A green check, not the plain muted text of before
    expect(valid!.querySelector(".lucide-circle-check")).not.toBeNull();
    expect(valid!.querySelector(".text-green")).not.toBeNull();
  });

  it("counts the importable rows once a problem is on screen", async () => {
    await mountPage([]);
    await type("Fleet-1 > Fleet-2 > Fleet-3 > Fleet-4 > Bad-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    // A problem makes the check report how much of the text does import, a
    // clean text keeps the plain "all can be imported" (tested above)
    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 1 }));
    expect(segment("valid")).toBe(t.Input.FilterOrderImportValidCount({ count: 4 }));
    expect(summaryBox().textContent).not.toContain(t.Input.FilterOrderImportAllValid());
  });

  it("reads the importable count before the problems", async () => {
    // "8 items, 4 can be imported, 1 not recognized, ...": what does import is
    // the answer, the problems are the detail
    await mountPage([]);
    await type("Fleet-1 > Fleet-2 > Bad-1 > Fleet-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    const order = [...summaryBox().children].map((el) => el.getAttribute("data-slot"));
    expect(order).toEqual([
      "filter-import-export-summary-text",
      "filter-import-export-summary-valid",
      "tooltip-trigger",
      "tooltip-trigger",
    ]);
    expect(segment("valid")).toBe(t.Input.FilterOrderImportValidCount({ count: 2 }));
    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 1 }));
    expect(segment("duplicate")).toBe(t.Input.FilterOrderImportDuplicate({ count: 1 }));
  });

  it("keeps the plain all-importable line when nothing is wrong", async () => {
    await mountPage([]);
    await type("Fleet-1 > Fleet-2");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("valid")).toBe(t.Input.FilterOrderImportAllValid());
    expect(segment("valid")).not.toContain(t.Input.FilterOrderImportValidCount({ count: 2 }));
  });

  it("counts neither a repeat nor an out-of-table row as importable", async () => {
    // The first Fleet-1 is where the item belongs, the second is the duplicate
    await mountPage([], { isMisfit });
    await type("Fleet-1 > Fleet-1 > Odd-1 > Bad-1 > Fleet-2");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("duplicate")).toBe(t.Input.FilterOrderImportDuplicate({ count: 1 }));
    expect(segment("misfit")).toBe(t.Input.FilterOrderImportMisfit({ count: 1 }));
    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 1 }));
    expect(segment("valid")).toBe(t.Input.FilterOrderImportValidCount({ count: 2 }));
  });

  it("shows no importable count when every row is a problem", async () => {
    await mountPage([]);
    await type("Bad-1 > Bad-2");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 2 }));
    // A "0 can be imported" segment would only take room away from the text
    expect(segment("valid")).toBe("");
  });

  it("shows no importable count for an empty text", async () => {
    await mountPage([]);
    await type("");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("valid")).toBe("");
  });

  it("centres every segment in a flex trigger, not a button line box", async () => {
    // A plain <button> adds a line box below its text, which pushed the segment
    // half a pixel off the total count next to it (measured in the browser)
    await mountPage([]);
    await type("Bad-1 > Fleet-1 > Fleet-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    for (const slot of ["invalid", "duplicate"]) {
      const mark = summaryBox().querySelector(`[data-slot="filter-import-export-summary-${slot}"]`)!;
      const trigger = mark.closest('[data-slot="tooltip-trigger"]')!;
      expect(trigger).not.toBeNull();
      expect(trigger.className).toContain("inline-flex");
      expect(trigger.className).toContain("items-center");
    }
  });

  it("drops a segment when its problem is gone", async () => {
    await mountPage([]);
    await type("Fleet-1 > Bad-1");
    vi.advanceTimersByTime(50);
    await flushEffects();
    expect(segment("invalid")).not.toBe("");
    expect(segment("duplicate")).toBe("");

    await type("Fleet-1 > Fleet-2");
    vi.advanceTimersByTime(50);
    await flushEffects();
    expect(segment("invalid")).toBe("");
    expect(summaryBox().textContent).toContain(t.Input.FilterOrderImportAllValid());
  });

  it("reports an item that decodes but never matches as its own segment", async () => {
    // An out-of-table item is legal: it neither joins the invalid ones nor
    // hides them behind "all can be imported"
    await mountPage(["Fleet-1"], { isMisfit });
    await type("Fleet-1 > Odd-1 > Bad-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("misfit")).toBe(t.Input.FilterOrderImportMisfit({ count: 1 }));
    expect(segment("invalid")).toBe(t.Input.FilterOrderImportInvalid({ count: 1 }));
    // The same mark as the rows, and the tokens stay in the tooltip
    const mark = summaryBox().querySelector('[data-slot="filter-import-export-summary-misfit"]')!;
    expect(mark.querySelector(".text-blue")).not.toBeNull();
    expect(summaryBox().textContent).not.toContain("Odd-1");

    const trigger = mark.closest('[data-slot="tooltip-trigger"]')!;
    expect(trigger.className).toContain("inline-flex");
    expect(trigger.className).toContain("items-center");
  });

  it("does not call a lone out-of-table item all importable", async () => {
    await mountPage([], { isMisfit });
    await type("Odd-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("misfit")).toBe(t.Input.FilterOrderImportMisfit({ count: 1 }));
    expect(summaryBox().querySelector('[data-slot="filter-import-export-summary-valid"]')).toBeNull();
  });

  it("shows no misfit segment for an editor without level tables", async () => {
    await mountPage(["Fleet-1"]);
    await type("Odd-1");
    vi.advanceTimersByTime(50);
    await flushEffects();

    expect(segment("misfit")).toBe("");
    expect(summaryBox().textContent).toContain(t.Input.FilterOrderImportAllValid());
  });

  it("is a single fixed line in every state", async () => {
    await mountPage([]);
    const box = summaryBox();
    expect(box.className).toContain("h-5");
    expect(box.className).toContain("shrink-0");
    const line = box.querySelector<HTMLElement>('[data-slot="filter-import-export-summary-text"]')!;
    expect(line.className).toContain("truncate");
    expect(line.className).toContain("min-w-0");

    const states = ["", "Fleet-1 > Fleet-2", "Fleet-1 > Bad-1", "Fleet-1 > Fleet-1", "Bad-1 > Bad-1"];
    for (const text of states) {
      await type(text);
      vi.advanceTimersByTime(50);
      await flushEffects();
      expect(summaryBox().textContent).not.toContain("\n");
      // The box height class never changes with the content
      expect(summaryBox().className).toContain("h-5");
    }
  });
});

describe("TestFilterImportExportDebounce", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it("updates the summary after 50ms, not during a burst", async () => {
    await mountPage([]);
    const initialCalls = parseMock.mock.calls.length;

    await type("Fleet-1");
    await type("Fleet-1 >");
    await type("Fleet-1 > Fleet-2");
    // A burst of keystrokes only schedules the parse
    expect(parseMock.mock.calls.length).toBe(initialCalls);
    expect(summary()).toBe(t.Input.FilterOrderImportEmpty());

    vi.advanceTimersByTime(50);
    await flushEffects();
    // The burst collapsed into one parse, of the latest text
    expect(parseMock.mock.calls.length).toBe(initialCalls + 1);
    expect(parseMock).toHaveBeenLastCalledWith("Fleet-1 > Fleet-2");
    expect(summary()).toContain(t.Input.FilterOrderImportSummary({ count: 2 }));
  });

  it("does not parse again after the page is unmounted", async () => {
    await mountPage([]);

    await type("Fleet-1");
    const callsBeforeUnmount = parseMock.mock.calls.length;
    for (const component of mounted) await unmount(component);
    mounted = [];

    vi.advanceTimersByTime(200);
    // The pending timer was cleared with the component, nothing ran after teardown
    expect(parseMock.mock.calls.length).toBe(callsBeforeUnmount);
  });
});

describe("TestFilterImportExportActions", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it("copies the current text and confirms next to the buttons", async () => {
    copyMock.mockResolvedValue(true);
    await mountPage(["Fleet-1"]);
    await type("Fleet-1 > Fleet-2");

    slot("filter-import-export-copy").click();
    await flushEffects();

    expect(copyMock).toHaveBeenCalledWith("Fleet-1 > Fleet-2");
    expect(notice()).toBe(t.Input.FilterOrderCopied());
    // The confirmation is the inline notice, not a toast over the dialog
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("hides the notice after one second", async () => {
    copyMock.mockResolvedValue(true);
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-copy").click();
    await flushEffects();
    expect(notice()).toBe(t.Input.FilterOrderCopied());

    vi.advanceTimersByTime(999);
    await flushEffects();
    expect(notice()).toBe(t.Input.FilterOrderCopied());

    vi.advanceTimersByTime(1);
    await flushEffects();
    expect(notice()).toBe("");
  });

  it("restarts the countdown on a repeat click", async () => {
    copyMock.mockResolvedValue(true);
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-copy").click();
    await flushEffects();
    vi.advanceTimersByTime(600);

    slot("filter-import-export-copy").click();
    await flushEffects();
    // The second click restarted the countdown instead of letting the first run out
    vi.advanceTimersByTime(600);
    await flushEffects();
    expect(notice()).toBe(t.Input.FilterOrderCopied());

    vi.advanceTimersByTime(400);
    await flushEffects();
    expect(notice()).toBe("");
  });

  it("switches the notice text at once when the other button is clicked", async () => {
    copyMock.mockResolvedValue(true);
    readMock.mockResolvedValue("Fleet-3");
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-copy").click();
    await flushEffects();
    expect(notice()).toBe(t.Input.FilterOrderCopied());

    slot("filter-import-export-paste").click();
    await flushEffects();
    await flushEffects();
    expect(notice()).toBe(t.Input.FilterOrderPasted());

    // The countdown belongs to the notice on screen, not to the first click
    vi.advanceTimersByTime(1000);
    await flushEffects();
    expect(notice()).toBe("");
  });

  it("selects the text when the clipboard can not be written", async () => {
    copyMock.mockResolvedValue(false);
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-copy").click();
    await flushEffects();

    expect(toast.error).toHaveBeenCalledWith(t.Input.FilterOrderCopyFailed(), { duration: 4000 });
    // The user only has to press Ctrl+C
    expect(document.activeElement).toBe(textarea());
  });

  it("pastes over the whole text", async () => {
    readMock.mockResolvedValue("Fleet-3 > Fleet-4");
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-paste").click();
    await flushEffects();
    await flushEffects();

    expect(readMock).toHaveBeenCalled();
    expect(textarea().value).toBe("Fleet-3 > Fleet-4");
    expect(notice()).toBe(t.Input.FilterOrderPasted());
    vi.advanceTimersByTime(50);
    await flushEffects();
    expect(summary()).toContain(t.Input.FilterOrderImportSummary({ count: 2 }));
  });

  it("asks for a manual paste when the clipboard can not be read", async () => {
    readMock.mockResolvedValue(null);
    await mountPage(["Fleet-1"]);

    slot("filter-import-export-paste").click();
    await flushEffects();
    await flushEffects();

    expect(toast.info).toHaveBeenCalledWith(t.Input.FilterOrderPasteFailed(), { duration: 4000 });
    expect(document.activeElement).toBe(textarea());
    expect(textarea().value).toBe(formatFilterText(["Fleet-1"], "lines"));
  });

  it("returns to the order view without importing an untouched text", async () => {
    // Opening the page writes the draft as text: confirming it unchanged would
    // import the draft back onto itself, a no-op that must not toast
    const { onImport, onBack } = await mountPage(["Fleet-1", "Fleet-2"]);

    slot("filter-import-export-confirm").click();
    await flushEffects();

    expect(onImport).not.toHaveBeenCalled();
    expect(onBack).toHaveBeenCalled();
    expect(toast.info).not.toHaveBeenCalled();
  });

  it("imports the parsed items, flushing the pending parse", async () => {
    const { onImport } = await mountPage([]);

    // No timer advanced: the click lands inside the debounce window
    await type("Fleet-1 > Fleet-2");
    slot("filter-import-export-confirm").click();
    await flushEffects();

    // The last characters are not lost
    expect(onImport).toHaveBeenCalledWith(["Fleet-1", "Fleet-2"]);
    expect(toast.info).toHaveBeenCalledWith(t.Input.FilterOrderImported({ count: 2 }), { duration: 2000 });
  });

  it("imports an empty list for an empty text", async () => {
    const { onImport } = await mountPage(["Fleet-1"]);
    await type("   ");
    slot("filter-import-export-confirm").click();
    await flushEffects();

    expect(onImport).toHaveBeenCalledWith([]);
    expect(toast.info).toHaveBeenCalledWith(t.Input.FilterOrderImportCleared(), { duration: 2000 });
  });

  it("returns to the order view without importing", async () => {
    const { onImport, onBack } = await mountPage(["Fleet-1"]);
    await type("Fleet-1 > Fleet-2");
    slot("filter-import-export-back").click();

    expect(onBack).toHaveBeenCalled();
    expect(onImport).not.toHaveBeenCalled();
  });
});

describe("TestFilterImportExportFormat", () => {
  it("opens in the line format, whose label the select shows", async () => {
    await mountPage(["Fleet-1", "Fleet-2", "Submarine"]);

    expect(textarea().value).toBe("Fleet-1\n> Fleet-2\n> Submarine");
    expect(formatLabel()).toBe(t.Input.FilterOrderFormatLines());
    expect(formatTrigger().getAttribute("aria-label")).toBe(t.Input.FilterOrderFormat());
  });

  it("sits at the right edge of the button row, in a fixed width", async () => {
    await mountPage(["Fleet-1"]);

    // The wrapper, not the trigger, carries the push: the margin on the select
    // root would land on an element that renders nothing
    const wrapper = formatTrigger().parentElement!;
    expect(wrapper.className).toContain("ml-auto");
    // Still on the same row as the copy / paste buttons
    expect(wrapper.parentElement!.querySelector('[data-slot="filter-import-export-copy"]')).not.toBeNull();
    expect(wrapper.parentElement!.querySelector('[data-slot="filter-import-export-paste"]')).not.toBeNull();
    // The labels of the two formats differ in length, the trigger keeps its
    // width whatever label it shows
    expect(formatTrigger().className).toContain("w-32");
  });

  it("writes the compact form on one line and keeps the items", async () => {
    copyMock.mockResolvedValue(true);
    await mountPage(["Fleet-1", "Fleet-2"]);

    await chooseFormat(t.Input.FilterOrderFormatCompact());

    expect(formatLabel()).toBe(t.Input.FilterOrderFormatCompact());
    expect(textarea().value).toBe("Fleet-1 > Fleet-2");
    expect(summary()).toBe(t.Input.FilterOrderImportSummary({ count: 2 }));

    // Copy exports the text on screen, whatever format it is in
    slot("filter-import-export-copy").click();
    await flushEffects();
    expect(copyMock).toHaveBeenCalledWith("Fleet-1 > Fleet-2");
  });

  it("switches back to one item per line", async () => {
    await mountPage(["Fleet-1", "Fleet-2"]);

    await chooseFormat(t.Input.FilterOrderFormatCompact());
    await chooseFormat(t.Input.FilterOrderFormatLines());

    expect(formatLabel()).toBe(t.Input.FilterOrderFormatLines());
    expect(textarea().value).toBe("Fleet-1\n> Fleet-2");
  });

  it("keeps a text typed just before the switch, flushing the debounce", async () => {
    await mountPage(["Fleet-1"]);

    // No timer advanced: the switch lands inside the debounce window
    await type("Fleet-1 > Fleet-2 > Fleet-3");
    await chooseFormat(t.Input.FilterOrderFormatCompact());

    expect(textarea().value).toBe("Fleet-1 > Fleet-2 > Fleet-3");
    expect(summary()).toBe(t.Input.FilterOrderImportSummary({ count: 3 }));
  });

  it("keeps an empty draft empty in both formats", async () => {
    await mountPage([]);

    await chooseFormat(t.Input.FilterOrderFormatCompact());
    expect(textarea().value).toBe("");
    await chooseFormat(t.Input.FilterOrderFormatLines());
    expect(textarea().value).toBe("");
  });
});
