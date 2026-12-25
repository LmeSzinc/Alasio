<script lang="ts">
  import type { Snippet } from "svelte";
  import * as Card from "$lib/components/ui/card";
  import { cn } from "$lib/utils";
  import I18nText from "./I18nText.svelte";
  import type { I18nTextData } from "./utils.svelte";

  type Props = {
    /** Id of the card element, for aria-controls of a bar that expands it */
    id?: string;
    /**
     * Card title shown in the header, e.g. `t.DevTool.SystemTool()`.
     * The caller is responsible for resolving i18n text.
     * Supports i18n text or a list of lines, one line per row of the title.
     */
    title: I18nTextData;
    /**
     * Optional help text shown below the title as a card description.
     * Supports i18n text or a list of lines.
     */
    help?: I18nTextData;
    /**
     * Optional extra content rendered in the header below title/help,
     * e.g. the scheduler args of the settings page. Anything here takes part
     * in the header layout and moves the rows below it.
     */
    headerExtra?: Snippet;
    /**
     * Optional card-level layer, drawn over the whole card and out of the
     * layout flow, e.g. the enable badge in the top right corner.
     *
     * It is rendered as a direct child of the card root, never inside the
     * header: the header sets `container-type: inline-size` for its container
     * queries, which on older Chromium (Electron 22, Chromium 108) also makes
     * it the containing block of absolutely positioned descendants. An overlay
     * nested there would be positioned against the header box instead of the
     * card, i.e. pushed down by the card's top padding.
     */
    cardOverlay?: Snippet;
    /**
     * Card content, e.g. arg rows separated by `<hr />`.
     */
    children: Snippet;
    flashing?: boolean;
    class?: string;
  };
  let { id, title, help, headerExtra, cardOverlay, children, flashing = false, class: className }: Props = $props();
</script>

<Card.Root
  {id}
  class={cn("group/card neushadow relative mx-auto gap-0 border-none", flashing && "animate-flash-primary", className)}
>
  <!-- Group name and help -->
  <Card.Header class="flex flex-col gap-y-1.5">
    <!-- Group name -->
    <div class="flex w-full items-center justify-between gap-x-4">
      <Card.Title class="flex-1 text-2xl font-bold">
        <I18nText text={title} />
      </Card.Title>
    </div>
    {#if help}
      <Card.Description class="text-xs">
        <I18nText text={help} />
      </Card.Description>
    {/if}
    {#if headerExtra}
      {@render headerExtra()}
    {/if}
  </Card.Header>
  <!-- Card-level layer, see the cardOverlay prop -->
  {#if cardOverlay}
    {@render cardOverlay()}
  {/if}
  <!-- Group content -->
  <Card.Content class="arg-card-content flex flex-col gap-y-2 pt-2">
    {@render children()}
  </Card.Content>
</Card.Root>

<style>
  /* Hide the content area when a card has no group args, otherwise the 8px
     padding-top leaves a visible gap between the header and the card bottom */
  :global(.arg-card-content:empty) {
    display: none;
  }

  @keyframes flash-primary {
    0%,
    40%,
    80%,
    100% {
      outline-color: transparent;
    }
    20%,
    60% {
      outline-color: var(--primary);
    }
  }

  :global(.animate-flash-primary) {
    outline: 2px solid transparent;
    outline-offset: -2px;
    animation: flash-primary 0.8s ease-in-out;
    /* Ensure it doesn't take space */
    position: relative;
    z-index: 10;
  }
</style>
