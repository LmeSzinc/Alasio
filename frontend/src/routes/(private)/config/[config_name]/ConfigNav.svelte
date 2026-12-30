<script lang="ts">
  import { untrack } from "svelte";
  import Calendar from "@lucide/svelte/icons/calendar";
  import {
    type CardData,
    type ConfigViewData,
    type I18nTextData,
    i18nTextToLines,
    i18nTextToOneLine,
    viewCard,
    viewCardAdvanced,
  } from "$lib/components/arg/utils.svelte";
  import SafeBold from "$lib/components/aside/SafeBold.svelte";
  import {
    SidebarAccordion,
    SidebarAccordionContent,
    SidebarAccordionItem,
    SidebarAccordionTrigger,
    SidebarIconButton,
    SidebarRow,
    SidebarRowIndicator,
    sidebarRowClass,
  } from "$lib/components/sidebar-accordion";
  import { t } from "$lib/i18n";
  import { HeaderContext } from "$lib/slotcontext.svelte";
  import { cn } from "$lib/utils.js";
  import { useTopic } from "$lib/ws";
  import NavButton from "./NavButton.svelte";
  import { uiState as ui } from "./state.svelte";

  type $props = {
    onCardClick?: (nav_name: string, card_name: string) => void;
    onOverviewClick?: () => void;
    onDeviceClick?: () => void;
    onTaskQueueClick?: () => void;
    viewport?: HTMLElement | null;
    class?: string;
  };

  // Assign props to reactive variables, providing default empty functions for callbacks.
  let { onCardClick, onOverviewClick, onDeviceClick, onTaskQueueClick, viewport, class: className }: $props = $props();

  // --- WebSocket & RPC Setup ---
  // ConfigNav topic data: {nav_name: {card_name: {i18n, scheduler?}}}
  // "scheduler" marks cards that display a scheduler group, i.e. tasks
  // that can be enabled in the scheduler
  const topicClient = useTopic<Record<string, Record<string, ConfigNavCard>>>("ConfigNav");

  // ConfigArg topic data of the displayed nav, keyed {card_name}.{group_name}.{arg_name},
  // carrying `_info.nav`: the same data the arg page renders, read here for the
  // enable state of a task and for the fold state of a card
  const argClient = useTopic<ConfigViewData>("ConfigArg");

  // --- Data Types ---
  // The i18n text of a nav or a card may have multiple lines, the row of the
  // navigation shows the lines one under the other
  type ConfigNavCard = { i18n: I18nTextData; scheduler?: boolean; advanced?: boolean };
  type CardItem = {
    key: string;
    name: I18nTextData;
    scheduler: boolean | undefined;
    // every row of the card is behind the advanced toggle, the row carries the
    // cog of an advanced card, see viewCardAdvanced()
    advanced: boolean;
    // folded away while it is not the selected card, see viewCardAdvanced()
    folded: boolean;
  };
  type NavItem = { key: string; name: I18nTextData; cards: CardItem[] };
  /**
   * Scheduler state of a card, drawn as a dot on its NavButton:
   * true when the task is enabled, false when disabled, undefined when the
   * card is not a task or the state is not known.
   *
   * @param isTask Whether the card displays a scheduler group (ConfigNav topic)
   * @param cardData Card data of the ConfigArg topic; the topic only holds the
   *     data of the displayed nav, so cards of another nav have no data
   */
  function getSchedulerState(isTask: boolean, cardData: CardData | undefined): boolean | undefined {
    // Not a task, nothing can be enabled in the scheduler
    if (!isTask) {
      return undefined;
    }
    // Scheduler.Enable is the enable state of the task, dt="enable" stores a
    // boolean, dt="static" stores the literal "enabled" for a task that can
    // never be disabled
    const enable = cardData?.Scheduler?.Enable;
    if (enable?.dt === "static") {
      return true;
    }
    const value: unknown = enable?.value;
    return typeof value === "boolean" ? value : undefined;
  }

  // The ConfigArg snapshot describes the nav it names (`_info.nav`). While a nav
  // switch is in flight the topic still holds the previous nav's data, which
  // must not be read as the cards of the opened nav: card keys repeat across
  // navs (e.g. "停止条件" exists in main/gems/coalition)
  const liveView = $derived.by(() => {
    const argData = argClient.data;
    if (!argData || argData._info?.nav !== ui.nav_name) return undefined;
    return argData;
  });

  // Derived state to transform raw topic data into a structured array for the UI.
  const navItems = $derived.by(() => {
    const navData = topicClient.data;

    if (!navData) return [] as NavItem[];

    return Object.entries(navData).map(([navKey, navEntry]) => {
      // a nav without a translation falls back to its name
      const navLines = i18nTextToLines(navEntry._info?.i18n);
      // only the displayed nav has live data, the others read the static marks
      const view = ui.nav_name === navKey ? liveView : undefined;
      return {
        key: navKey,
        name: navLines.length ? navLines : navKey,
        cards: Object.entries(navEntry)
          .filter(([cardKey]) => cardKey !== "_info")
          .map(([cardKey, card]) => {
            const marks = viewCardAdvanced(view, navKey, cardKey, card.advanced === true);
            return {
              key: cardKey,
              name: card.i18n,
              scheduler: getSchedulerState(card.scheduler === true, viewCard(view, cardKey)),
              // A card whose settings are all behind the advanced toggle is folded
              // away in the sidebar: a changed level 1 row brings it back, and it
              // keeps the cog of an advanced card
              advanced: marks.advanced,
              folded: marks.folded,
            };
          }),
      };
    });
  });
  // --- Event Handlers ---
  function handleCardClick(clickedNavKey: string, clickedCardKey: string) {
    // Call the external callback with details.
    onCardClick?.(clickedNavKey, clickedCardKey);
  }

  // Auto-select the first card when a nav is opened
  $effect(() => {
    if (ui.opened_nav) {
      // Find the nav that was just opened
      const openedNavItem = navItems.find((item) => item.key === ui.opened_nav);

      // If the nav has cards and the indicator is not on this nav, select the first card.
      // Check nav_name instead of card_name: card keys may be shared between navs
      // (e.g. "停止条件" exists in main/gems/coalition), so card_name alone
      // cannot tell whether the indicator is on the opened nav.
      if (openedNavItem && openedNavItem.cards.length > 0) {
        const indicatorInNav =
          ui.nav_name === ui.opened_nav && openedNavItem.cards.some((card) => card.key === ui.card_indicate);

        // Only auto-select if the indicator is not on the opened nav
        if (!indicatorInNav) {
          // A folded card is not listed, so the first card in sight is selected;
          // a nav of folded cards only still selects its first one, which stays
          // on screen as the selected card
          const first = openedNavItem.cards.find((card) => !card.folded) ?? openedNavItem.cards[0];
          untrack(() => {
            handleCardClick(openedNavItem.key, first.key);
          });
        }
      }
    }
  });

  // --- Auto scroll the opened nav into view ---
  // Expanding a nav may push its expanded content (nav title + all card titles)
  // out of the nav viewport. Scroll instantly to fit:
  // - item shorter than the viewport: align item bottom to viewport bottom
  // - item taller than the viewport: align item top to viewport top
  let itemElements: Record<string, HTMLElement> = $state({});

  function scrollNavToFit(navKey: string) {
    const item = itemElements[navKey];
    if (!item || !viewport) return;

    const itemTop = item.getBoundingClientRect().top - viewport.getBoundingClientRect().top + viewport.scrollTop;
    const itemHeight = item.offsetHeight;
    const viewportHeight = viewport.clientHeight;

    let target: number;
    if (itemHeight >= viewportHeight) {
      // Content is taller than the viewport, align to the top
      target = itemTop;
    } else {
      // Show the full expanded item (bottom aligned)
      // Leave a 24px gap at the viewport bottom so the next nav below
      // stays visible, hinting that the expanded content has ended
      target = itemTop + itemHeight - viewportHeight + 24;
    }
    // No animation, scroll instantly
    const targetClamped = Math.max(0, target);
    viewport.scrollTop = targetClamped;
  }

  // The accordion content mounts without animation, measure after the DOM is laid out
  $effect(() => {
    const opened = ui.opened_nav;
    if (!opened || ui.isDevice || ui.isTaskQueue) return;
    requestAnimationFrame(() => {
      scrollNavToFit(opened);
    });
  });

  // --- Header Snippet ---
  // Use the nav_name to display the current nav name in the header
  // If the nav_name is "Overview" or "Device", display "Overview" or "Device"
  // Otherwise, display the nav_name
  const displayHeader = $derived.by(() => {
    // reference topic data first
    const navData = topicClient.data;
    if (ui.isOverview) return t.Overview.OverviewTitle();
    if (ui.isDevice) return t.Device.DeviceTitle();
    if (ui.isTaskQueue) return t.TaskQueue.Title();
    // The header is a bar of a fixed height, so a nav name of multiple lines
    // is flattened here; the navigation below shows the lines one under the other
    return i18nTextToOneLine(navData?.[ui.nav_name]?._info?.i18n) || ui.nav_name;
  });
  HeaderContext.use(header);
