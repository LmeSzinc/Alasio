<script lang="ts">
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CircleMinus from "@lucide/svelte/icons/circle-minus";
  import Cog from "@lucide/svelte/icons/cog";
  import { type I18nTextData, i18nTextToLines } from "$lib/components/arg/utils.svelte";
  import SafeBold from "$lib/components/aside/SafeBold.svelte";
  import { SidebarRowIndicator, sidebarRowClass } from "$lib/components/sidebar-accordion";
  import { Button } from "$lib/components/ui/button";
  import { cn } from "$lib/utils.js";

  let {
    name,
    active,
    scheduler,
    advanced = false,
    class: className,
    ...restprops
  }: {
    // The name of the card, one row or one entry per row
    name: I18nTextData;
    active: boolean;
    // Mark on the right for a task that can be enabled in the scheduler:
    // - true: the task is enabled, a translucent filled disc in the theme
    //   color with a hollow check mark inside
    // - false: the task is disabled, a faint filled disc in the muted color
    //   with a hollow minus inside
    // - undefined: not a task, or the state is not known, no mark
    scheduler?: boolean | undefined;
    // True when every setting of the card is behind its advanced toggle: the
    // row carries a blue cog left of the scheduler badge, the tone the advanced
    // setting wears everywhere else. The label keeps its normal style, the cog
    // alone marks the card: a weakened label would say the same thing twice.
    advanced?: boolean;
    onclick?: () => void;
    ondblclick?: () => void;
    class?: string;
  } = $props();
</script>

<Button
  variant="ghost"
  class={cn(
    // The box of a row of the sidebar accordion family: the metrics of the
    // family plus the state colors of a row of the nav. The label uses the
    // same metrics, so a card lines up with the entries and the groups above
    // it (see sidebar-accordion/row.ts). No w-full: the row is stretched by
    // the list it sits in, so the margins of the metrics inset it.
    "h-auto justify-start text-left hover:text-primary",
    sidebarRowClass,
    active
      ? "font-semibold text-primary hover:bg-card dark:hover:bg-card"
      : "font-medium text-foreground/80 hover:bg-card/80 dark:hover:bg-card",
  )}
  {...restprops}
>
  <SidebarRowIndicator {active} />
  <!--
    A name may have several lines: every line goes through SafeBold on its own,
    so it keeps the word wrapping and the bold/normal swap of a single line,
    and the lines stack because each call is a block of its own.
  -->
  <div class="flex w-full flex-col" data-slot="sidebar-label">
    {#each i18nTextToLines(name) as line}
      <SafeBold {active} text={line} />
    {/each}
  </div>
  {#if advanced}
    <!-- The cog of a card whose settings are all advanced, in the same size-4
         box as the scheduler badge so the badges of the rows line up. It stays
         on screen while the row is active: the mark of the card must not come
         and go with the scroll position. The blue tone is the one of the
         advanced badge on the rows of the card and of the toggle that reveals
         them (AdvancedBadge / CardEnable), so the mark reads as the same
         setting on both sides of the page; it carries the 70% of the enabled
         scheduler badge beside it (text-primary/70), a thin sky stroke at full
         strength would outshout the state mark of the row. -->
    <span data-slot="nav-advanced-cog" class="flex size-4 shrink-0 items-center justify-center" aria-hidden="true">
      <Cog class="size-3 text-blue/70" />
    </span>
  {/if}
  {#if scheduler !== undefined}
    {const Icon = $derived(scheduler ? CircleCheck : CircleMinus)}
    <!--
      The scheduler state of the card, a badge at the right end of the row.
      Every task carries a badge so the column tells tasks apart from plain
      entries; the symbol and the color tell whether it runs: a filled disc
      with a hollow check mark in a soft theme color when enabled, the same
      disc with a hollow minus in a faint muted color when disabled. Lucide
      has no filled circle-check or circle-minus, so the outline icon is
      filled through its circle child while its symbol stroke is painted with
      the surface color of the row (the accent of the group content, the card
      while the row is hovered), which reads as the symbol cut out of the
      disc. The circle drops its own stroke: at a translucent color the stroke
      composites over the fill and darkens a ring along the edge of the disc.
      The fixed size-4 box lines the badge up with the chevron (size-4) of
      the group trigger above it, which ends at the right padding of a row,
      so the two share a vertical center wherever the metrics put the edge.
    -->
    <span data-slot="nav-scheduler-badge" class="flex size-4 shrink-0 items-center justify-center" aria-hidden="true">
      <Icon
        strokeWidth={2.5}
        class={cn(
          "size-3 [&>circle]:fill-current [&>circle]:stroke-none [&>path]:stroke-accent group-hover/button:[&>path]:stroke-card",
          scheduler ? "text-primary/70" : "text-muted-foreground/25",
        )}
      />
    </span>
  {/if}
</Button>
