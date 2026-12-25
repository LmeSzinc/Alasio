<script lang="ts">
  import { DndContext } from "@dnd-kit-svelte/core";
  import type { Snippet } from "svelte";
  import type { DropIndicatorState } from "$lib/components/dnd";
  import { registerDropHandler } from "$lib/test-utils/dndStub";

  type Props = {
    children: Snippet<[{ dropIndicator: DropIndicatorState }]>;
    dragOverlay?: Snippet<[{ active: any }]>;
    onDndEnd: (detail: any) => void;
    orientation?: "horizontal" | "vertical";
    dndRules?: Record<string, string[]>;
  };

  let { children, onDndEnd }: Props = $props();

  $effect(() => {
    registerDropHandler((active, over, position) => {
      // Like the real provider, report the drop from a microtask
      queueMicrotask(() => onDndEnd({ active, over, position }));
    });
    return () => registerDropHandler(null);
  });
</script>

<DndContext>
  {@render children({ dropIndicator: { targetId: null, position: "top" } })}
</DndContext>
