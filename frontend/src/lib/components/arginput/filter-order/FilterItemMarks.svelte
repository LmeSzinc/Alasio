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
   * Every mark is a small icon with a tooltip, and a row may carry any of them,
   * so the flags are the whole contract. The icons keep their own colour and
   * label: a repeat is amber (the item is legal, its position is not), an
   * invalid item is the destructive colour, and an out-of-table item is a
   * question (it is a legal item that never matches).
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
  };
  let {
    duplicate = false,
    invalid = false,
    invalidText = t.Input.FilterOrderInvalid(),
    misfit = false,
  }: Props = $props();
</script>

{#if duplicate}
  <Tooltip.Provider>
    <Tooltip.Root>
      <Tooltip.Trigger>
        <span role="img" class="inline-flex shrink-0" aria-label={t.Input.FilterOrderDuplicate()}>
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
        <span role="img" class="inline-flex shrink-0" aria-label={invalidText}>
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
  <Tooltip.Provider>
    <Tooltip.Root>
      <Tooltip.Trigger>
        <span role="img" class="inline-flex shrink-0" aria-label={t.Input.FilterRegexOutOfTable()}>
          <CircleQuestionMark class="size-3 shrink-0 text-sky-600 dark:text-sky-400" />
        </span>
      </Tooltip.Trigger>
      <Tooltip.Content>
        <p>{t.Input.FilterRegexOutOfTable()}</p>
      </Tooltip.Content>
    </Tooltip.Root>
  </Tooltip.Provider>
{/if}
