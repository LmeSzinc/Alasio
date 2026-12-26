<script lang="ts" module>
  /** The kinds of mark a row can carry, the most blocking one first */
  export const MARK_KINDS = ["invalid", "duplicate", "misfit"] as const;
  export type MarkKind = (typeof MARK_KINDS)[number];

  /**
   * The colour of a mark, shared by its icon and by the text it marks
   *
   * The string of a marked row is written in the tone of its mark, so the reason
   * is read from the item itself and not only from the small icon next to it.
   * The classes are the tone tokens of app.css (`--tone-*`): each one already
   * carries its own dark theme shade, so no `dark:` variant is needed here.
   */
  export const MARK_TONE: Record<MarkKind, string> = {
    invalid: "text-red",
    duplicate: "text-orange",
    misfit: "text-blue",
  };

  /**
   * The tone of a row that may carry several marks at once
   *
   * The most blocking mark wins: an unreadable item can not be saved at all, a
   * repeat does not save either, a value outside its table only never matches.
   * A row without a mark keeps the plain colour of its text.
   */
  export function markTone(marks: Partial<Record<MarkKind, boolean>>): string {
    const kind = MARK_KINDS.find((name) => marks[name]);
    return kind ? MARK_TONE[kind] : "";
  }
</script>

<script lang="ts">
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import Copy from "@lucide/svelte/icons/copy";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import * as Tooltip from "$lib/components/ui/tooltip";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";

  /**
   * The marks of a row: a repeated item, an item that is not legal anymore, and
   * an item whose level values are outside the candidate tables.
   *
   * A row may carry any of them, so the flags are the whole contract. This is
   * the one place a mark explains itself: every caller that shows a mark as a
   * target of its own (a row, an option of a level select) gets the icon, its
   * colour and its tooltip from here, and the text it marks takes its tone from
   * `MARK_TONE` of the module script.
   *
   * A mark is a span inside the trigger, which the trigger renders as its own
   * button. `misfitInline` is the level select variant: an option of a listbox
   * may not hold a button, so the mark becomes the trigger itself there and
   * takes its props from the child snippet.
   */
  type Props = {
    /** True for an item repeated from an earlier row */
    duplicate?: boolean;
    /** True for an item that is not a legal item anymore */
    invalid?: boolean;
    /** Text of the invalid mark, the reason differs per datatype */
    invalidText?: string;
    /** True for a filter-regex item whose level values are outside the tables */
    misfit?: boolean;
    /** True to render the misfit mark inside a listbox option, see the docstring */
    misfitInline?: boolean;
  };
  let {
    duplicate = false,
    invalid = false,
    invalidText = t.Input.FilterOrderInvalid(),
    misfit = false,
    misfitInline = false,
  }: Props = $props();
</script>

{#if duplicate}
  <Tooltip.Provider>
    <Tooltip.Root>
      <Tooltip.Trigger>
        <span
          role="img"
          class="inline-flex shrink-0"
          aria-label={t.Input.FilterOrderDuplicate()}
          data-slot="filter-mark"
          data-kind="duplicate"
        >
          <Copy class={cn("size-3 shrink-0", MARK_TONE.duplicate)} />
        </span>
      </Tooltip.Trigger>
      <Tooltip.Content>
        <p>{t.Input.FilterOrderDuplicate()}</p>
      </Tooltip.Content>
    </Tooltip.Root>
  </Tooltip.Provider>
{/if}

{#if invalid}
  <Tooltip.Provider>
    <Tooltip.Root>
      <Tooltip.Trigger>
        <span
          role="img"
          class="inline-flex shrink-0"
          aria-label={invalidText}
          data-slot="filter-mark"
          data-kind="invalid"
        >
          <TriangleAlert class={cn("size-3 shrink-0", MARK_TONE.invalid)} />
        </span>
      </Tooltip.Trigger>
      <Tooltip.Content>
        <p>{invalidText}</p>
      </Tooltip.Content>
    </Tooltip.Root>
  </Tooltip.Provider>
{/if}

{#if misfit}
  {#if misfitInline}
    <!-- The mark is the trigger itself: an option of a listbox may not hold a
         button, so it takes the props of the trigger on the span -->
    <Tooltip.Provider>
      <Tooltip.Root>
        <Tooltip.Trigger>
          {#snippet child({ props })}
            <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
            <span
              {...props}
              role="img"
              class="inline-flex shrink-0"
              aria-label={t.Input.FilterRegexOutOfTable()}
              data-slot="filter-mark"
              data-kind="misfit"
              tabindex={-1}
            >
              <CircleQuestionMark class={cn("size-3 shrink-0", MARK_TONE.misfit)} />
            </span>
          {/snippet}
        </Tooltip.Trigger>
        <Tooltip.Content>
          <p>{t.Input.FilterRegexOutOfTable()}</p>
        </Tooltip.Content>
      </Tooltip.Root>
    </Tooltip.Provider>
  {:else}
    <Tooltip.Provider>
      <Tooltip.Root>
        <Tooltip.Trigger>
          <span
            role="img"
            class="inline-flex shrink-0"
            aria-label={t.Input.FilterRegexOutOfTable()}
            data-slot="filter-mark"
            data-kind="misfit"
          >
            <CircleQuestionMark class={cn("size-3 shrink-0", MARK_TONE.misfit)} />
          </span>
        </Tooltip.Trigger>
        <Tooltip.Content>
          <p>{t.Input.FilterRegexOutOfTable()}</p>
        </Tooltip.Content>
      </Tooltip.Root>
    </Tooltip.Provider>
  {/if}
{/if}
