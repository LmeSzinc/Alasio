<script lang="ts">
  import { type ArgData, getArgName, i18nTextToOneLine, useArgValue } from "$lib/components/arg/utils.svelte";
  import { type DndEndCallbackDetail } from "$lib/components/dnd";
  import { t } from "$lib/i18n";
  import { scrollToEnd } from "$lib/use/scroll.svelte";
  import FilterImportExport from "./FilterImportExport.svelte";
  import FilterOrderColumn from "./FilterOrderColumn.svelte";
  import FilterOrderGroupHeader from "./FilterOrderGroupHeader.svelte";
  import FilterOrderItem from "./FilterOrderItem.svelte";
  import FilterPopup from "./FilterPopup.svelte";
  import {
    type DropTarget,
    type FilterOrderItem as FilterOrderItemValue,
    SECONDARY_SEPARATOR,
    appendItem,
    composeOption,
    duplicateIndexes,
    hasOptionGroup,
    hasSecondary as hasSecondaryDt,
    insertRow,
    isGrouped as isGroupedDt,
    isOptionGroup as isOptionGroupDt,
    isSelectGroup,
    isTwoLevel,
    moveItem,
    moveRow,
    primaryOf,
    removeAt,
    sameList,
    splitOption,
    validItems,
  } from "./filterOrder";

  /**
   * The transfer-like editor of dt="filter-order" (see
   * doc/2026-10-03_filter-order.md §3.2).
   *
   * Every edit only touches the local `draft`; the value is committed through
   * `onSave` when the user presses save with a changed order. The dialog shell,
   * the footer buttons and the "edits discarded" toast of a cancel live in
   * FilterPopup.svelte, shared with the other filter editors.
   *
   * The reset button is not a draft operation: it resets the whole arg to its
   * default through `onReset` (the single-arg reset of the backend, the same
   * as the reset button of dt=input) and closes the dialog, the draft has no
   * meaning once the value was replaced.
   */
  type Props = {
    open?: boolean;
    data: ArgData;
    value: FilterOrderItemValue[];
    onSave: (next: FilterOrderItemValue[]) => void;
    onReset?: () => void;
  };
  let { open = $bindable(false), data, value, onSave, onReset }: Props = $props();

  const arg = $derived(useArgValue<FilterOrderItemValue[]>(data));
  // Dialog title is a heading of one row, so a name of multiple lines is flattened
  const displayName = $derived(i18nTextToOneLine(getArgName(data)));

  // Working copy, only save commits it
  let draft = $state<FilterOrderItemValue[]>([]);
  // Secondary option chosen for a primary item of the unused column of a
  // filter-order-select, by primary item. The choice survives the row moving to
  // the selected column and back, so the editor stays where the user left it.
  let unusedChoices = $state<Record<string, string>>({});
  let wasOpen = $state(false);
  $effect.pre(() => {
    // Initialize the draft when the dialog opens; an external change of
    // `value` while it is open must not overwrite the pending edits
    if (open && !wasOpen) {
      draft = [...value];
      unusedChoices = {};
    }
    wasOpen = open;
  });

  /**
   * True once the dialog is on screen, the rows are mounted after that
   *
   * A filter value holds dozens of rows and every row registers itself as a
   * draggable and a droppable, so mounting them all before the dialog is
   * painted makes the click on the edit button wait for the whole list. The
   * shell of the dialog is painted first, the rows join it on the next frame,
   * the same as the dt="filter-regex" editor does (FilterRegexDialog.svelte).
   */
  let rowsReady = $state(false);
  $effect(() => {
    if (!open) {
      rowsReady = false;
      return;
    }
    const frame = requestAnimationFrame(() => (rowsReady = true));
    return () => cancelAnimationFrame(frame);
  });

  // The unused column is the rest of "option", it always follows the option
  // order, so a drag inside it has no visual effect. With secondary options
  // the column lists the primary items, a primary that is in the order (with
  // any secondary option) is not offered again.
  const options = $derived(Array.isArray(data.option) ? data.option : []);
  const optionDict = $derived(data.option_dict ?? {});
  const displayGroups = $derived(data.option_group ?? {});
  // The dt alone tells the editor what an item is, the shape of the option
  // fields is not a hint any more
  const dt = $derived(data.dt);
  const twoLevel = $derived(isTwoLevel(dt));
  const hasSecondary = $derived(hasSecondaryDt(dt));
  const grouped = $derived(isGroupedDt(dt));
  const optionGroup = $derived(isOptionGroupDt(dt));
  const displayGrouped = $derived(hasOptionGroup(dt));
  const selectGroup = $derived(isSelectGroup(dt));
  const optionCommand = $derived(Array.isArray(data.option_command) ? data.option_command.map(String) : []);
  const valid = $derived(validItems(options, optionDict, dt, optionCommand));

  /**
   * The primary item of a row: the item itself when the arg declares no
   * secondary options, because such an item is never split. A plain item may
   * hold the level separator ("Fleet-1"), so splitting it would read the wrong
   * primary and offer used items again.
   */
  function primaryOfRow(item: FilterOrderItemValue): string {
    return twoLevel ? primaryOf(String(item)) : String(item);
  }

  const usedPrimaries = $derived(new Set(draft.map(primaryOfRow)));
  const unused = $derived(options.filter((item) => !usedPrimaries.has(String(item))));

  /**
   * One block of the unused column of a filter-order-pair: a bare item, or a
   * group of the entries of one primary item. The group header carries how
   * many of its entries are already selected, and stays when all of them are
   * (the count reads "0/n") so the column never loses an item it once showed.
   */
  type UnusedBlock =
    | { kind: "item"; key: string; value: string; label: string }
    | {
        kind: "group";
        key: string;
        label: string;
        /** Pairs still unused, the rows below the header */
        remaining: number;
        total: number;
        rows: { value: string; label: string }[];
      };

  /**
   * The unused column of a filter-order-pair, in the option order: an item
   * without secondary options is a bare row, an item with them is a group.
   * Every row shows the whole entry ("RetrofitT1-dd"), not just its secondary
   * option: the row is the identity of the value, so it has to read the same as
   * the row of the selected column it becomes after a drag.
   *
   * A fully used group keeps its header and drops its rows, so the count is
   * still visible; only a group without any pair is left out.
   *
   * The count is "remaining/total": the column lists what is left to pick, so a
   * fully used group reads "0/3" rather than "3/3".
   */
  const unusedBlocks = $derived.by<UnusedBlock[]>(() => {
    if (!grouped) return [];
    const used = new Set(draft.map(String));
    const blocks: UnusedBlock[] = [];
    for (const item of options) {
      const primary = String(item);
      const secondaries = optionDict[primary];
      if (secondaries && secondaries.length > 0) {
        const rows = secondaries
          .map((secondary) => composeOption(primary, String(secondary)))
          .filter((value) => !used.has(value))
          .map((value) => ({ value, label: fullLabelOf(value) }));
        blocks.push({
          kind: "group",
          key: primary,
          label: arg.getLabel(primary),
          remaining: rows.length,
          total: secondaries.length,
          rows,
        });
      } else if (!used.has(primary)) {
        blocks.push({ kind: "item", key: primary, value: primary, label: arg.getLabel(primary) });
      }
    }
    // The command group is only shown when the arg declares option_command, and it keeps
    // its header when all of them are used
    if (optionCommand.length > 0) {
      const rows = optionCommand
        .filter((command) => !used.has(command))
        .map((command) => ({ value: command, label: arg.getLabel(command) }));
      blocks.push({
        kind: "group",
        key: "\u0000command",
        label: t.Input.FilterOrderCommands(),
        remaining: rows.length,
        total: optionCommand.length,
        rows,
      });
    }
    return blocks;
  });

  /**
   * One row of a display group block of the unused column of a
   * filter-order-group or filter-order-select-group.
   *
   * A primary row of a filter-order-select-group carries the secondary option
   * chosen in the row, like the flat unused row of a filter-order-select. An
   * option row is the value itself, which covers the options of a
   * filter-order-group and its commands.
   */
  type DisplayRow =
    | {
        kind: "primary";
        key: string;
        value: string;
        label: string;
        secondary: string | null;
        secondaries: string[];
      }
    | { kind: "option"; key: string; value: string; label: string };

  /**
   * One display group of the unused column: the header is the group name of
   * "option_group", the rows are the unused members of the group. The header
   * keeps its "remaining/total" count when every member is selected.
   */
  type DisplayBlock = {
    key: string;
    label: string;
    remaining: number;
    total: number;
    rows: DisplayRow[];
  };

  /**
   * The unused column of a filter-order-group or filter-order-select-group,
   * grouped by "option_group". The group order and the order inside a group are
   * the declaration order; the group names never enter the value.
   */
  const displayBlocks = $derived.by<DisplayBlock[]>(() => {
    if (!displayGrouped) return [];
    const used = selectGroup ? usedPrimaries : new Set(draft.map(String));
    const blocks: DisplayBlock[] = [];
    for (const [groupName, members] of Object.entries(displayGroups)) {
      const list = Array.isArray(members) ? members.map(String) : [];
      if (selectGroup) {
        const rows: DisplayRow[] = list
          .filter((primary) => !used.has(primary))
          .map((primary) => ({
            kind: "primary" as const,
            key: primary,
            value: unusedValue(primary),
            label: arg.getLabel(primary),
            secondary: unusedSecondaryOf(primary),
            secondaries: optionDict[primary] ?? [],
          }));
        blocks.push({
          key: groupName,
          label: arg.getLabel(groupName),
          remaining: rows.length,
          total: list.length,
          rows,
        });
      } else {
        const rows: DisplayRow[] = list
          .filter((option) => !used.has(option))
          .map((option) => ({ kind: "option" as const, key: option, value: option, label: arg.getLabel(option) }));
        blocks.push({
          key: groupName,
          label: arg.getLabel(groupName),
          remaining: rows.length,
          total: list.length,
          rows,
        });
      }
    }
    // The command group of a filter-order-group is its last display group; a
    // filter-order-select-group has no commands
    if (!selectGroup && optionCommand.length > 0) {
      const rows: DisplayRow[] = optionCommand
        .filter((command) => !used.has(command))
        .map((command) => ({ kind: "option" as const, key: command, value: command, label: arg.getLabel(command) }));
      blocks.push({
        key: "\u0000command",
        label: t.Input.FilterOrderCommands(),
        remaining: rows.length,
        total: optionCommand.length,
        rows,
      });
    }
    return blocks;
  });

  /**
   * True for an item that is in the order but not a legal item anymore: its
   * primary item or its secondary option was removed from the yaml, or a
   * primary that declares secondary options is stored bare.
   */
  function isInvalid(item: FilterOrderItemValue): boolean {
    if (twoLevel || optionGroup) return !valid.has(String(item));
    return options.length > 0 && !options.includes(item);
  }

  /**
   * Label of a whole item, the translated secondary option after the level
   * separator like the stored value ("PlateT4-gun"). A row itself shows its
   * primary item and the selector next to it, the drag overlay has room for
   * the whole item.
   */
  function fullLabelOf(item: FilterOrderItemValue): string {
    if (!twoLevel) return arg.getLabel(item);
    const [primary, secondary] = splitOption(String(item));
    if (secondary === null) return arg.getLabel(primary);
    return `${arg.getLabel(primary)}${SECONDARY_SEPARATOR}${arg.getLabel(secondary)}`;
  }

  /** The secondary options the primary item of a row declares, empty when the
   * datatype has no editable secondary option */
  function secondariesOf(item: FilterOrderItemValue): string[] {
    return hasSecondary ? (optionDict[primaryOfRow(item)] ?? []) : [];
  }

  /**
   * The secondary option shown by a row of the unused column: the option chosen
   * in the row, or the first declared option until the user picks one. Null
   * when the primary item declares no secondary option.
   */
  function unusedSecondaryOf(primary: string): string | null {
    if (!hasSecondary) return null;
    const secondaries = optionDict[primary] ?? [];
    if (secondaries.length === 0) return null;
    const chosen = unusedChoices[primary];
    if (chosen !== undefined && secondaries.some((option) => String(option) === chosen)) return chosen;
    return String(secondaries[0]);
  }

  /**
   * The value a row of the unused column adds to the order: the primary item
   * composed with the secondary option the row shows selected. A datatype
   * without an editable secondary option adds the row as it is.
   */
  function unusedValue(item: FilterOrderItemValue): string {
    if (!hasSecondary) return String(item);
    return composeOption(String(item), unusedSecondaryOf(String(item)));
  }

  /** The secondary option the row carries, null when it carries none */
  function secondaryOf(item: FilterOrderItemValue): string | null {
    return hasSecondary ? splitOption(String(item))[1] : null;
  }

  /** True when the row carries a secondary option that is not declared anymore */
  function isSecondaryInvalid(item: FilterOrderItemValue): boolean {
    const secondary = secondaryOf(item);
    return hasSecondary && secondary !== null && !secondariesOf(item).includes(secondary);
  }

  const hasInvalid = $derived(draft.some((item) => isInvalid(item)));

  /**
   * A stored value may repeat an item. Only the later occurrences are marked:
   * the first one is where the item belongs, so blaming it would point at the
   * row the user most likely wants to keep. The repeat is not a bad item, it is
   * an unreadable position, and the backend rejects the value on save, so the
   * editor blocks saving as it does for an invalid item.
   */
  const duplicated = $derived(duplicateIndexes(draft.map(String)));
  const hasDuplicate = $derived(duplicated.size > 0);
  const blocked = $derived(hasInvalid || hasDuplicate);

  const isDirty = $derived(!sameList(draft, value));

  const dndRules = { selected: ["item"], unused: ["item"] };

  // The scroll port of the selected column, so a row added at the end can be
  // brought into view: a list longer than the dialog would otherwise take the
  // new row without any sign that it was added
  let selectedViewport = $state<HTMLElement | null>(null);

  function labelOf(item: FilterOrderItemValue): string {
    // A row of a filter-order-select shows its primary item, the secondary option
    // has its own selector. A row of a filter-order-pair shows the whole entry,
    // a row of a filter-order-group shows the option itself.
    if (hasSecondary) return arg.getLabel(primaryOf(String(item)));
    if (grouped) return fullLabelOf(item);
    return arg.getLabel(item);
  }

  /**
   * Row operations are index based, never value based: a stored value may
   * repeat an item, and removing / moving "the item" would then hit the first
   * occurrence and leave the row the user clicked untouched.
   */
  function onMoveUp(index: number) {
    draft = moveItem(draft, index, -1);
  }

  function onMoveDown(index: number) {
    draft = moveItem(draft, index, 1);
  }

  /** Keep the secondary option of a row that leaves the order */
  function rememberSecondary(item: FilterOrderItemValue) {
    if (!hasSecondary) return;
    const [primary, secondary] = splitOption(String(item));
    if (secondary === null) return;
    unusedChoices = { ...unusedChoices, [primary]: secondary };
  }

  function onRemove(index: number) {
    const item = draft[index];
    if (item !== undefined) rememberSecondary(item);
    draft = removeAt(draft, index);
  }

  /** A row added from the unused column, the row already carries the value it adds */
  function onAdd(item: FilterOrderItemValue) {
    draft = appendItem(draft, item);
    // The row is appended at the end, which may be out of sight
    void scrollToEnd(selectedViewport);
  }

  /** Choose the secondary option a row of the unused column adds with */
  function onUnusedSecondaryChange(primary: string, next: string) {
    unusedChoices = { ...unusedChoices, [primary]: next };
  }

  /** Replace the secondary option of a row, the position of the row is kept */
  function onSecondaryChange(index: number, next: string) {
    const item = draft[index];
    if (item === undefined) return;
    const nextItem = composeOption(primaryOfRow(item), next);
    if (nextItem === item) return;
    draft = [...draft.slice(0, index), nextItem, ...draft.slice(index + 1)];
  }

  /**
   * A drop addresses rows by index, never by value: a stored value may repeat
   * an item, and dragging one of two equal rows has to move only that row.
   *
   * A row of the unused column carries the value it adds: the primary item of a
   * filter-order-select is composed with the secondary option chosen in the row,
   * the same as adding it with the plus button.
   */
  function onDndEnd({ active, over, position }: DndEndCallbackDetail) {
    if (!active || !over) return;
    const activeData = active.data as { item?: string; index?: number } | undefined;
    const source = activeData?.index;
    const overData = over.data as { type?: string; container?: boolean; index?: number } | undefined;
    const at = position === "top" ? "top" : "bottom";

    let target: DropTarget;
    if (overData?.type === "unused") {
      // Anywhere in the unused column removes the row from the order
      target = { kind: "unused" };
    } else if (overData?.type === "selected") {
      target = overData.container
        ? { kind: "selected", position: at }
        : { kind: "selected", index: overData.index, position: at };
    } else {
      return;
    }

    if (source !== undefined) {
      const item = draft[source];
      if (target.kind === "unused" && item !== undefined) rememberSecondary(item);
      draft = moveRow(draft, source, target);
      return;
    }
    const item = String(activeData?.item ?? "");
    if (!item) return;
    draft = insertRow(draft, item, target);
  }
