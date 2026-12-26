<script lang="ts">
  import Settings from "@lucide/svelte/icons/settings";
  import { goto } from "$app/navigation";
  import { page } from "$app/state";
  import { ScrollArea } from "$lib/components/ui/scroll-area";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils.js";
  import { useTopic } from "$lib/ws";
  import ConfigItem from "./ConfigItem.svelte";
  import type { ConfigLike, ConfigTopicLike, RestartTopicLike, WORKER_STATE } from "./types";

  // Subscribe to ConfigScan topic
  const topicClient = useTopic<ConfigTopicLike | undefined>("ConfigScan");
  const workerClient = useTopic<Record<string, WORKER_STATE> | undefined>("Worker");
  // Restart topic: while the startup flow runs, the backend is applying its
  // first full update and every config marks that update in its top right
  // corner (see ConfigItem)
  const restartClient = useTopic<RestartTopicLike>("Restart");
  const restartFlow = $derived(restartClient.data?.flow);

  // props
  type $props = {
    class?: string;
    onNavigate?: () => void;
  };
  let { class: className, onNavigate }: $props = $props();

  // Easter egg spinning
  const afspin = $derived.by(() => {
    const now = new Date();
    return now.getMonth() === 3 && now.getDate() === 1;
  });

  // UI state
  type ConfigGroupData = {
    id: string;
    gid: number;
    items: ConfigLike[];
  };
  let groups = $state<ConfigGroupData[]>([]);

  // This effect syncs server data with UI state
  $effect(() => {
    const serverData = topicClient.data;

    if (!serverData) {
      groups = [];
      return;
    }

    // Group configs by gid
    const groupMap = new Map<number, ConfigLike[]>();
    for (const config of Object.values(serverData)) {
      if (!groupMap.has(config.gid)) groupMap.set(config.gid, []);
      groupMap.get(config.gid)!.push(config);
    }

    // Convert to array and sort
    groups = Array.from(groupMap.entries())
      .sort(([gidA], [gidB]) => gidA - gidB)
      .map(([gid, items]) => ({
        id: `group-${gid}`,
        gid: gid,
        items: items.sort((a, b) => a.iid - b.iid),
      }));
  });

  // Get current config_name from URL
  const activeConfigName = $derived(page.params.config_name ? decodeURIComponent(page.params.config_name) : undefined);

  // Handle config item click
  async function handleConfigClick(config: ConfigLike) {
    // push to `/config/{config_name}`, target page will do rpc call
    const encodedConfigName = encodeURIComponent(config.name);
    await goto(`/config/${encodedConfigName}/overview`);
    onNavigate?.();
  }

  // Determine if settings is active
  const isSettingsActive = $derived(page.url.pathname.startsWith("/dev"));

  // Navigate to settings
  function handleSettings() {
    goto("/dev/config");
    onNavigate?.();
  }
</script>

<aside
  class={cn("flex h-full max-h-screen w-20 flex-col", className)}
  role="navigation"
  aria-label="Configuration sidebar"
>
  <ScrollArea class="min-h-0 flex-1">
    <div class="space-y-1 p-1" role="list">
      {#each groups as group (group.id)}
        {#if group.items.length === 1}
          <!-- Single item in group - display directly -->
          {const item = $derived(group.items[0])}
          {const active = $derived(activeConfigName === item.name)}
          {const state = $derived(workerClient.data?.[item.name] ?? "idle")}
          <div role="listitem" class="px-1">
            <ConfigItem config={item} {active} {state} flow={restartFlow} {afspin} onclick={handleConfigClick} />
          </div>
        {:else if group.items.length > 1}
          <!-- Multiple items in group - display with border -->
          <div
            role="group"
            aria-label="Configuration group {group.gid}"
            class="relative rounded-lg border border-dashed border-foreground/20 p-1"
          >
            {#each group.items as item (item.id)}
              <!-- Items in vertical layout -->
              {const active = $derived(activeConfigName === item.name)}
              {const state = $derived(workerClient.data?.[item.name] ?? "idle")}
              <div role="listitem">
                <ConfigItem config={item} {active} {state} flow={restartFlow} {afspin} onclick={handleConfigClick} />
              </div>
            {/each}
          </div>
        {/if}
      {/each}
    </div>
  </ScrollArea>

  <!-- Settings button at the bottom -->
  <!-- Style needs to be the same as ConfigItem -->
  <div class="flex flex-col items-center border-t border-border p-2">
    <button
      class={cn(
        "relative flex w-16 cursor-pointer flex-col items-center rounded-md py-1.5 transition-colors hover:bg-accent",
        isSettingsActive ? "text-primary" : "text-foreground/85 hover:text-primary",
      )}
      onclick={handleSettings}
      aria-label="Open configuration settings"
      title={t.DevTool.Settings()}
    >
      {#if isSettingsActive}
        <!-- Same indicator as ConfigItem: in the gutter left of the item box -->
        <div class="absolute top-2 bottom-2 -left-1 w-1 rounded-full bg-primary"></div>
      {/if}
      <div class="relative flex h-8 items-center justify-center">
        <Settings class="h-6 w-6" strokeWidth="1.5" aria-hidden="true" />
      </div>
      <span class="line-clamp-2 text-center text-xs break-all" aria-hidden="true">{t.DevTool.Settings()}</span>
    </button>
  </div>
</aside>
