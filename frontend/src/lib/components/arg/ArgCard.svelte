<script lang="ts">
  import { formatToLocal, tzOffset } from "../arginput/dateutils.svelte";
  import DashboardEdit from "../dashboard/DashboardEdit.svelte";
  import PrettyValue from "../dashboard/PrettyValue.svelte";
  import TimeTail from "../dashboard/TimeTail.svelte";
  import type { DashboardEditEvent } from "../dashboard/dashboardEdit";
  import AdvancedCardBar from "./AdvancedCardBar.svelte";
  import Arg from "./Arg.svelte";
  import ArgGroupCard from "./ArgGroupCard.svelte";
  import CardEnable from "./CardEnable.svelte";
  import LayoutHorizontalLike from "./LayoutHorizontalLike.svelte";
  import {
    type ArgData,
    type CardData,
    type InfoData,
    type InputProps,
    cardIsFullyAdvanced,
    dashboardExpandedEntries,
    getAdvancedLevel,
    getDashboardPairText,
    isArgModified,
    isGroupModified,
    visibleEntries,
  } from "./utils.svelte";

  type Props = {
    cardData: CardData;
    parentWidth: number;
    handleEdit: InputProps["handleEdit"];
    handleReset: InputProps["handleReset"];
    handleMultiEdit?: (events: DashboardEditEvent[]) => void;
    handleCardReset?: (data: InfoData) => void;
    flashing?: boolean;
    class?: string;
  };
  let {
    cardData = $bindable(),
    parentWidth,
    handleEdit,
    handleReset,
    handleMultiEdit,
    handleCardReset,
    flashing = false,
    class: className,
  }: Props = $props();

  const Info = $derived(cardData?._info);
  const SchedulerRest = $derived.by(() => {
    const { Enable, NextRun, ...rest } = cardData?.Scheduler || {};
    return rest;
  });
  const Groups = $derived.by(() => {
    const { _info, Scheduler, ...rest } = cardData || {};
    return rest;
  });

  let isAdvanced = $state(false);

  /**
   * True when a group holds an arg behind the advanced toggle: the rows of a
   * normal group, and the rows a dashboard group expands into the card below
   * its summary row.
   */
  function hasAdvancedRow(groupData: Record<string, ArgData>): boolean {
    return Object.entries(groupData).some(([key, arg]) => !key.startsWith("_") && getAdvancedLevel(arg) > 0);
  }

  /**
   * True when the card holds an arg behind the advanced toggle: the scheduler
   * args, the rows of the normal groups, the rows a dashboard group expands
   * into the card, and the summary row of a dashboard group. A group of
   * {nav}.args.yaml declares its level as a shorthand, the rows already carry
   * the level in the generated config (the summary row of a dashboard group is
   * the generated `_info` row).
   */
  const hasAdvanced = $derived.by(() => {
    for (const groupData of Object.values(Groups)) {
      const info = groupData._info as ArgData | undefined;
      if (info?.dashboard) {
        if (getAdvancedLevel(info) > 0) return true;
        if (info.dashboard_expand === true && hasAdvancedRow(groupData)) return true;
        continue;
      }
      if (hasAdvancedRow(groupData)) return true;
    }
    return Object.values(SchedulerRest).some((arg) => getAdvancedLevel(arg) > 0);
  });

  /**
   * A card whose every setting is advanced folds into a bar while the toggle
   * is closed; a changed level 1 row brings the card back, and a changed value
   * still never hides behind the toggle.
   */
  const isFullyAdvanced = $derived(cardIsFullyAdvanced(cardData));
  const isFolded = $derived(isFullyAdvanced && !isAdvanced && !flashing);

  // A double click on the card in the sidebar expands it before the flash
  $effect(() => {
    if (flashing && isFullyAdvanced) isAdvanced = true;
  });

  /**
   * Whether the summary row of a dashboard group is on screen. A dashboard
   * group keeps its summary row, and expands its args below it while the group
   * declares `dashboard_expand`. A level 1 summary shows while an arg of the
   * group differs from its default, the defaults are the ones the rows carry
   * since the level reached them too.
   */
  function summaryRowVisible(info: ArgData, groupData: Record<string, ArgData>): boolean {
    const level = getAdvancedLevel(info);
    if (level === 0 || isAdvanced) return true;
    return level === 1 && isGroupModified(groupData);
  }

  const SchedulerRows = $derived(visibleEntries(SchedulerRest, isAdvanced));
</script>

