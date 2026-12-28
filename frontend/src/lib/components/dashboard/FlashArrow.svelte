<script lang="ts">
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import { cn } from "$lib/utils";

  /**
   * The arrow a dashboard item shows on its dot while it flashes: a value that
   * grew sends an up arrow up from the bottom edge of the row, one that shrank
   * sends a down arrow down from the top edge, and either settles on the dot
   * and stays there for the rest of the flash.
   *
   * The travel is one CSS animation that holds its last frame (`fill-mode:
   * both`), so a mounted arrow sits on the dot by itself: the caller needs no
   * timer to stop the motion. Replaying it is remounting the element (`{#key}`
   * in DashboardItem), which is what an update landing mid-flight asks for.
   *
   * The travel clears the row on both ends: 3rem is 48px while the row is 54px
   * and the dot sits 12px below its top, and the row clips its own overflow, so
   * the arrow enters from the edge instead of appearing on top of the value
   * line.
   */
  let { direction, class: className }: { direction: "up" | "down"; class?: string } = $props();
</script>

<span
  class={cn("flash-arrow", direction === "up" ? "flash-arrow-up" : "flash-arrow-down", className)}
  aria-hidden="true"
>
  {#if direction === "up"}
    <ArrowUp class="h-3 w-3" strokeWidth={3} />
  {:else}
    <ArrowDown class="h-3 w-3" strokeWidth={3} />
  {/if}
</span>

<style>
  /* Load-bearing geometry, not decoration: the wrapper must not sit in a line
     box around the icon, or the row would grow by the leading and the arrow
     would leave the dot by that much. Own rules instead of utility classes, so
     the animation cannot break on a Tailwind content-scan miss. */
  .flash-arrow {
    display: block;
    line-height: 0;
    animation-duration: 0.32s;
    animation-timing-function: cubic-bezier(0.22, 1, 0.36, 1);
    animation-fill-mode: both;
  }

  .flash-arrow-up {
    animation-name: flash-arrow-up;
  }

  .flash-arrow-down {
    animation-name: flash-arrow-down;
  }

  /* A rise with a long tail: the arrow fades in on its way up and comes to
     rest on the dot instead of stopping dead. It starts small, like something
     arriving from outside the row. */
  @keyframes flash-arrow-up {
    0% {
      transform: translateY(3rem) scale(0.6);
      opacity: 0;
    }
    40% {
      opacity: 1;
    }
    100% {
      transform: translateY(0) scale(1);
      opacity: 1;
    }
  }

  /* The mirror of the rise, from above the row. */
  @keyframes flash-arrow-down {
    0% {
      transform: translateY(-3rem) scale(0.6);
      opacity: 0;
    }
    40% {
      opacity: 1;
    }
    100% {
      transform: translateY(0) scale(1);
      opacity: 1;
    }
  }

  /* The arrow carries the direction of an update: without the motion it still
     reads, so it simply stands on the dot. */
  @media (prefers-reduced-motion: reduce) {
    .flash-arrow {
      animation: none;
    }
  }
</style>