</script>

{#snippet header()}
  <h1 class="w-full flex-1 text-center text-lg">{displayHeader}</h1>
{/snippet}

<nav class={cn("w-full", className)} aria-label="Configuration Navigation">
  <div class="flex flex-col">
    <!-- 
      Overview is the entry of the nav at its root: a row of the sidebar
      accordion family that opens a page instead of a group, so it carries
      the metrics of the group triggers below and the active indicator.
      The metrics (sidebar-accordion/row.ts) own the whole box of a row, so
      the entry here and the group triggers below line up by construction.
      The device page keeps its route but has no entry in the sidebar.
    -->
    <div class="flex items-center">
      <SidebarRow active={ui.isOverview} onclick={onOverviewClick} class="min-w-0 flex-1">
        <SafeBold active={ui.isOverview} text={t.Overview.OverviewTitle()} normalClass="font-medium" />
      </SidebarRow>
      <!--
        Entry of the task list page: a sibling of the row button (never a
        nested button), laid out beside it instead of floating over it, so the
        overview row keeps the whole left area and the icon owns its own box
        on the right without either button stealing the edge clicks of the
        other. The button paints its own underline indicator and icon color
        while the task list page is the current one (SidebarIconButton).
      -->
      <SidebarIconButton
        data-slot="taskqueue-entry"
        aria-label={t.TaskQueue.Title()}
        title={t.TaskQueue.Title()}
        active={ui.isTaskQueue}
        class={cn(
          // The icon shares the vertical axis of the accordion chevrons below:
          // a chevron is a 16px icon ending 12px off the nav right edge
          // (4px mx-1 + 8px pr-2), this 14px icon ends 13px off it inside a
          // 24px wide button inset 8px by mr-2, so both centers fall on the
          // same line. -ml-1 cancels the right margin of the row, so the two
          // hit boxes meet without a dead strip between them
          "mr-2 -ml-1",
        )}
        onclick={onTaskQueueClick}
      >
        <Calendar class="size-3.5" aria-hidden="true" />
      </SidebarIconButton>
    </div>
  </div>

  {#if navItems.length}
    <!-- 
          Accordion's value is bound to our internal `nav_name` state.
          When a user clicks a trigger, `nav_name` is updated.
        -->
    <SidebarAccordion type="single" bind:value={ui.opened_nav}>
      {#each navItems as nav (nav.key)}
        <div bind:this={itemElements[nav.key]}>
          <SidebarAccordionItem value={nav.key}>
            <SidebarAccordionTrigger>
              <!-- A nav name may have several lines, one row each -->
              <div class="flex min-w-0 flex-1 flex-col" data-slot="sidebar-label">
                {#each i18nTextToLines(nav.name) as line}
                  <div>{line}</div>
                {/each}
              </div>
            </SidebarAccordionTrigger>
            <SidebarAccordionContent class="border-y bg-accent">
              <div class="flex flex-col">
                {#each nav.cards as card (card.key)}
                  {const active = $derived(card.key === ui.card_indicate && nav.key === ui.nav_name)}
                  <!-- A card whose settings are all behind the advanced toggle is
                       folded away while it is not the selected one; the row it keeps
                       once a changed level 1 row brings it back carries its cog -->
                  {#if !card.folded || active}
                    <NavButton
                      name={card.name}
                      {active}
                      scheduler={card.scheduler}
                      advanced={card.advanced}
                      onclick={() => handleCardClick(nav.key, card.key)}
                      ondblclick={() => ui.triggerFlash(card.key)}
                    />
                  {/if}
                {/each}
              </div>
            </SidebarAccordionContent>
          </SidebarAccordionItem>
        </div>
      {/each}
    </SidebarAccordion>
  {:else}
    <!--
      Empty navigation: the config's mod has no navigation data (or the
      previous config's data was just cleared by the backend). The
      placeholder is a row of the same family as the entries above -- the
      metrics of a row and the space of the select indicator, so its text
      sits exactly where the labels of the other rows sit -- but it is not
      an entry: it stays a plain box, nothing opens from it. The text keeps
      the style of the empty log panel (LogDisplay), muted / small /
      italic, so an empty nav reads as a state instead of a row.
    -->
    <div class={cn(sidebarRowClass, "flex items-center")}>
      <SidebarRowIndicator />
      <span class="text-sm text-muted-foreground italic">{t.Overview.NavEmpty()}</span>
    </div>
  {/if}
</nav>
