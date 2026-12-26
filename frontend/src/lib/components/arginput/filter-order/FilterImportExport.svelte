<script lang="ts">
  import { toast } from "svelte-sonner";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import Copy from "@lucide/svelte/icons/copy";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import { Button } from "$lib/components/ui/button";
  import * as Select from "$lib/components/ui/select";
  import { Textarea } from "$lib/components/ui/textarea";
  import * as Tooltip from "$lib/components/ui/tooltip";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";
  import { MARK_TONE } from "./FilterItemMarks.svelte";
  import { copyText, readText } from "./clipboard";
  import {
    DEFAULT_FILTER_TEXT_FORMAT,
    type FilterTextFormat,
    duplicateIndexes,
    formatFilterText,
    formatTokenList,
    parseFilterText,
  } from "./filterOrder";

  /**
   * The import / export page of the ordered filter editors
   *
   * It shows the draft of its editor as text, in the format picked at the
   * right of the buttons: one item per line (every line after the first
   * prefixed with "> ", the block form the yaml default value is written in),
   * or the compact form with every item joined by " > ". Copy exports the
   * text on screen, paste and typing import either form; nothing is committed
   * until the user presses confirm, which returns to the order view with the
   * parsed items.
   *
   * The summary under the text is one fixed line: the textarea fills the dialog,
   * so a summary that grew with the error count would shrink it and reflow the
   * text the user is typing. The tokens behind the counts live in a tooltip.
   *
   * A dt="filter-regex" item may decode and still never match (a level value
   * outside its tables). It is not an error and does not block importing, so it
   * is reported as a segment of its own instead of joining the invalid ones.
   */
  type Props = {
    /** The draft of the editor when the text page opens */
    value: any[];
    /** True for an item the editor marks invalid (not a candidate / undecodable) */
    isInvalid: (item: string) => boolean;
    /**
     * True for an item that decodes but names a level value outside its tables.
     * Absent for the editors without level tables.
     */
    isMisfit?: (item: string) => boolean;
    /** Replace the editor draft with the parsed items */
    onImport: (items: string[]) => void;
    /** Return to the order view without changing the draft */
    onBack: () => void;
    class?: string;
  };
  let { value, isInvalid, isMisfit, onImport, onBack, class: className }: Props = $props();

  /** Debounce of the summary parse, in ms. Short enough to feel instant */
  const PARSE_DEBOUNCE_MS = 50;
  /** How long a clipboard notice stays next to the buttons, in ms */
  const NOTICE_MS = 1000;

  // The text page is mounted again every time it is opened, so the draft is read
  // once here and never followed: an external change must not overwrite the text
  // the user is typing.
  // svelte-ignore state_referenced_locally
  let text = $state(formatFilterText(value, DEFAULT_FILTER_TEXT_FORMAT));

  /**
   * The format the text is written in, one item per line by default
   *
   * A view of the page, not a value of the editor: switching it rewrites the
   * text and keeps the items, so copy exports exactly what is on screen.
   */
  let format = $state<FilterTextFormat>(DEFAULT_FILTER_TEXT_FORMAT);
  let textarea = $state<HTMLTextAreaElement | null>(null);

  /** The parsed snapshot that drives the summary, refreshed by the debounce */
  // svelte-ignore state_referenced_locally
  let items = $state(parseFilterText(text));
  let timer: ReturnType<typeof setTimeout> | undefined;

  /** A keystroke only schedules the parse, a burst of them runs it once */
  function scheduleParse() {
    clearTimeout(timer);
    timer = setTimeout(() => (items = parseFilterText(text)), PARSE_DEBOUNCE_MS);
  }

  /**
   * The text as it is now, for an action that can not wait for the debounce
   *
   * A confirm click can land inside the debounce window, and the snapshot would
   * then miss the last few characters the user typed.
   */
  function parseNow(): string[] {
    clearTimeout(timer);
    timer = undefined;
    return parseFilterText(text);
  }

  /**
   * Write the text in another format, the items themselves do not change
   *
   * The debounce is flushed first, so a keystroke typed just before the switch
   * is kept instead of being lost with the pending timer.
   */
  function changeFormat(next: FilterTextFormat) {
    if (next === format) return;
    format = next;
    const current = parseNow();
    items = current;
    text = formatFilterText(current, next);
  }

  /**
   * The clipboard notice next to the buttons: the text of a copy / paste that
   * just went through. A toast would cover the page for longer than the
   * confirmation is worth, and the buttons are where the user is looking.
   */
  let notice = $state<string | null>(null);
  let noticeTimer: ReturnType<typeof setTimeout> | undefined;

  /**
   * Show a notice next to the buttons for NOTICE_MS
   *
   * A repeat click replaces the text at once and restarts the countdown, so a
   * burst of clicks never leaves a stale message or a second pending timer.
   */
  function showNotice(message: string) {
    clearTimeout(noticeTimer);
    notice = message;
    noticeTimer = setTimeout(() => {
      notice = null;
      noticeTimer = undefined;
    }, NOTICE_MS);
  }

  // A timer that is still pending when the page closes must not write after teardown
  $effect(() => () => {
    clearTimeout(timer);
    clearTimeout(noticeTimer);
  });

  // The page opens without focusing the text: importing / exporting runs
  // through the clipboard, typing in the field is the rare path. Stealing the
  // focus would also scroll the text to the caret and hide the top of a long
  // draft before the user even asked to edit it.

  const duplicates = $derived(duplicateIndexes(items));
  const invalidItems = $derived(items.filter((item) => isInvalid(item)));
  const misfitItems = $derived(isMisfit ? items.filter((item) => isMisfit(item)) : []);
  // The duplicates by token, not by occurrence: the count and the tooltip list
  // then read the same way
  const duplicateTokens = $derived(
    [...new Set([...duplicates].map((index) => items[index]))].filter((item): item is string => item !== undefined),
  );

  const invalidTokens = $derived(formatTokenList(invalidItems));
  const duplicateTokenList = $derived(formatTokenList(duplicateTokens));
  const misfitTokens = $derived(formatTokenList(misfitItems));

  /**
   * The rows that import as they are: not invalid, not out of their level
   * tables, and not a repeat of an earlier row (only the later occurrence of a
   * repeat is marked, the first one is where the item belongs).
   *
   * The count is only reported while some row is a problem: on a clean text the
   * check already reads "all can be imported", and repeating the total there
   * would say the same thing twice.
   */
  const validCount = $derived(
    items.filter((item, index) => !isInvalid(item) && !(isMisfit?.(item) ?? false) && !duplicates.has(index)).length,
  );
  /** True when the text holds at least one row that can not import as it is */
  const hasProblem = $derived(invalidItems.length > 0 || duplicateTokens.length > 0 || misfitItems.length > 0);

  /** The total count, or the empty placeholder instead */
  const totalText = $derived(
    items.length === 0 ? t.Input.FilterOrderImportEmpty() : t.Input.FilterOrderImportSummary({ count: items.length }),
  );
  const invalidText = $derived(t.Input.FilterOrderImportInvalid({ count: invalidItems.length }));
  const duplicateText = $derived(t.Input.FilterOrderImportDuplicate({ count: duplicateTokens.length }));
  const misfitText = $derived(t.Input.FilterOrderImportMisfit({ count: misfitItems.length }));
  const validCountText = $derived(t.Input.FilterOrderImportValidCount({ count: validCount }));
  /**
   * What the check reads: the count of the importable rows next to the problem
   * counts, and the plain "all can be imported" once there is nothing to fix
   */
  const validText = $derived(hasProblem ? validCountText : t.Input.FilterOrderImportAllValid());

  async function copy() {
    if (await copyText(text)) {
      showNotice(t.Input.FilterOrderCopied());
      return;
    }
    // The clipboard is out of reach: select the text so Ctrl+C is one keystroke
    textarea?.focus();
    textarea?.select();
    toast.error(t.Input.FilterOrderCopyFailed(), { duration: 4000 });
  }

  async function paste() {
    const clipboard = await readText();
    if (clipboard === null) {
      textarea?.focus();
      toast.info(t.Input.FilterOrderPasteFailed(), { duration: 4000 });
      return;
    }
    const area = textarea;
    if (!area) return;
    // Replace the whole text through the element, so the browser keeps one undo
    // step and the binding sees a normal input event
    area.focus();
    area.setRangeText(clipboard, 0, area.value.length, "end");
    area.dispatchEvent(new Event("input", { bubbles: true }));
    showNotice(t.Input.FilterOrderPasted());
  }

  /**
   * True when the parsed text is the draft the page opened with
   *
   * The page opens with the draft already written as text, so an untouched
   * text parses back into the same items: importing it would change nothing.
   */
  function sameAsDraft(items: string[]): boolean {
    const draft = value.map(String);
    return items.length === draft.length && items.every((item, index) => item === draft[index]);
  }

  function confirm() {
    // The click can land inside the debounce window: parse the live text
    const next = parseNow();
    // An untouched text imports the draft back onto itself: leave the page as
    // the back button would, without a toast for an import that changed nothing
    if (sameAsDraft(next)) {
      onBack();
      return;
    }
    if (next.length === 0) {
      toast.info(t.Input.FilterOrderImportCleared(), { duration: 2000 });
    } else {
      toast.info(t.Input.FilterOrderImported({ count: next.length }), { duration: 2000 });
    }
    onImport(next);
  }
