<script lang="ts">
  import type { Snippet } from "svelte";
  import X from "@lucide/svelte/icons/x";
  import * as Tooltip from "$lib/components/ui/tooltip";
  import { cn } from "$lib/utils";

  let {
    children,
    onclick,
    disabled,
    title,
    class: className,
  }: {
    children?: Snippet;
    onclick?: (e: Event) => void;
    disabled?: boolean;
    title: string;
    class?: string;
  } = $props();
</script>

<div class={className}>
  <Tooltip.Provider>
    <Tooltip.Root {disabled}>
      <Tooltip.Trigger>
        {#snippet child({ props })}
          <button
            {...props}
            class={cn(
              "flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border-2 border-destructive/60 text-destructive/80",
              disabled ? "cursor-not-allowed opacity-50" : "hover:border-destructive hover:text-destructive",
            )}
            {onclick}
            {disabled}
          >
            {#if children}
              {@render children()}
            {:else}
              <!-- The ring is the button's own border-2, shared with the
                   other round buttons of the card: the browser snaps and
                   paints it like the outlined pill's border at any device
                   pixel ratio, where an svg circle stroke would keep its
                   fractional width (2.5 device px at 125% scaling against
                   the snapped 2). The cross is lucide's own x, no rotation of
                   a plus needed, sized to the ~10px the circle-x icon drew
                   inside its ring. The ring takes the 60% border of the
                   outlined buttons; the cross sits at destructive/80, a
                   touch lighter than the full-color pause and play glyphs
                   because the red reads heavier at the same ink. Hover
                   brings both the ring and the cross to full destructive. -->
              <X class="h-4 w-4 shrink-0" />
            {/if}
          </button>
        {/snippet}
      </Tooltip.Trigger>
      <Tooltip.Content>
        {title}
      </Tooltip.Content>
    </Tooltip.Root>
  </Tooltip.Provider>
</div>
