<script lang="ts">
  import StaticDatetime from "../arginput/StaticDatetime.svelte";
  import DashboardEdit from "../dashboard/DashboardEdit.svelte";
  import PrettyValue from "../dashboard/PrettyValue.svelte";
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
    getAdvancedLevel,
    getDashboardPairText,
    isArgModified,
    isGroupModified,
  } from "./utils.svelte";

  type Props = {
    cardData: CardData;
    parentWidth: number;
    handleEdit: InputProps["handleEdit"];
    handleReset: InputProps["handleReset"];
    handleMultiEdit?: (events: DashboardEditEvent[]) => void;
    handleCardReset?: (data: InfoData) => void;
    flashing?: boolean;
    /**
     * Token that bumps when the user clicks this card in the sidebar of the
     * same nav: a card folded into AdvancedCardBar expands.
     */
    autoExpand?: number;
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
    autoExpand = 0,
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
   * True when the card holds an arg behind the advanced toggle: the scheduler
   * args, the rows of the normal groups and the summary row of a dashboard
   * group. A group of {nav}.args.yaml declares its level as a shorthand, the
   * rows already carry the level in the generated config (the summary row of a
   * dashboard group is the generated `_info` row).
   */
  const hasAdvanced = $derived.by(() => {
    for (const groupData of Object.values(Groups)) {
      const info = groupData._info as ArgData | undefined;
      if (info?.dashboard) {
        if (getAdvancedLevel(info) > 0) return true;
        continue;
      }
      if (Object.entries(groupData).some(([key, arg]) => !key.startsWith("_") && getAdvancedLevel(arg) > 0))
        return true;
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

  // A click on the card in the sidebar of the same nav expands the folded card
  $effect(() => {
    if (autoExpand > 0 && isFullyAdvanced) isAdvanced = true;
  });
  // A double click on the card in the sidebar expands it before the flash
  $effect(() => {
    if (flashing && isFullyAdvanced) isAdvanced = true;
  });

  /**
   * Entries of a group as displayed.
   *
   * A level 2 row waits for the toggle. A level 1 row is on screen as well while
   * its value differs from the default: a change the user made must not hide
   * behind the toggle. The meta rows start with "_" and are no entries.
   */
  function visibleEntries(groupData: Record<string, ArgData>) {
    return Object.entries(groupData).filter(([key, arg]) => {
      if (key.startsWith("_")) return false;
      const level = getAdvancedLevel(arg);
      if (level === 0 || isAdvanced) return true;
      return level === 1 && isArgModified(arg);
    });
  }

  /**
   * Whether the summary row of a dashboard group is on screen. A dashboard
   * group shows no arg row: its generated `_info` row is its only row and
   * carries the level of the group. A level 1 summary shows while an arg of
   * the group differs from its default, the defaults are the ones the rows
   * carry since the level reached them too.
   */
  function summaryRowVisible(info: ArgData, groupData: Record<string, ArgData>): boolean {
    const level = getAdvancedLevel(info);
    if (level === 0 || isAdvanced) return true;
    return level === 1 && isGroupModified(groupData);
  }

  const SchedulerRows = $derived(visibleEntries(SchedulerRest));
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
      {@const info = groupData._info as ArgData | undefined}
      {@const dashboardType = info?.dashboard ?? ""}
      {@const pairText = dashboardType === "Planner" ? getDashboardPairText(groupData) : ""}
      <!-- A group whose rows are all behind the advanced toggle keeps no
           separator of its own while the toggle is closed -->
      {@const rows = dashboardType ? [] : visibleEntries(groupData)}
      {#if dashboardType ? summaryRowVisible(info as ArgData, groupData) : rows.length > 0}
        <hr />
        {#if dashboardType}
          <!-- Dashboard: one summary row, every editable arg lives in the dialog -->
          <LayoutHorizontalLike data={groupData._info as ArgData}>
            {#snippet InputSnippet()}
              <!-- The record editor sits right of the value: its dialog edits every
                   editable arg of the group (see dashboardFields) as one batch -->
              <div class="flex w-full min-w-0 items-center gap-x-1">
                <PrettyValue data={groupData} variant="primary" class="min-w-0 flex-1 text-left" />
                <DashboardEdit data={groupData} {handleEdit} {handleMultiEdit} />
              </div>
            {/snippet}
            {#snippet PlaceholderSnippet()}
              <div class="flex flex-col gap-y-0.5">
                {#if pairText}
                  <div class="truncate text-xs text-muted-foreground" title={pairText}>{pairText}</div>
                {/if}
                {#if groupData.Time}
                  <StaticDatetime data={groupData.Time} class="justify-start" />
                {/if}
              </div>
            {/snippet}
          </LayoutHorizontalLike>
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
