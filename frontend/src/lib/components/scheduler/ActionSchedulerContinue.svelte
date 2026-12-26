<script lang="ts">
  import type { Snippet } from "svelte";
  import Play from "@lucide/svelte/icons/play";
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
              "flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border-2 border-primary/60 text-primary",
              disabled ? "cursor-not-allowed opacity-50" : "hover:border-primary",
            )}
            {onclick}
            {disabled}
          >
            {#if children}
              {@render children()}
            {:else}
              <!-- The ring is the button's own border-2: the same border the
                   outlined pill next to it draws, so the browser snaps and
                   paints both identically at any device pixel ratio. An svg
                   ring cannot match it: svg strokes keep their fractional
                   width and are anti-aliased, so 2 CSS px paints 2.5 device
                   px at 125% scaling while the pill's 2px border snaps down
                   to 2. The play glyph keeps the ~10px height the circle-play
                   icon drew inside that ring, in the pill label's color
                   (text-primary; only the border is primary/60, as on the
                   pill). -->
              <Play class="h-3 w-3 shrink-0" />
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
