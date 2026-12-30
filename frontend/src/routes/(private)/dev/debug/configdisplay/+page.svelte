<script lang="ts">
  // !!![svelte-drop-dev-page]!!!
  import ArgCard from "$lib/components/arg/ArgCard.svelte";
  import {
    type ArgData,
    type CardData,
    type ConfigViewData,
    type InfoData,
    cardIsAllAdvanced,
    viewCardAdvanced,
  } from "$lib/components/arg/utils.svelte";
  import { sidebarRowClass } from "$lib/components/sidebar-accordion";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import { cardWidth } from "$lib/use/cardWidth.svelte";
  import { elementSize } from "$lib/use/size.svelte";
  import { cn } from "$lib/utils";
  import NavButton from "$private/config/[config_name]/NavButton.svelte";

  // the width of the cards follows the config pages, see cardWidth()
  let containerSize = $state({ width: 0, height: 0 });
  const cardClass = $derived(cardWidth(containerSize.width));

  // --- Mock helpers ---
  const noop = () => {};

  function info(group: string, name: string, help?: string): InfoData {
    return { group, arg: "_info", card: `card-${group}`, name, help };
  }

  function arg(group: string, argName: string, dt: string, value: any, extra: Record<string, any> = {}): ArgData {
    return { task: "Debug", group, arg: argName, dt, value, ...extra };
  }

  function makeCard(infoData: InfoData, groups: Record<string, Record<string, any>> = {}): CardData {
    // Object spread of an index-signature type does not propagate the index signature,
    // so cast the literal to CardData (comparable in either direction).
    return { _info: infoData, ...groups } as CardData;
  }

  // Realistic Scheduler group: Enable/NextRun are rendered as the card badge,
  // extra Scheduler args (e.g. ServerUpdate) are rendered inside the card header.
  function scheduler(): Record<string, ArgData> {
    return {
      Enable: arg("Scheduler", "Enable", "enable", true, { option: ["true", "false"] }),
      NextRun: arg("Scheduler", "NextRun", "datetime", "2020-01-01T00:00:00Z"),
      ServerUpdate: arg("Scheduler", "ServerUpdate", "select", "00:00", { option: ["00:00", "04:00", "12:00"] }),
    };
  }

  // --- 1. Header test: _info.help × Scheduler group, 2×2 = 4 combinations ---
  const headerCases = $state<CardData[]>([
    makeCard(info("HeaderNoHelpNoScheduler", "Header: No Help, No Scheduler"), {
      Sample: { Name: arg("Sample", "Name", "input", "value", { name: "Name" }) },
    }),
    makeCard(info("HeaderHelpNoScheduler", "Header: Help, No Scheduler", "This card has a help text"), {
      Sample: { Name: arg("Sample", "Name", "input", "value", { name: "Name" }) },
    }),
    makeCard(info("HeaderNoHelpScheduler", "Header: No Help, Scheduler"), {
      Scheduler: scheduler(),
      Sample: { Name: arg("Sample", "Name", "input", "value", { name: "Name" }) },
    }),
    makeCard(info("HeaderHelpScheduler", "Header: Help, Scheduler", "This card has both help and a Scheduler group"), {
      Scheduler: scheduler(),
      Sample: { Name: arg("Sample", "Name", "input", "value", { name: "Name" }) },
    }),
  ]);

  // --- 2. Single group test: 0 / 1 / 2 / 3 args in one group ---
  const singleGroupCases = $state<CardData[]>([
    makeCard(info("Single0", "Single Group · 0 Args"), { Group: {} }),
    makeCard(info("Single1", "Single Group · 1 Arg"), {
      Group: { Name: arg("Group", "Name", "input", "value", { name: "Name" }) },
    }),
    makeCard(info("Single2", "Single Group · 2 Args"), {
      Group: {
        Name: arg("Group", "Name", "input", "value", { name: "Name" }),
        Enabled: arg("Group", "Enabled", "checkbox", true, { name: "Enabled" }),
      },
    }),
    makeCard(info("Single3", "Single Group · 3 Args"), {
      Group: {
        Name: arg("Group", "Name", "input", "value", { name: "Name" }),
        Mode: arg("Group", "Mode", "select", "auto", { name: "Mode", option: ["auto", "manual"] }),
        Notes: arg("Group", "Notes", "textarea", "notes", { name: "Notes" }),
      },
    }),
  ]);

  // --- 3. Multi group test: 0 / 1 / 2 / 3 groups, 3 args each ---
  function demoGroup(groupName: string, seed: number): Record<string, ArgData> {
    return {
      [`ArgA${seed}`]: arg(groupName, `ArgA${seed}`, "input", `value-${seed}`, { name: "Arg A" }),
      [`ArgB${seed}`]: arg(groupName, `ArgB${seed}`, "input-int", seed * 10, { name: "Arg B", ge: 0, le: 100 }),
      [`ArgC${seed}`]: arg(groupName, `ArgC${seed}`, "select", "option-1", {
        name: "Arg C",
        option: ["option-1", "option-2"],
      }),
    };
  }
  const multiGroupCases = $state<CardData[]>([
    makeCard(info("Multi0", "Multi Group · 0 Groups")),
    makeCard(info("Multi1", "Multi Group · 1 Group"), { Group1: demoGroup("Group1", 1) }),
    makeCard(info("Multi2", "Multi Group · 2 Groups"), {
      Group1: demoGroup("Group1", 1),
      Group2: demoGroup("Group2", 2),
    }),
    makeCard(info("Multi3", "Multi Group · 3 Groups"), {
      Group1: demoGroup("Group1", 1),
      Group2: demoGroup("Group2", 2),
      Group3: demoGroup("Group3", 3),
    }),
  ]);

  // --- 4. Group advanced test: the level of a group is the level of its rows ---
  // `advanced:` on a group of {nav}.args.yaml is a shorthand: the generated
  // config carries the level on every row of the group, an arg that declares a
  // level of its own overrides it. The first card keeps a plain group next to
  // the advanced ones, the second one holds advanced rows only: it folds into
  // a bar while the toggle is closed.
  const groupAdvancedCases = $state<CardData[]>([
    makeCard(
      info("GroupAdvanced", "Group Advanced", "group level advanced on the rows · level 1 / 2 · dashboard group"),
      {
        PlainGroup: {
          Mode: arg("PlainGroup", "Mode", "select", "normal", {
            name: "group advanced: none",
            option: ["normal", "hard"],
            help: "A plain group stays on screen",
          }),
        },
        Level2Group: {
          AmbushEvade: arg("Level2Group", "AmbushEvade", "checkbox", true, {
            name: "group advanced: 2",
            advanced: 2,
          }),
          AutoSearch: arg("Level2Group", "AutoSearch", "checkbox", false, {
            name: "AutoSearch",
            advanced: 2,
          }),
        },
        Level1Group: {
          // the changed row stays on screen while the toggle is closed, editing
          // it back to info hides it again
          LogLevel: arg("Level1Group", "LogLevel", "select", "debug", {
            name: "changed row (default: info)",
            option: ["debug", "info"],
            help: "Edit this row back to info to hide it behind the toggle",
            default: "info",
            advanced: 1,
          }),
          DumpFrames: arg("Level1Group", "DumpFrames", "checkbox", false, {
            name: "row at its default",
            default: false,
            advanced: 1,
          }),
          DeepRow: arg("Level1Group", "DeepRow", "input-int", 3, {
            name: "row advanced: 2",
            help: "An arg that declares its own level overrides the level of the group",
            advanced: 2,
          }),
        },
        DashboardAdvGroup: {
          _info: arg("DashboardAdvGroup", "_info", "dashboard-amount", "", {
            group: "DashboardAdvGroup",
            arg: "_info",
            dashboard: "Amount",
            name: "dashboard group advanced: 2",
            value: "",
            advanced: 2,
          }),
          Time: arg("DashboardAdvGroup", "Time", "datetime", "2026-01-02T03:04:05Z"),
          Value: arg("DashboardAdvGroup", "Value", "input-int", 119, { ge: 0, le: 150, advanced: 2 }),
        },
      },
    ),
    makeCard(
      info("FullAdvanced", "Full Advanced", "every row is advanced · folds into a bar while the toggle is closed"),
      {
        WorkerGroup: {
          MaxThreads: arg("WorkerGroup", "MaxThreads", "input-int", 4, { name: "MaxThreads", advanced: 2 }),
        },
        CacheGroup: {
          CleanOnStart: arg("CacheGroup", "CleanOnStart", "checkbox", false, {
            name: "CleanOnStart (default false)",
            default: false,
            advanced: 1,
          }),
        },
      },
    ),
  ]);

  // --- 5. Nav sidebar test: cog mark of fully advanced cards ---
  // The rows of the configuration navigation (see ConfigNav / NavButton): a
  // card whose every setting is advanced carries a blue cog left of the
  // scheduler badge while its label keeps the style of any other row, the
  // active one included. ConfigNav takes the flag from cardIsAllAdvanced() for
  // the shown nav and from nav.index.json otherwise.
  type NavRow = {
    key: string;
    name: string;
    active: boolean;
    scheduler?: boolean | undefined;
    advanced?: boolean;
  };
  const navRows = $derived.by((): NavRow[] => {
    const groupAdvanced = groupAdvancedCases[0];
    const fullAdvanced = groupAdvancedCases[1];
    return [
      { key: "StopCondition", name: "StopCondition", active: false, scheduler: false },
      { key: "Campaign", name: "Campaign", active: false, scheduler: true },
      { key: "FullAdvanced", name: "Full Advanced", active: false, advanced: cardIsAllAdvanced(fullAdvanced) },
      {
        key: "FullAdvancedTask",
        name: "Full Advanced · task",
        active: false,
        scheduler: true,
        advanced: true,
      },
      { key: "GroupAdvanced", name: "Group Advanced", active: false, advanced: cardIsAllAdvanced(groupAdvanced) },
      { key: "Current", name: "Current card", active: true, scheduler: false },
      {
        key: "CurrentAdvanced",
        name: "Advanced active card",
        active: true,
        scheduler: true,
        advanced: true,
      },
    ];
  });

  // --- 6. Nav × card fold linkage ---
  // The navigation hides a card whose settings are all behind the advanced
  // toggle (viewCardAdvanced(), the rule that folds the card
  // into a bar on the page), except the selected one. The row of the card that
  // a changed level 1 row brings back keeps its cog: the card is still one of
  // advanced settings only. Both sides read one mock: the cards are the
  // ConfigArg view of the nav, whose row names the nav at `_info.nav`, and the
  // rows carry the static `advanced` mark of the generated nav index. Editing
  // the level 1 row of the folded card brings the card back on the page and in
  // the navigation at once; a snapshot of another nav (the switch) may not
  // drive the fold at all and falls back to the static mark.
  const linkageCards = $state<CardData[]>([
    makeCard(info("LinkagePlain", "Linkage · plain card"), {
      Plain: {
        Mode: arg("Plain", "Mode", "select", "normal", { name: "plain row", option: ["normal", "hard"] }),
      },
    }),
    makeCard(
      info("LinkageFold", "Linkage · folded card", "every row is advanced · the nav hides it while it is folded"),
      {
        FoldGroup: {
          Toggle: arg("FoldGroup", "Toggle", "checkbox", false, {
            name: "level 1 row (default false)",
            help: "Tick it to bring the card back, on the page and in the navigation",
            default: false,
            advanced: 1,
          }),
          Deep: arg("FoldGroup", "Deep", "input-int", 2, { name: "level 2 row", advanced: 2 }),
        },
      },
    ),
  ]);
  /** The `advanced` marks of nav.index.json for the two cards of the mock nav */
  const linkageMarks: Record<string, boolean> = { "card-LinkagePlain": false, "card-LinkageFold": true };
  let linkageSelected = $state("card-LinkagePlain");
  /** Whether the snapshot names the displayed nav (`_info.nav`) */
  let linkageNavMatches = $state(true);
  const linkageView = $derived.by((): ConfigViewData => ({
    _info: { nav: linkageNavMatches ? "main" : "another" },
    "card-LinkagePlain": linkageCards[0],
    "card-LinkageFold": linkageCards[1],
  }));
  const linkageRows = $derived(
    ["card-LinkagePlain", "card-LinkageFold"].map((cardKey) => {
      const marks = viewCardAdvanced(linkageView, "main", cardKey, linkageMarks[cardKey]);
      return {
        key: cardKey,
        name: cardKey === "card-LinkagePlain" ? "Linkage · plain card" : "Linkage · folded card",
        active: linkageSelected === cardKey,
        advanced: marks.advanced,
        folded: marks.folded,
      };
    }),
  );