{#if isFolded}
  <AdvancedCardBar
    title={Info?.name ?? Info?.group ?? ""}
    controlsId={Info?.card}
    {flashing}
    class={className}
    onclick={() => (isAdvanced = true)}
  />
{:else}
  <ArgGroupCard id={Info?.card} title={Info?.name || "UnknownGroupName"} help={Info?.help} {flashing} class={className}>
    {#snippet headerExtra()}
      <!-- Other scheduler args -->
      {#if SchedulerRows.length > 0}
        <div class="flex w-full flex-col gap-y-1">
          {#each SchedulerRows as [argKey]}
            <Arg bind:data={cardData.Scheduler[argKey]} {parentWidth} {handleEdit} {handleReset} {isAdvanced} />
          {/each}
        </div>
      {/if}
    {/snippet}
    {#snippet cardOverlay()}
      <!-- The enable badge and the scheduled run float over the card corner: a
           card-level layer, kept out of the header so it anchors on the card
           instead of the header box on browsers that make a size container the
           containing block of absolutely positioned descendants. -->
      <CardEnable bind:cardData {handleEdit} {handleReset} {handleCardReset} bind:isAdvanced {hasAdvanced} />
    {/snippet}
    <!-- Group args -->
    {#each Object.entries(Groups) as [groupKey, groupData]}
      {const info = $derived(groupData._info as ArgData | undefined)}
      {const dashboardType = $derived(info?.dashboard ?? "")}
      <!-- A dashboard group keeps its args in the dialog, unless it declares
           `dashboard_expand`: the card then shows its settings below the summary row -->
      {const expanded = $derived(dashboardType !== "" && info?.dashboard_expand === true)}
      {const pairText = $derived(dashboardType === "Planner" ? getDashboardPairText(groupData) : "")}
      <!-- The exact time behind the relative tail of a dashboard group, as the
           time of a record reads in its edit dialog -->
      {const timeTitle = $derived(groupData.Time ? `${formatToLocal(groupData.Time.value)} ${tzOffset}` : undefined)}
      <!-- A group whose rows are all behind the advanced toggle keeps no
           separator of its own while the toggle is closed -->
      {const rows = $derived(
        dashboardType
          ? expanded
            ? dashboardExpandedEntries(groupData, isAdvanced)
            : []
          : visibleEntries(groupData, isAdvanced),
      )}
      {#if dashboardType ? summaryRowVisible(info as ArgData, groupData) : rows.length > 0}
        <hr />
        {#if dashboardType}
          <!-- Dashboard: one summary row, every editable arg lives in the dialog
               of the edit button, the settings also in rows while it is expanded.
               The value line carries the time of the record as its tail, the way
               a dashboard item carries its name (see TimeTail):
                 "8654 - 5m ago" -> "8654 - 5..." -> "8654" -> "86..."
               The value does not yield to the time (`max-w-full shrink-0`), the
               tail gives up its room first, and `h-6` plus `overflow-hidden`
               clips away the second flex line the tail wraps onto when the row
               runs out of room. -->
          <!-- The pair summary of a Planner is a line of its own under the value:
               a group without one keeps no bottom row at all -->
          {#snippet pairLine()}
            <div class="truncate text-xs text-muted-foreground" title={pairText}>{pairText}</div>
          {/snippet}
          <LayoutHorizontalLike data={groupData._info as ArgData} PlaceholderSnippet={pairText ? pairLine : undefined}>
            {#snippet InputSnippet()}
              <!-- The record editor sits right of the value: its dialog edits every
                   editable arg of the group (see dashboardFields) as one batch -->
              <div class="flex w-full min-w-0 items-center gap-x-1">
                <div
                  class="flex h-6 min-w-0 flex-1 flex-wrap content-start items-baseline gap-1 overflow-hidden text-left"
                >
                  <PrettyValue data={groupData} variant="primary" class="max-w-full shrink-0" />
                  {#if groupData.Time}
                    <TimeTail
                      time={groupData.Time.value}
                      title={timeTitle}
                      class="text-[0.8em] text-muted-foreground"
                    />
                  {/if}
                </div>
                <DashboardEdit data={groupData} {handleEdit} {handleMultiEdit} />
              </div>
            {/snippet}
          </LayoutHorizontalLike>
          {#if expanded && rows.length > 0}
            <div class="flex flex-col gap-y-1.5">
              {#each rows as [argKey]}
                <Arg bind:data={cardData[groupKey][argKey]} {parentWidth} {handleEdit} {handleReset} {isAdvanced} />
              {/each}
            </div>
          {/if}
        {:else}
          <!-- Normal group -->
          <div class="flex flex-col gap-y-1.5">
            {#each rows as [argKey]}
              <Arg bind:data={cardData[groupKey][argKey]} {parentWidth} {handleEdit} {handleReset} {isAdvanced} />
            {/each}
          </div>
        {/if}
      {/if}
    {/each}
  </ArgGroupCard>
{/if}
