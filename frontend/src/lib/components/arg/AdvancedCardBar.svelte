<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Cog from "@lucide/svelte/icons/cog";
  import { cn } from "$lib/utils";
  import { type I18nTextData, i18nTextToOneLine } from "./utils.svelte";

  /**
   * Folded bar of a card whose every setting is advanced.
   *
   * While the advanced settings are closed such a card shows nothing but this
   * bar instead of the card: the whole row is the button that expands the card
   * (the toggle of the expanded card closes it again). It keeps the width of
   * the card column, and draws a dashed frame instead of the card surface so a
   * page of them still reads as a list of placeholders, not empty cards.
   */
  type Props = {
    /** Title of the card, one line (a text of multiple lines is joined) */
    title: I18nTextData;
    /** Id of the card the bar expands, for aria-controls */
    controlsId?: string;
    flashing?: boolean;
    class?: string;
    onclick?: () => void;
  };
  let { title, controlsId, flashing = false, class: className, onclick }: Props = $props();
</script>

<button
  type="button"
  data-slot="advanced-card-bar"
  class={cn(
    "mx-auto flex h-8 w-full items-center gap-x-2 rounded-lg border border-dashed border-muted-foreground/40 bg-transparent px-3 text-sm text-muted-foreground transition-colors hover:border-foreground/60 hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary",
    flashing && "animate-flash-primary",
    className,
  )}
  aria-expanded="false"
  aria-controls={controlsId}
  {onclick}
>
  <Cog class="size-3.5 shrink-0" aria-hidden="true" />
  <span class="min-w-0 flex-1 truncate text-left">{i18nTextToOneLine(title)}</span>
  <ChevronDown class="size-4 shrink-0" aria-hidden="true" />
</button>
