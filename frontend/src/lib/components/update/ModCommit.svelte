<script lang="ts">
  import Minus from "@lucide/svelte/icons/minus";
  import Plus from "@lucide/svelte/icons/plus";
  import { Button } from "$lib/components/ui/button";
  import { t } from "$lib/i18n";
  import { elementSize } from "$lib/use/size.svelte";
  import { cn } from "$lib/utils";
  import { type HistoryItem, prettyVersion } from "./utils";

  type $props = {
    item: HistoryItem;
  };
  let { item }: $props = $props();

  // whether the detail is expanded
  let expanded = $state(false);

  function toggleDetail() {
    expanded = !expanded;
  }

  function formatTime(time: number): string {
    return new Date(time * 1000).toLocaleString();
  }

  // The box of the title spans the column of the button, so it holds the same
  // width whether the button is shown or not, and a hidden copy of the title
  // measures the line it needs: neither measure the button is decided from
  // depends on the button, so showing it can not feed the decision back.
  let titleBox = $state({ width: 0, height: 0 });
  let titleLine = $state({ width: 0, height: 0 });
  // A title the column cuts shows the button too: the expanded row prints it
  // in full, so the description of a commit is never lost behind the ellipsis
  const expandable = $derived(Boolean(item.detail) || titleLine.width > titleBox.width);
</script>

<div>
  <!-- every commit is one row of the same height: the expand button of a
       commit that carries a detail is taller than its text, the row would
       grow with it and the list would look uneven. The rows carry no separator
       of their own: only the header of the table has one below it -->
  <div class="grid h-8 grid-cols-[var(--commit-cols)] items-center gap-x-2">
    <span class="truncate font-mono text-xs" title={item.version}>{prettyVersion(item.version)}</span>
    <span class="truncate text-sm" title={item.author}>{item.author}</span>
    <span class="truncate text-xs text-muted-foreground" title={formatTime(item.time)}>
      {formatTime(item.time)}
    </span>
    <!-- the title spans the column of the button, the hidden copy measures the
         room the whole line needs: the button takes its room back by padding
         the text once it is there. Both cells pin the first row: an automatic
         row would move the title under a button that shares its columns -->
    <div class="relative col-span-2 col-start-4 row-start-1 min-w-0" {@attach elementSize(titleBox)}>
      <span
        class="invisible absolute top-0 left-0 text-sm whitespace-nowrap"
        aria-hidden="true"
        {@attach elementSize(titleLine)}
      >
        {item.title}
      </span>
      <span class={cn("block truncate text-sm", expandable && "pr-10")} title={item.title}>
        {item.title}
      </span>
    </div>
    {#if expandable}
      <!-- the title above it is positioned (the probe lives in it) and paints
           over this row: the button keeps the top of the stack to stay clickable -->
      <div class="relative z-10 col-start-5 row-start-1 flex justify-end">
        <Button
          class="text-muted-foreground"
          variant="ghost"
          size="icon-sm"
          title={expanded ? t.Mod.CollapseDetail() : t.Mod.ExpandDetail()}
          onclick={toggleDetail}
        >
          {#if expanded}
            <Minus />
          {:else}
            <Plus />
          {/if}
        </Button>
      </div>
    {/if}
  </div>
  {#if expanded}
    <!-- the detail stands in the same grid as the row, so it keeps lining up
         with the author column while the columns shrink with the card -->
    <div class="grid grid-cols-[var(--commit-cols)] gap-x-2">
      <div class="col-span-4 col-start-2 mt-1 space-y-1 pb-2 text-sm text-muted-foreground">
        <div class="font-medium whitespace-pre-wrap">{item.title}</div>
        {#if item.detail}
          <div class="whitespace-pre-wrap">{item.detail}</div>
        {/if}
      </div>
    </div>
  {/if}
</div>
