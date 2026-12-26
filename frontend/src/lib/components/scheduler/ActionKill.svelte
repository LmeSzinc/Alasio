<script lang="ts">
  import type { Snippet } from "svelte";
  import { cn } from "$lib/utils";

  // The button shows its own name as its label, so it carries no tooltip: one
  // repeating the visible text is noise. The icon-only actions
  // (ActionSchedulerStop / ActionSchedulerContinue / ActionCancelResume) keep
  // theirs, there the tooltip is the only place the name shows.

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
  <button
    type="button"
    class={cn(
      "h-6.5 w-full cursor-pointer rounded-full",
      "flex items-center justify-center",
      "border-2 border-primary/60 text-sm text-primary",
      disabled ? "cursor-not-allowed opacity-50" : "hover:border-primary",
    )}
    {onclick}
    {disabled}
  >
    {#if children}
      {@render children?.()}
    {:else}
      {title}
    {/if}
  </button>
</div>
