<script lang="ts">
  import type { Snippet } from "svelte";
  import * as Card from "$lib/components/ui/card";
  import { cn } from "$lib/utils";

  let {
    title,
    desc,
    children,
    class: className,
  }: {
    title: string;
    desc: string;
    children?: Snippet;
    class?: string;
  } = $props();
</script>

<!-- The card is centered over the dot-grid background decoration, matching
     the frontend look. Fixed height so the setup and loading pages share the
     same card geometry: the children fill the remaining area. -->
<div class="dotbg flex h-full items-center justify-center bg-background p-8 text-foreground">
  <Card.Root class={cn("neushadow flex h-96 w-135 flex-col items-center gap-8 border-none p-8", className)}>
    <div class="flex w-full flex-col items-center gap-1.5">
      <h1 class="text-2xl font-bold tracking-tight">{title}</h1>
      <p class="text-sm text-muted-foreground">{desc}</p>
    </div>
    <div class="flex min-h-0 w-full flex-1 flex-col items-center justify-center">
      {@render children?.()}
    </div>
  </Card.Root>
</div>
