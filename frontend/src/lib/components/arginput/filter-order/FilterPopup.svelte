<script lang="ts">
  import type { Active } from "@dnd-kit-svelte/core";
  import type { Snippet } from "svelte";
  import { toast } from "svelte-sonner";
  import GripVertical from "@lucide/svelte/icons/grip-vertical";
  import { type DndEndCallbackDetail, DndProvider, type DndRules, type DropIndicatorState } from "$lib/components/dnd";
  import { Button } from "$lib/components/ui/button";
  import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "$lib/components/ui/dialog";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";
  import { belowDragBand } from "$lib/window/dragRegion.svelte";

  /**
   * The shell of every ordered filter editor: the dialog, its title row, the
   * drag and drop provider, the row overlay and the footer buttons.
   *
   * The editors only own their draft: they hand over the body (one entry with
   * the drop indicator) and the `dirty` / `blocked` state, and the save, the
   * cancel and the reset behave the same for all of them. A cancel with a
   * changed draft says so with a toast, the reset replaces the whole arg through
   * the single-arg reset of the backend and closes the dialog.
   */
  type Props = {
    open?: boolean;
    /** Title of the dialog, a text of multiple lines is flattened by the caller */
    title: string;
    /** True when the draft differs from the value, only a dirty draft is saved */
    dirty?: boolean;
    /** True when the draft can not be saved, e.g. an invalid or a repeated item */
    blocked?: boolean;
    /** Which active row types each column accepts */
    dndRules: DndRules;
    onDndEnd: (detail: DndEndCallbackDetail) => void;
    /** Commits the draft, called only when it is dirty and not blocked */
    onSave: () => void;
    /** Resets the whole arg to its default value */
    onReset?: () => void;
    /** The body of the dialog, the rows read the drop indicator from it */
    children: Snippet<[{ dropIndicator: DropIndicatorState }]>;
    /**
     * Extra classes of the body wrapper, the bottom margin to the footer.
     *
     * The shell spaces the title, the body and the footer with the margins of
     * the body instead of a gap on the dialog. The bottom margin lives in the
     * default of this prop, not in the base classes, so a value passed by an
     * editor replaces it as a whole instead of merging with an `sm:` variant it
     * would have to repeat (e.g. a body that ends in its own add row).
     */
    bodyClass?: string;
    /**
     * The body of the import / export view, absent when the editor has none.
     *
     * It replaces the body and the footer of the dialog while it is open: the
     * text page has its own footer (back / confirm), and the save of the order
     * view must not be reachable from it. `close` returns to the order view
     * without closing the dialog.
     */
    textPage?: Snippet<[{ close: () => void }]>;
    /** The label of the row being dragged, shown in the drag overlay */
    overlayLabel: (item: string) => string;
  };

  /** The bottom margin of the body to the footer, the default of `bodyClass` */
  const BODY_MARGIN = "mb-3 sm:mb-6";
  let {
    open = $bindable(false),
    title,
    dirty = false,
    blocked = false,
    dndRules,
    onDndEnd,
    onSave,
    onReset,
    children,
    textPage = undefined,
    bodyClass = BODY_MARGIN,
    overlayLabel,
  }: Props = $props();

  /** Which view of the dialog is on screen */
  let mode = $state<"order" | "text">("order");

  $effect(() => {
    // Every open starts on the order view, an unfinished text page is abandoned
    if (!open) mode = "order";
  });

  function save() {
    if (blocked) return;
    if (dirty) onSave();
    open = false;
  }

  function cancel() {
    if (dirty) {
      toast.info(t.Input.FilterOrderReverted(), { duration: 2000 });
    }
    open = false;
  }

  function resetDefault() {
    onReset?.();
    open = false;
  }

  // Every close request that comes from the dialog itself (escape, overlay
  // click, close button) is a cancel; saving closes the dialog programmatically,
  // which does not pass through here
  function onOpenChange(next: boolean) {
    if (!next) cancel();
  }

  // The dialog is centred below the drag band of the desktop client, so its
  // title row stays clickable instead of sitting under the window drag strip
  const band = $derived(belowDragBand());
