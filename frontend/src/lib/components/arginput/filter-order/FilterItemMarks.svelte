<script lang="ts">
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import Copy from "@lucide/svelte/icons/copy";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import * as Tooltip from "$lib/components/ui/tooltip";
  import { t } from "$lib/i18n";

  /**
   * The marks of a row: a repeated item, an item that is not legal anymore, and
   * an item whose level values are outside the candidate tables.
   *
   * A row may carry any of them, so the flags are the whole contract. This is
   * the one place a mark explains itself: every caller that shows a mark as a
   * target of its own (a row, an option of a level select) gets the icon, its
   * colour and its tooltip from here.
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
          <Copy class="size-3 shrink-0 text-amber-600 dark:text-amber-400" />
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
          <TriangleAlert class="size-3 shrink-0 text-destructive" />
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
              <CircleQuestionMark class="size-3 shrink-0 text-sky-600 dark:text-sky-400" />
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
            <CircleQuestionMark class="size-3 shrink-0 text-sky-600 dark:text-sky-400" />
          </span>
        </Tooltip.Trigger>
        <Tooltip.Content>
          <p>{t.Input.FilterRegexOutOfTable()}</p>
        </Tooltip.Content>
      </Tooltip.Root>
    </Tooltip.Provider>
  {/if}
{/if}
