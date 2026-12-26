<script lang="ts">
  import { useDraggable, useDroppable } from "@dnd-kit-svelte/core";
  import { fromAction } from "svelte/attachments";
  import Copy from "@lucide/svelte/icons/copy";
  import FilePenLine from "@lucide/svelte/icons/file-pen-line";
  import GripVertical from "@lucide/svelte/icons/grip-vertical";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { type DropIndicatorState, Indicator } from "$lib/components/dnd";
  import { Button } from "$lib/components/ui/button";
  import { t } from "$lib/i18n";

  export type Config = {
    name: string;
    mod: string;
    gid: number;
    iid: number;
    extra: string;
    id: number;
  };

  type Props = {
    config: Config;
    dropIndicator?: DropIndicatorState | null;
    onCopy?: (config: Config) => void;
    onRename?: (config: Config) => void;
    onDelete?: (config: Config) => void;
  };
  let { config, dropIndicator = null, onCopy, onRename, onDelete }: Props = $props();

  const dndData = $derived({
    id: config.id,
    data: { type: "item", config: config },
  });
  // svelte-ignore state_referenced_locally
  const { attributes, listeners, isDragging, setNodeRef: setDraggableNode } = useDraggable(dndData);
  // svelte-ignore state_referenced_locally
  const { setNodeRef: setDroppableNode } = useDroppable(dndData);

  // Compute the indicator specifically for this item.
  const indicator = $derived(dropIndicator?.targetId === config.id ? dropIndicator.position : null);

  // Config management
  function handleCopy(event: Event) {
    event.stopPropagation();
    onCopy?.(config);
  }
  function handleRename(event: Event) {
    event.stopPropagation();
    onRename?.(config);
  }
  function handleDelete(event: Event) {
    event.stopPropagation();
    onDelete?.(config);
  }
</script>

<div
  {@attach fromAction<HTMLElement>(setDraggableNode)}
  {@attach fromAction<HTMLElement>(setDroppableNode)}
  data-dragging={isDragging.current}
  class="drag-placeholder relative rounded-md"
>
  <div
    class="group flex h-14 items-center rounded-md border bg-card p-2 text-card-foreground shadow-sm transition-shadow hover:shadow-md"
  >
    <div
      {...listeners.current}
      {...attributes.current}
      class="flex h-full cursor-grab items-center px-2 text-muted-foreground active:cursor-grabbing"
    >
      <GripVertical class="h-5 w-5" />
    </div>
    <div class="grow font-mono text-sm">{config.name}</div>
    <div class="ml-4 rounded bg-secondary px-2 py-1 text-xs text-secondary-foreground">
      {config.mod}
    </div>

    <!-- Action buttons -->
    <div class="ml-2 flex items-center gap-1">
      <!-- Rename -->
      <Button variant="ghost" size="sm" class="h-8 w-8 p-0" onclick={handleRename} title={t.ConfigScan.RenameConfig()}>
        <FilePenLine class="h-4 w-4" />
      </Button>
      <!-- Copy -->
      <Button variant="ghost" size="sm" class="h-8 w-8 p-0" onclick={handleCopy} title={t.ConfigScan.CopyConfig()}>
        <Copy class="h-4 w-4" />
      </Button>
      <!-- Delete -->
      <Button
        variant="ghost"
        size="sm"
        class="h-8 w-8 p-0 text-destructive hover:text-destructive"
        onclick={handleDelete}
        title={t.ConfigScan.DeleteConfig()}
      >
        <Trash2 class="h-4 w-4" />
      </Button>
    </div>
  </div>
  <!-- Display drop indicator based on props -->
  {#if indicator === "top"}
    <Indicator edge="top" />
  {:else if indicator === "bottom"}
    <Indicator edge="bottom" />
  {/if}
</div>