</script>

<Dialog bind:open {onOpenChange}>
  <!-- The dnd provider sits OUTSIDE the dialog content on purpose: the content
       is a fixed, transform-centered box, and the drag overlay of the provider
       is portaled to the document root, so neither the overlay nor the drop
       math is positioned against that box -->
  <DndProvider orientation="vertical" {dndRules} {onDndEnd}>
    {#snippet children({ dropIndicator }: { dropIndicator: DropIndicatorState })}
      <!-- The base class centres the dialog in the viewport; `top` and
           `max-height` move it below the drag band of the desktop client.
           The title, the body and the buttons are spaced by the margins of the
           body instead of a gap here: an editor whose body ends in an add row
           can tighten its own bottom margin (see `bodyClass`) without touching
           the distance to the title, and the default gap of the base class is
           taken out so it can not add space on top of those margins -->
      <DialogContent
        class="flex h-[640px] flex-col gap-0 sm:max-w-[720px]"
        style="top: {band.top}; max-height: {band.maxHeight};"
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        {#if mode === "order"}
          <div data-slot="filter-dialog-body" class={cn("mt-3 flex min-h-0 flex-1 flex-col sm:mt-6", bodyClass)}>
            {@render children({ dropIndicator })}
          </div>
          <!-- A narrow dialog splits the footer into a two column grid: import /
               export and reset share one row, cancel and save the next, so no
               button is stretched over the whole width. From `sm` on the footer
               returns to the row layout of its default (flex-col-reverse on a
               narrow screen would get in the way of the grid). -->
          <DialogFooter class="grid grid-cols-2 gap-2 sm:flex sm:flex-row">
            <div
              class={cn(
                "col-span-2 grid gap-2 sm:col-auto sm:mr-auto sm:flex sm:flex-wrap sm:items-center",
                textPage && "grid-cols-2",
              )}
            >
              {#if textPage}
                <!-- Both clipboard actions and the back button of the text page
                     share one width: each stacks the other label invisibly in
                     the same grid cell, so its width is the wider of the two
                     labels and switching between the views does not move the
                     footer row -->
                <Button variant="outline" data-slot="filter-order-import-export" onclick={() => (mode = "text")}>
                  <span class="grid place-items-center">
                    <span class="col-start-1 row-start-1">{t.Input.FilterOrderImportExport()}</span>
                    <span class="invisible col-start-1 row-start-1" aria-hidden="true" data-slot="button-reserve">
                      {t.Input.FilterOrderBackToOrder()}
                    </span>
                  </span>
                </Button>
              {/if}
              <Button variant="ghost" onclick={resetDefault}>{t.Input.FilterOrderResetDefault()}</Button>
            </div>
            <Button variant="outline" class="min-w-20" onclick={cancel}>{t.Input.Cancel()}</Button>
            <Button class="min-w-20" onclick={save} disabled={blocked}>{t.Input.Save()}</Button>
          </DialogFooter>
        {:else if textPage}
          <!-- The text page ends in its own footer (back / confirm), so the body
               must not add the bottom margin of the order view: below those
               buttons it would be that margin plus the padding of the dialog,
               and the action row would float off the bottom edge -->
          <div data-slot="filter-dialog-body" class="mt-3 flex min-h-0 flex-1 flex-col sm:mt-6">
            {@render textPage({ close: () => (mode = "order") })}
          </div>
        {/if}
      </DialogContent>
    {/snippet}

    {#snippet dragOverlay({ active }: { active: Active | null })}
      {#if active}
        <div
          data-slot="filter-drag-overlay"
          class="flex w-64 items-center gap-x-1.5 rounded-md border bg-popover px-2 py-1.5 text-sm shadow-xl"
        >
          <GripVertical class="size-4 text-muted-foreground" />
          <span class="truncate">
            {overlayLabel(String((active.data as { item?: string } | undefined)?.item ?? ""))}
          </span>
        </div>
      {/if}
    {/snippet}
  </DndProvider>
</Dialog>