</script>

<FilterPopup
  bind:open
  title={displayName}
  dirty={isDirty}
  {blocked}
  {dndRules}
  {onDndEnd}
  onSave={() => onSave([...draft])}
  {onReset}
  overlayLabel={(item) => fullLabelOf(item)}
>
  {#snippet textPage({ close })}
    <FilterImportExport
      value={draft}
      {isInvalid}
      onImport={(next) => {
        draft = next;
        close();
      }}
      onBack={close}
    />
  {/snippet}

  {#snippet children({ dropIndicator })}
    <div class="grid min-h-0 flex-1 grid-cols-2 gap-4">
      <!-- Selected: the user order, every row carries the up / down /
           remove buttons, dragging is an alternative to them -->
      <div data-slot="filter-order-column" data-column="selected" class="flex min-h-0 min-w-0 flex-col gap-y-1.5">
        <div class="border-b border-border pb-1.5 text-xs font-medium text-muted-foreground">
          {t.Input.FilterOrderSelected()}
        </div>
        <FilterOrderColumn column="selected" bind:viewport={selectedViewport}>
          {#if draft.length === 0}
            <div class="flex min-h-16 items-center justify-center px-2 text-center text-xs text-muted-foreground">
              {t.Input.FilterOrderSelectedEmpty()}
            </div>
          {:else if !rowsReady}
            <!-- The list is filled on the frame after the dialog opens, so the
                 click that opens it is not spent on the whole list -->
          {:else}
            <!-- The key carries the index: a repeated item is a legal row to
                 show (the value is blocked until one of its rows is
                 dropped), but two equal items can not share a key -->
            {#each draft as item, index (`${index}\u0000${item}`)}
              <FilterOrderItem
                rowId={String(index)}
                {item}
                column="selected"
                {index}
                count={draft.length}
                {dropIndicator}
                invalid={isInvalid(item)}
                duplicate={duplicated.has(index)}
                label={labelOf(item)}
                secondary={secondaryOf(item)}
                secondaries={secondariesOf(item)}
                secondaryInvalid={isSecondaryInvalid(item)}
                reserveSecondary={hasSecondary}
                secondaryLabel={(value) => arg.getLabel(value)}
                onSecondaryChange={(next) => onSecondaryChange(index, next)}
                onMoveUp={() => onMoveUp(index)}
                onMoveDown={() => onMoveDown(index)}
                onRemove={() => onRemove(index)}
              />
            {/each}
          {/if}
        </FilterOrderColumn>
      </div>

      <!-- Unused: the rest of "option", its order is always the option
           order, a drop on it only removes the item from the order -->
      <div data-slot="filter-order-column" data-column="unused" class="flex min-h-0 min-w-0 flex-col gap-y-1.5">
        <div class="border-b border-border pb-1.5 text-xs font-medium text-muted-foreground">
          {t.Input.FilterOrderUnused()}
        </div>
        <FilterOrderColumn column="unused">
          {#if displayGrouped}
            {#if displayBlocks.length === 0}
              <div class="flex min-h-16 items-center justify-center px-2 text-center text-xs text-muted-foreground">
                {t.Input.FilterOrderUnusedEmpty()}
              </div>
            {:else if !rowsReady}
              <!-- The rows follow the shell, see the selected column -->
            {:else}
              <!-- Every block is one display group of "option_group" in the
                   declared order: a non-draggable header plus its unused
                   members; a fully used group keeps its 0/n header -->
              {#each displayBlocks as block (block.key)}
                <FilterOrderGroupHeader label={block.label} remaining={block.remaining} total={block.total} />
                {#each block.rows as row (row.key)}
                  {#if row.kind === "primary"}
                    <FilterOrderItem
                      rowId={`unused-${row.key}`}
                      item={row.value}
                      column="unused"
                      label={row.label}
                      secondary={row.secondary}
                      secondaries={row.secondaries}
                      reserveSecondary={hasSecondary}
                      secondaryLabel={(option) => arg.getLabel(option)}
                      onSecondaryChange={(next) => onUnusedSecondaryChange(row.key, next)}
                      onAdd={() => onAdd(row.value)}
                    />
                  {:else}
                    <FilterOrderItem
                      rowId={`unused-${row.key}`}
                      item={row.value}
                      column="unused"
                      label={row.label}
                      onAdd={() => onAdd(row.value)}
                    />
                  {/if}
                {/each}
              {/each}
            {/if}
          {:else if grouped}
            {#if unusedBlocks.length === 0}
              <div class="flex min-h-16 items-center justify-center px-2 text-center text-xs text-muted-foreground">
                {t.Input.FilterOrderUnusedEmpty()}
              </div>
            {:else if !rowsReady}
              <!-- The rows follow the shell, see the selected column -->
            {:else}
              <!-- Every block is one primary item of "option", in the option
                   order: a bare row when it declares no secondary options, a
                   non-draggable header plus its unused pairs when it does -->
              {#each unusedBlocks as block (block.key)}
                {#if block.kind === "group"}
                  <FilterOrderGroupHeader label={block.label} remaining={block.remaining} total={block.total} />
                  {#each block.rows as row (row.value)}
                    <FilterOrderItem
                      rowId={`unused-${row.value}`}
                      item={row.value}
                      column="unused"
                      label={row.label}
                      onAdd={() => onAdd(row.value)}
                    />
                  {/each}
                {:else}
                  <FilterOrderItem
                    rowId={`unused-${block.value}`}
                    item={block.value}
                    column="unused"
                    label={block.label}
                    onAdd={() => onAdd(block.value)}
                  />
                {/if}
              {/each}
            {/if}
          {:else if unused.length === 0}
            <div class="flex min-h-16 items-center justify-center px-2 text-center text-xs text-muted-foreground">
              {t.Input.FilterOrderUnusedEmpty()}
            </div>
          {:else if !rowsReady}
            <!-- The rows follow the shell, see the selected column -->
          {:else}
            {#each unused as item (item)}
              {const secondaries = $derived(hasSecondary ? (optionDict[String(item)] ?? []) : [])}
              {const secondary = $derived(unusedSecondaryOf(String(item)))}
              {const value = $derived(unusedValue(item))}
              <FilterOrderItem
                rowId={`unused-${item}`}
                item={value}
                column="unused"
                label={labelOf(item)}
                {secondary}
                {secondaries}
                reserveSecondary={hasSecondary}
                secondaryLabel={(option) => arg.getLabel(option)}
                onSecondaryChange={(next) => onUnusedSecondaryChange(String(item), next)}
                onAdd={() => onAdd(value)}
              />
            {/each}
          {/if}
        </FilterOrderColumn>
      </div>
    </div>
  {/snippet}
</FilterPopup>
