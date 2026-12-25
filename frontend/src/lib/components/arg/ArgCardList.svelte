<script lang="ts">
  import { untrack } from "svelte";
  import { cardWidth } from "$lib/use/cardWidth.svelte";
  import { fastSmoothScroll, findScrollParent } from "$lib/use/scroll.svelte";
  import { elementSize, elementViewportSize } from "$lib/use/size.svelte";
  import { cn } from "$lib/utils";
  import type UIState from "$private/config/[config_name]/state.svelte";
  import type { DashboardEditEvent } from "../dashboard/dashboardEdit";
  import ArgCard from "./ArgCard.svelte";
  import type { CardData, InfoData, InputProps } from "./utils.svelte";

  type $props = {
    data: Record<string, CardData>;
    indicateCard?: string;
    ui?: UIState;
    handleEdit?: InputProps["handleEdit"];
    handleReset?: InputProps["handleReset"];
    handleMultiEdit?: (events: DashboardEditEvent[]) => void;
    handleCardReset?: (data: InfoData) => void;
    class?: string;
  };
  let {
    data = $bindable(),
    indicateCard,
    ui,
    handleEdit,
    handleReset,
    handleMultiEdit,
    handleCardReset,
    class: className,
  }: $props = $props();

  let containerSize = $state({ width: 0, height: 0 });
  const parentWidth = $derived(containerSize.width);

  // A reactive store for DOM element references.
  let groupElements = $state<Record<string, HTMLElement>>({});
  let flashingCard = $state("");

  // Effect to trigger flash
  $effect(() => {
    const target = ui?.flash_target;
    ui?.flash_trigger; // subscribe to trigger
    if (target) {
      // Restart animation if already flashing
      flashingCard = "";
      // Use requestAnimationFrame to ensure the class is removed before re-adding
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          flashingCard = target;
        });
      });
      // Clear after animation finishes (800ms)
      const timeout = setTimeout(() => {
        flashingCard = "";
      }, 800);
      return () => clearTimeout(timeout);
    }
  });

  let root: HTMLElement | null = $state(null);
  let scrollParent = $derived(findScrollParent(root) ?? undefined);

  const scrollHelper = fastSmoothScroll(() => scrollParent ?? null);
  let lastScrollTrigger = -1;

  // Effect to handle scrolling TO a card (when indicateCard is set from outside)
  $effect(() => {
    // This code runs whenever `ui.card_name`, `ui.scroll_trigger`, `indicateCard` or `groupElements` changes.
    const target = ui ? ui.card_name : indicateCard;
    const trigger = ui?.scroll_trigger; // subscribe to trigger

    if (target && groupElements[target] && root) {
      const element = groupElements[target];
      const parent = scrollParent;
      if (trigger === undefined) return;
      const isNavSwitchScroll = trigger < 0;

      if (parent) {
        // scroll-mt-6 is 1.5rem = 24px
        const top = element.offsetTop - 24;
        const isManual = trigger !== undefined && trigger !== lastScrollTrigger;
        lastScrollTrigger = trigger ?? -1;
        if (isManual) {
          // If nav is switched, scroll to top immediately, otherwise use smooth scroll
          const d = isNavSwitchScroll ? 0 : 250;
          scrollHelper.scrollTo(top, d);
        }
      } else {
        // Fallback
        element.scrollIntoView({
          block: "start",
          behavior: isNavSwitchScroll ? "instant" : "smooth",
        });
      }
    }
  });

  // Track visible size of each group in the viewport
  let groupViewportSizes = $state<Record<string, { width: number; height: number }>>({});
  // Track the full height of each card element, for the adaptive threshold
  let groupTotalHeights = $state<Record<string, number>>({});

  /**
   * Record the full height of a card element.
   *
   * The scroll indicator picks the first card whose visible height exceeds its
   * threshold: a full card is detected at 68px (card gap space-y-4 + card
   * bottom py-6 + last arg min-h-7 = 68px), while a folded bar is only about
   * 32px tall and would be skipped at a fixed 68px, so a card shorter than that
   * uses 3/4 of its own height instead.
   */
  function trackCardHeight(node: HTMLElement, key: string) {
    const observer = new ResizeObserver((entries) => {
      if (entries[0]) groupTotalHeights[key] = entries[0].contentRect.height;
    });
    observer.observe(node);
    return {
      update(newKey: string) {
        if (newKey !== key) {
          delete groupTotalHeights[key];
          key = newKey;
          observer.disconnect();
          observer.observe(node);
        }
      },
      destroy() {
        observer.disconnect();
      },
    };
  }

  // Synchronize indicateCard with groupViewportSizes
  $effect(() => {
    if (!ui) return;
    const keys = Object.keys(data || {});

    // calculate foundKey before early return of isScrolling, so groupViewportSizes[key] gets referenced in effect
    // Find the first group in the data order that shows more than its threshold:
    // 68px of a card, or 3/4 of a folded bar shorter than that
    const foundKey = keys.find((key) => {
      const visible = groupViewportSizes[key]?.height || 0;
      const total = groupTotalHeights[key] || 0;
      const threshold = total > 0 ? Math.min(68, total * 0.75) : 68;
      return visible > threshold;
    });

    // MUST untrack scrollHelper.isScrolling
    // when having multiple cards at list bottom, user clicks the last card,
    // if tracking scrollHelper.isScrolling, card_indicate will quickly switch to the card at viewport top instead of the clicked card
    if (untrack(() => scrollHelper.isScrolling)) return;

    // During a nav switch, the topic data of the target nav is loaded asynchronously.
    // Until the target card's group is mounted, groupViewportSizes still reflects the
    // previous nav with the old scroll position, and foundKey would point to a stale
    // card (e.g. the card clicked before the switch). Skip the update in that window
    // so card_indicate keeps the value set by setNav().
    if (untrack(() => !ui.card_scroll || !groupElements[ui.card_scroll])) return;

    if (foundKey) {
      untrack(() => {
        const card_scroll = ui.card_scroll;
        if (foundKey !== card_scroll) {
          ui.card_scroll = foundKey;
          ui.card_indicate = foundKey;
        }
      });
    }
  });

  // the width of the cards is the shared width of every card page, the rule
  // sits in cardWidth() (the config pages, the mod page, the settings page ...
  // all use it)
  const cardClass = $derived(cardWidth(parentWidth));

  /**
   * Token that expands a folded card when the user clicks it in the sidebar of
   * the same nav: the click bumps `ui.scroll_trigger` to a positive value and
   * names the card in `ui.card_name`. A nav switch or an auto-selected card
   * carries a negative trigger and expands nothing.
   */
  function autoExpandToken(cardKey: string): number {
    if (!ui) return 0;
    const trigger = ui.scroll_trigger;
    if (trigger < 0 || ui.card_name !== cardKey) return 0;
    return trigger;
  }
</script>

<div bind:this={root} use:elementSize={containerSize} class={cn("relative space-y-4", className)}>
  {#each Object.entries(data || {}) as [cardKey] (cardKey)}
    <div
      bind:this={groupElements[cardKey]}
      use:elementViewportSize={{
        onChange: (width, height) => {
          groupViewportSizes[cardKey] = { width, height };
        },
        root: scrollParent,
      }}
      use:trackCardHeight={cardKey}
      data-group-key={cardKey}
      class="scroll-mt-6"
    >
      <ArgCard
        bind:cardData={data[cardKey]}
        {parentWidth}
        {handleEdit}
        {handleReset}
        {handleMultiEdit}
        {handleCardReset}
        flashing={flashingCard === cardKey}
        autoExpand={autoExpandToken(cardKey)}
        class={cardClass}
      />
    </div>
  {/each}
</div>
