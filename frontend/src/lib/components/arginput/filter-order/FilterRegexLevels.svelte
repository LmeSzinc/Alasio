<script lang="ts">
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import * as Select from "$lib/components/ui/select";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";
  import FilterItemMarks, { MARK_TONE } from "./FilterItemMarks.svelte";
  import { ANY_ITEM, type RegexLevel, type RegexValues, regexCandidates } from "./filterOrder";

  /**
   * The inline selects of one dt="filter-regex" row: one select per level.
   *
   * Every level offers "any" (the empty value) first, then the candidates of the
   * level for the current selection. The value the row already holds is offered
   * even when it is not a candidate anymore: a predicate that is not in the
   * table only never matches, it is not an error (the backend says the same).
   *
   * Such a value is marked twice, both times with the same question mark: in the
   * trigger, where it stays inert because the trigger itself has to open the
   * menu, and in the popup, where FilterItemMarks explains the value on hover.
   * The tooltip lives in that component only, never here.
   */
  type Props = {
    /** Levels of the arg, in the declared order */
    levels: RegexLevel[];
    /** Value of every level, an unset level is the empty string */
    values: RegexValues;
    /** Label of a level value, translated through option_i18n by the caller */
    label: (value: string) => string;
    /** Called with the level name and its new value, empty for "any" */
    onchange: (name: string, value: string) => void;
  };
  let { levels, values, label, onchange }: Props = $props();
</script>

{#each levels as level (level.name)}
  {const current = $derived(values[level.name] ?? "")}
  {const candidates = $derived(regexCandidates(level, values))}
  {const outOfTable = $derived(current !== "" && !candidates.includes(current))}
  {const options = $derived(outOfTable ? [current, ...candidates] : candidates)}
  <Select.Root
    type="single"
    value={current === "" ? ANY_ITEM : current}
    onValueChange={(next) => next && onchange(level.name, next === ANY_ITEM ? "" : next)}
  >
    <Select.Trigger
      size="sm"
      class="h-6! min-w-0 flex-1 gap-1 border-0 bg-accent px-1.5 py-0 text-xs shadow-none"
      aria-label={level.name}
    >
      <span
        class={cn(
          "min-w-0 flex-1 truncate text-left",
          current === "" && "text-muted-foreground",
          outOfTable && "text-blue",
        )}
        data-slot="filter-regex-trigger-label"
      >
        {current === "" ? t.Input.FilterOrderAny() : label(current)}
      </span>
      {#if outOfTable}
        <!-- Only a mark: the trigger is one click target, a tooltip of its own
             would fight the click that opens the menu -->
        <CircleQuestionMark
          class={cn("size-3 shrink-0", MARK_TONE.misfit)}
          aria-hidden="true"
          data-slot="filter-regex-out-of-table"
        />
      {/if}
    </Select.Trigger>
    <Select.Content>
      <Select.Group>
        <Select.Item value={ANY_ITEM} label={t.Input.FilterOrderAny()}>
          {t.Input.FilterOrderAny()}
        </Select.Item>
        {#each options as option (option)}
          {const optionLabel = $derived(label(option))}
          {const outOfTableOption = $derived(outOfTable && option === current)}
          <Select.Item value={option} label={optionLabel}>
            <span
              class={cn("min-w-0 flex-1 truncate", outOfTableOption && "text-blue")}
              data-slot="filter-regex-option-label"
            >
              {optionLabel}
            </span>
            {#if outOfTableOption}
              <!-- The value the table does not offer, with the reason on hover.
                   The mark is inline: an option of a listbox accepts no
                   interactive element of its own -->
              <FilterItemMarks misfit misfitInline />
            {/if}
          </Select.Item>
        {/each}
      </Select.Group>
    </Select.Content>
  </Select.Root>
{/each}