</script>

<!-- The spacing is set per element instead of one gap: the help text and the
     buttons read as one block (8px apart), the field follows the buttons
     closely (8px), and the summary is 8px away from the field and the footer -->
<div class={cn("flex min-h-0 flex-1 flex-col", className)} data-slot="filter-import-export">
  <div class="flex shrink-0 flex-col gap-y-2">
    <div class="text-xs text-muted-foreground" id="filter-import-export-help">
      {t.Input.FilterOrderImportExportHelp()}
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <Button variant="outline" size="sm" class="h-7" onclick={copy} data-slot="filter-import-export-copy">
        {t.Input.FilterOrderCopy()}
      </Button>
      <Button variant="outline" size="sm" class="h-7" onclick={paste} data-slot="filter-import-export-paste">
        {t.Input.FilterOrderPaste()}
      </Button>
      <!-- The clipboard notice sits to the right of the buttons, where the
           click just happened. It is removed from the flow when it expires, so
           it never reserves an empty slot between the buttons and the edge -->
      {#if notice}
        <span class="text-xs text-green" aria-live="polite" data-slot="filter-import-export-notice">
          {notice}
        </span>
      {/if}
      <!-- The format select is pushed to the right edge of the row: it chooses
           how the text below is written, so copy exports what is on screen.
           The wrapper carries the margin, the root of the select renders no
           element of its own. The trigger has a fixed width: the labels of the
           formats differ in length by language, and the row must not reflow
           when the user switches between them -->
      <div class="ml-auto flex items-center">
        <Select.Root
          type="single"
          value={format}
          onValueChange={(next) => {
            if (next === "lines" || next === "compact") changeFormat(next);
          }}
        >
          <Select.Trigger
            size="sm"
            class="h-7! w-32 gap-1 px-2 text-xs"
            aria-label={t.Input.FilterOrderFormat()}
            data-slot="filter-import-export-format"
          >
            <span class="min-w-0 truncate" data-slot="filter-import-export-format-value">
              {format === "lines" ? t.Input.FilterOrderFormatLines() : t.Input.FilterOrderFormatCompact()}
            </span>
          </Select.Trigger>
          <Select.Content>
            <Select.Item value="lines" label={t.Input.FilterOrderFormatLines()}>
              {t.Input.FilterOrderFormatLines()}
            </Select.Item>
            <Select.Item value="compact" label={t.Input.FilterOrderFormatCompact()}>
              {t.Input.FilterOrderFormatCompact()}
            </Select.Item>
          </Select.Content>
        </Select.Root>
      </div>
    </div>
  </div>

  <!-- field-sizing-fixed overrides the field-sizing-content of the shadcn textarea:
       the field fills the flex slot and scrolls inside, it must not grow with its
       content and push the summary / footer out of the dialog -->
  <Textarea
    bind:value={text}
    bind:ref={textarea}
    oninput={scheduleParse}
    class="mt-2 field-sizing-fixed min-h-0 flex-1 resize-none bg-accent font-mono text-xs shadow-none md:text-xs"
    spellcheck="false"
    autocapitalize="off"
    autocomplete="off"
    aria-label={t.Input.FilterOrderImportExportTitle()}
    aria-describedby="filter-import-export-help"
    data-slot="filter-import-export-textarea"
  />

  <!-- One line, always the same height: the textarea above is flex-1, so a
       summary that grows with the error count would shrink it and reflow the
       text the user is typing. The problem counts carry the same marks as the
       rows (FilterItemMarks.svelte), the mark itself separates the counts, so
       no punctuation is needed between them.

       The marks are nudged down by one pixel: `items-center` centres their box
       on the line box, while the ink of the 12px text sits about a pixel below
       the line box centre, so a box-centred icon reads slightly high. The
       triangle is left alone, its wide base bar already puts its ink low. -->
  <div
    class="mt-2 flex h-5 shrink-0 items-center gap-x-3 overflow-hidden text-xs"
    aria-live="polite"
    data-slot="filter-import-export-summary"
  >
    <span class="min-w-0 truncate" data-slot="filter-import-export-summary-text">{totalText}</span>

    {#if validCount > 0}
      <!-- The check comes first, so the line reads "8 items, 4 can be imported,
           1 not recognized, ...": what does import is the answer, the problems
           are the detail. A clean text keeps the plain "all can be imported",
           its total is already the count of the rows above -->
      <span
        class="inline-flex shrink-0 items-center gap-x-1 text-muted-foreground"
        data-slot="filter-import-export-summary-valid"
      >
        <CircleCheck class="size-3 shrink-0 translate-y-px text-green" />
        <span class="whitespace-nowrap">{validText}</span>
      </span>
    {/if}

    {#if invalidItems.length > 0}
      <Tooltip.Provider>
        <Tooltip.Root>
          <!-- The trigger is a flex box of its own: as a plain button its line
               box adds a pixel below the text, which pushes the segment half a
               pixel off the total count next to it -->
          <Tooltip.Trigger class="inline-flex shrink-0 items-center">
            <span
              class="inline-flex shrink-0 items-center gap-x-1"
              data-slot="filter-import-export-summary-invalid"
              data-kind="invalid"
            >
              <TriangleAlert class={cn("size-3 shrink-0", MARK_TONE.invalid)} />
              <span class="whitespace-nowrap">{invalidText}</span>
            </span>
          </Tooltip.Trigger>
          <Tooltip.Content class="max-w-72 flex-col gap-1">
            <p class="font-mono break-all">
              {t.Input.FilterOrderImportInvalidDetail({ items: invalidTokens })}
            </p>
            <p>{t.Input.FilterOrderImportFixHint()}</p>
          </Tooltip.Content>
        </Tooltip.Root>
      </Tooltip.Provider>
    {/if}

    {#if duplicateTokens.length > 0}
      <Tooltip.Provider>
        <Tooltip.Root>
          <Tooltip.Trigger class="inline-flex shrink-0 items-center">
            <span
              class="inline-flex shrink-0 items-center gap-x-1"
              data-slot="filter-import-export-summary-duplicate"
              data-kind="duplicate"
            >
              <Copy class={cn("size-3 shrink-0 translate-y-px", MARK_TONE.duplicate)} />
              <span class="whitespace-nowrap">{duplicateText}</span>
            </span>
          </Tooltip.Trigger>
          <Tooltip.Content class="max-w-72 flex-col gap-1">
            <p class="font-mono break-all">
              {t.Input.FilterOrderImportDuplicateDetail({ items: duplicateTokenList })}
            </p>
            <p>{t.Input.FilterOrderImportFixHint()}</p>
          </Tooltip.Content>
        </Tooltip.Root>
      </Tooltip.Provider>
    {/if}

    {#if misfitItems.length > 0}
      <Tooltip.Provider>
        <Tooltip.Root>
          <Tooltip.Trigger class="inline-flex shrink-0 items-center">
            <span
              class="inline-flex shrink-0 items-center gap-x-1"
              data-slot="filter-import-export-summary-misfit"
              data-kind="misfit"
            >
              <CircleQuestionMark class={cn("size-3 shrink-0 translate-y-px", MARK_TONE.misfit)} />
              <span class="whitespace-nowrap">{misfitText}</span>
            </span>
          </Tooltip.Trigger>
          <Tooltip.Content class="max-w-72 flex-col gap-1">
            <p class="font-mono break-all">
              {t.Input.FilterOrderImportMisfitDetail({ items: misfitTokens })}
            </p>
            <p>{t.Input.FilterOrderImportMisfitHint()}</p>
          </Tooltip.Content>
        </Tooltip.Root>
      </Tooltip.Provider>
    {/if}
  </div>

  <!-- The footer keeps the default button size of the order view footer (it
       replaces it while the text page is open), so switching between the two
       views does not resize the action buttons. A narrow screen splits it into
       two columns like the order view (the back on the left, the confirm on the
       right), so neither button is stretched over the whole width -->
  <!-- The summary sits 8px from the field above and 8px from the actions
       below: `mt-auto` only pushes the footer down when the field leaves free
       space, so the lower distance is carried by the padding of the footer
       instead of the gap of the container -->
  <div class="mt-auto grid shrink-0 grid-cols-2 gap-2 pt-2 sm:flex sm:flex-row sm:justify-between">
    <!-- The back button and the import / export button of the order view share
         one width: each stacks the other label invisibly in the same grid cell,
         so switching between the views does not move the footer row -->
    <Button variant="outline" onclick={onBack} data-slot="filter-import-export-back">
      <span class="grid place-items-center">
        <span class="col-start-1 row-start-1">{t.Input.FilterOrderBackToOrder()}</span>
        <span class="invisible col-start-1 row-start-1" aria-hidden="true" data-slot="button-reserve">
          {t.Input.FilterOrderImportExport()}
        </span>
      </span>
    </Button>
    <Button class="min-w-20" onclick={confirm} data-slot="filter-import-export-confirm">
      {t.Input.FilterOrderConfirmImport()}
    </Button>
  </div>
</div>