</script>

<ScrollAreaOnBackground>
  <div class="container mx-auto flex flex-col gap-8 p-6 pb-20" {@attach elementSize(containerSize)}>
    <h1 class="text-3xl font-bold">Config Display Test</h1>
    <p class="text-muted-foreground">
      ArgCard rendering under different data shapes: card header combinations, single-group arg counts, and multi-group
      counts.
    </p>

    <!-- 1. Header test -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">1. Header Test</h2>
      <p class="text-sm text-muted-foreground">
        <code class="rounded bg-muted px-1">_info.help</code> × Scheduler group, 2×2 = 4 combinations. Scheduler
        <code class="rounded bg-muted px-1">Enable</code> / <code class="rounded bg-muted px-1">NextRun</code> are
        rendered as the card badge; extra Scheduler args (e.g. <code class="rounded bg-muted px-1">ServerUpdate</code>)
        appear inside the header.
      </p>
      <div class="space-y-4">
        {#each headerCases as _, i (i)}
          <ArgCard
            bind:cardData={headerCases[i]}
            parentWidth={containerSize.width}
            handleEdit={noop}
            handleReset={noop}
            class={cardClass}
          />
        {/each}
      </div>
    </section>

    <!-- 2. Single group test -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">2. Single Group Test</h2>
      <p class="text-sm text-muted-foreground">One group with 0 / 1 / 2 / 3 args.</p>
      <div class="space-y-4">
        {#each singleGroupCases as _, i (i)}
          <ArgCard
            bind:cardData={singleGroupCases[i]}
            parentWidth={containerSize.width}
            handleEdit={noop}
            handleReset={noop}
            class={cardClass}
          />
        {/each}
      </div>
    </section>

    <!-- 3. Multi group test -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">3. Multi Group Test</h2>
      <p class="text-sm text-muted-foreground">0 / 1 / 2 / 3 groups, 3 args each.</p>
      <div class="space-y-4">
        {#each multiGroupCases as _, i (i)}
          <ArgCard
            bind:cardData={multiGroupCases[i]}
            parentWidth={containerSize.width}
            handleEdit={noop}
            handleReset={noop}
            class={cardClass}
          />
        {/each}
      </div>
    </section>

    <!-- 4. Group advanced test -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">4. Group Advanced Test</h2>
      <p class="text-sm text-muted-foreground">
        The <code class="rounded bg-muted px-1">Group Advanced</code> card demos group level advanced settings the way
        the backend generates them: <code class="rounded bg-muted px-1">advanced</code> on a group is a shorthand
        assigned to every row of the group, an arg that declares its own level overrides it. A level 2 row waits for the
        toggle, a level 1 row stays on screen while it differs from the default, and the summary row of the dashboard
        group carries the level on its generated
        <code class="rounded bg-muted px-1">_info</code> row. The
        <code class="rounded bg-muted px-1">Full Advanced</code> card holds advanced rows only, so it folds into a dashed
        bar while the toggle is closed; click the bar to expand it, and the toggle of the card closes it again.
      </p>
      <div class="space-y-4">
        {#each groupAdvancedCases as _, i (i)}
          <ArgCard
            bind:cardData={groupAdvancedCases[i]}
            parentWidth={containerSize.width}
            handleEdit={noop}
            handleReset={noop}
            class={cardClass}
          />
        {/each}
      </div>
    </section>

    <!-- 5. Nav sidebar test -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">5. Nav Sidebar Test</h2>
      <p class="text-sm text-muted-foreground">
        The rows of the configuration navigation (<code class="rounded bg-muted px-1">ConfigNav</code> /
        <code class="rounded bg-muted px-1">NavButton</code>): a card whose settings are all advanced carries a blue cog
        left of the scheduler badge while its label keeps the style of any other row, the active one included (the cog
        stays on the active row as the mark of the card).
        <code class="rounded bg-muted px-1">Full Advanced</code> carries the cog by
        <code class="rounded bg-muted px-1">cardIsAllAdvanced()</code>,
        <code class="rounded bg-muted px-1">Group Advanced</code> does not (it holds a plain group).
      </p>
      <!-- The column mirrors the configuration sidebar: the card surface of the
           column and the accent surface of the expanded nav group holding the
           card rows (see (private)/+layout.svelte and ConfigNav) -->
      <div class="w-60 overflow-hidden rounded-md border border-border bg-card">
        <nav class="flex flex-col" aria-label="Mock configuration navigation">
          <div class={cn(sidebarRowClass, "py-2 text-sm font-medium text-foreground/80")}>Main</div>
          <div class="border-y border-border bg-accent py-2">
            <div class="flex flex-col">
              {#each navRows as row (row.key)}
                <NavButton name={row.name} active={row.active} scheduler={row.scheduler} advanced={row.advanced} />
              {/each}
            </div>
          </div>
        </nav>
      </div>
    </section>

    <!-- 6. Nav × card fold linkage -->
    <section class="space-y-3">
      <h2 class="text-xl font-semibold">6. Nav × Card Fold Linkage</h2>
      <p class="text-sm text-muted-foreground">
        The row of a card that folds into a bar on the page is hidden in the navigation, except the selected one (<code
          class="rounded bg-muted px-1"
        >
          viewCardAdvanced()
        </code>). Both marks of a row are read from the
        <code class="rounded bg-muted px-1">ConfigArg</code>
        snapshot while its
        <code class="rounded bg-muted px-1">_info.nav</code> names the displayed nav, and from the static
        <code class="rounded bg-muted px-1">advanced</code> mark of the nav index otherwise. Tick the level 1 row of the folded
        card to bring the card back on the page and in the navigation at once: the row it keeps carries the blue cog of a
        card of advanced settings only; untick the snapshot switch to see the static mark take over (a snapshot of another
        nav may not drive the fold).
      </p>
      <label class="flex items-center gap-2 text-sm">
        <input type="checkbox" bind:checked={linkageNavMatches} data-slot="linkage-nav-matches" />
        snapshot of the displayed nav (<code class="rounded bg-muted px-1">_info.nav</code> matches)
      </label>
      <!-- The column mirrors the configuration sidebar, see section 5 -->
      <div class="w-60 overflow-hidden rounded-md border border-border bg-card">
        <nav class="flex flex-col" aria-label="Mock fold linkage navigation">
          <div class={cn(sidebarRowClass, "py-2 text-sm font-medium text-foreground/80")}>Main</div>
          <div class="border-y border-border bg-accent py-2">
            <div class="flex flex-col">
              {#each linkageRows as row (row.key)}
                <!-- A folded card renders no row at all, the same as the configuration navigation -->
                {#if !row.folded || row.active}
                  <NavButton
                    name={row.name}
                    active={row.active}
                    advanced={row.advanced}
                    onclick={() => (linkageSelected = row.key)}
                  />
                {/if}
              {/each}
            </div>
          </div>
        </nav>
      </div>
      <div class="space-y-4">
        {#each linkageCards as _, i (i)}
          <ArgCard
            bind:cardData={linkageCards[i]}
            parentWidth={containerSize.width}
            handleEdit={noop}
            handleReset={noop}
            class={cardClass}
          />
        {/each}
      </div>
    </section>
  </div>
</ScrollAreaOnBackground>
