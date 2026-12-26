<script lang="ts">
  import { type DropIndicatorState } from "$lib/components/dnd";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";
  import FilterItem from "./FilterItem.svelte";
  import FilterItemMarks from "./FilterItemMarks.svelte";
  import FilterRegexLevels from "./FilterRegexLevels.svelte";
  import FilterRegexPreview from "./FilterRegexPreview.svelte";
  import type { RegexLevel, RegexValues } from "./filterOrder";

  /**
   * How many rows of the list are prepared with the dialog
   *
   * The first rows of a filter are certainly on screen when the dialog opens,
   * preparing them up front means the rows the user looks at first never show
   * as plain text. Everything below is prepared by `visibleOnce`, when it comes
   * to the screen.
   */
  const EAGER_ROWS = 12;

  /**
   * One row of the dt="filter-regex" editor
   *
   * The row frame (element, drag registration, position, drop line, buttons) is
   * FilterItem.svelte; this component decides what the middle of the row edits.
   *
   * Every row starts with the output preview: the item as it would be stored,
   * right after the grip, as wide as one level select. The selects that follow
   * it read the translated labels, so the preview is where the composed string
   * can be checked.
   *
   * A command carries no level, and an item the pattern can not read can not be
   * rendered as selects: the preview is the whole item of such a row.
   *
   * A row of a long filter mounts as the boxes of its level values and turns
   * into its selects once it is on screen (see `visibleOnce`): the selects of
   * one row cost more than the row itself, and a filter of a hundred rows is
   * opened far more often than the rows of its end are read.
   */
  type Props = {
    /** The drag identity of the row, rows are addressed by index */
    rowId: string;
    /** The item value, as stored */
    item: string;
    /** 0-based position in the list */
    index: number;
    /** Length of the list, for the down button of the last row */
    count: number;
    /** Levels of the arg, in the declared order */
    levels: RegexLevel[];
    /** Level values of the item, null for a command or an undecodable item */
    values: RegexValues | null;
    /** The label of a command or of an undecodable item */
    text: string;
    /** True when the item is one of the commands declared by the arg */
    command?: boolean;
    /** True when the item is not decoded by the pattern */
    invalid?: boolean;
    /** True when the item decodes but a level value is outside its table */
    misfit?: boolean;
    /** True for the item of this row repeated from an earlier row */
    duplicate?: boolean;
    /** Label of a level value, translated through option_i18n by the caller */
    label: (value: string) => string;
    /** Called with the level name and its new value, empty for "any" */
    onLevelChange: (name: string, value: string) => void;
    dropIndicator?: DropIndicatorState | null;
    onMoveUp?: () => void;
    onMoveDown?: () => void;
    onRemove?: () => void;
  };
  let {
    rowId,
    item,
    index,
    count,
    levels,
    values,
    text,
    command = false,
    invalid = false,
    misfit = false,
    duplicate = false,
    label,
    onLevelChange,
    dropIndicator = null,
    onMoveUp,
    onMoveDown,
    onRemove,
  }: Props = $props();

  // The selects of the row are built once the row is on screen, an item that is
  // not a level predicate never gets them at all
  // svelte-ignore state_referenced_locally
  let hydrated = $state(index < EAGER_ROWS);
  const showLevels = $derived(values !== null && hydrated);
</script>

<FilterItem
  {rowId}
  {item}
  {index}
  {count}
  label={text}
  {dropIndicator}
  onVisible={() => (hydrated = true)}
  {onMoveUp}
  {onMoveDown}
  {onRemove}
>
  <!-- The preview is the first column, the width of one level select. The marks
       of the row pin to the right edge of that column, so a row reads
       "item [?] level level" and the selects keep their own columns -->
  <div class="flex min-w-0 flex-1 items-center gap-1">
    <FilterRegexPreview {item} {invalid} {duplicate} {misfit} />
    {#if duplicate || invalid || misfit}
      <FilterItemMarks {duplicate} {invalid} invalidText={t.Input.FilterRegexUndecodable()} {misfit} />
    {/if}
  </div>
  {#if showLevels && values !== null}
    <FilterRegexLevels {levels} {values} {label} onchange={onLevelChange} />
  {:else if values !== null}
    <!-- A row that is not prepared yet: one plain box per level, in the place
         and the size of its selects. A single label would read as a second copy
         of the preview (a level predicate starts with its own full text), and
         the frame before the selects arrive would look like a different row.
         The boxes take the same widths, so the row never reflows. -->
    {#each levels as level (level.name)}
      {const value = $derived(values[level.name] ?? "")}
      <span
        class="flex h-6 min-w-0 flex-1 items-center rounded-md bg-accent px-1.5 text-xs"
        data-slot="filter-regex-level"
      >
        <span class={cn("min-w-0 flex-1 truncate text-left", value === "" && "text-muted-foreground")}>
          {value === "" ? t.Input.FilterOrderAny() : label(value)}
        </span>
      </span>
    {/each}
  {:else}
    <!-- A command or an unreadable item has no select to edit. One empty box
         takes the place and the width of every level: the box carries the
         horizontal padding of a select trigger, which is what enters the flex
         base of the column, so the item column ends where it ends on a row
         with selects and the marks of both rows line up.

         A command shows its translated name in the first level column, the
         same way a level value always shows its label even when the translation
         equals the stored value: the raw command stays in the preview, the
         label is plain text without a pill background, and the remaining
         columns keep the same alignment. -->
    {#each levels.length > 0 ? levels : [null] as level, index (level?.name ?? "level-gap")}
      {#if command && index === 0}
        <span data-slot="filter-regex-command" title={text} class="flex h-6 min-w-0 flex-1 items-center px-1.5 text-xs">
          <span class="min-w-0 flex-1 truncate text-left" data-slot="filter-regex-command-label">
            {text}
          </span>
        </span>
      {:else}
        <span aria-hidden="true" class="min-w-0 flex-1 px-1.5" data-slot="filter-regex-level-gap"></span>
      {/if}
    {/each}
  {/if}
</FilterItem>
