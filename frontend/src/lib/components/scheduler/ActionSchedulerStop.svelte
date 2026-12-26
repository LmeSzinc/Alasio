<script lang="ts">
  import type { Snippet } from "svelte";
  import CirclePause from "@lucide/svelte/icons/circle-pause";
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
                   outlined stop pill next to it draws, so the browser snaps
                   and paints both identically at any device pixel ratio. An
                   svg ring cannot match it: svg strokes keep their fractional
                   width and are anti-aliased, so 2 CSS px paints 2.5 device
                   px at 125% scaling while the pill's 2px border snaps down
                   to 2. The pause glyph is lucide's circle-pause cropped to
                   its middle: viewBox "8 7 8 10" shows the two lines at
                   x=10/14, y=9..15 and cuts the icon's own ring away (it
                   spans radius 2..22), the button border is our ring. At
                   1.4px per unit (an 11.2px box) strokeWidth 1 draws the
                   same 1.4px lines the uncropped 28px icon did (28px / 24
                   * 1.2 = 1.4px per unit): 9.8px tall, 5.6px apart. The
                   5.6px spacing is 7 device px at 125% scaling, an integer,
                   so both bars sit on the same subpixel phase and carry the
                   same anti-aliasing, where an odd fractional spacing made
                   one bar crisp on its outer edge and soft on the inner one
                   while the other bar mirrored it. The glyph takes the pill
                   label's color (text-primary; only the border is
                   primary/60, as on the pill). -->
              <CirclePause viewBox="8 7 8 10" strokeWidth="1" class="h-3.5 w-[11.2px] shrink-0" />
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
