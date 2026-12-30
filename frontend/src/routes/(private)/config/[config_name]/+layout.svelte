<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { goto } from "$app/navigation";
  import { page } from "$app/state";
  import type { ConfigTopicLike } from "$lib/components/aside/types";
  import { Scheduler } from "$lib/components/scheduler";
  import { useTaskQueue } from "$lib/components/scheduler/queue.svelte";
  import { ScrollArea } from "$lib/components/ui/scroll-area";
  import { NavContext, type NavLayout } from "$lib/slotcontext.svelte";
  import { useTopic } from "$lib/ws";
  import { configOverviewPath, firstConfig } from "$private/entry";
  import ConfigNav from "./ConfigNav.svelte";
  import { uiState as ui } from "./state.svelte";

  // nav context
  NavContext.use(nav);

  let { data, children } = $props();
  const config_name = $derived(data.config_name);

  // Nav scroll viewport, used by ConfigNav to scroll the opened nav into view
  let navViewport: HTMLDivElement | null = $state(null);

  // topic
  const configClient = useTopic<ConfigTopicLike>("ConfigScan");
  const stateClient = useTopic("ConnState");
  const configRpc = stateClient.resilientRpc();
  const configResetRpc = stateClient.rpc();
  const navRpc = stateClient.resilientRpc();

  // Effect to call RPC when config_name changes.
  $effect(() => {
    if (config_name) {
      configRpc.call("set_config", { name: config_name });
      ui.setOverview();
    }
  });

  // Auto redirect when config not found
  $effect(() => {
    if (configRpc.errorMsg && configRpc.errorMsg.startsWith("RpcValueError: No such config")) {
      const serverData = configClient.data;
      if (serverData === undefined) {
        return;
      }
      const config = firstConfig(serverData);
      if (config) {
        goto(configOverviewPath(config.name), { replace: true });
      } else {
        goto("/dev/config", { replace: true });
      }
    }
  });
  // Clear nav state on page leave
  onDestroy(() => {
    configResetRpc.call("set_config", { name: "" });
  });

  function onCardClick(nav: string, card: string) {
    navRpc.call("set_nav", { name: nav });
    ui.setNav(nav, card);
    goto(`/config/${config_name}/arg`, { replace: true });
  }

  function onOverviewClick() {
    navRpc.call("set_nav", { name: "" });
    ui.setOverview();
    goto(`/config/${config_name}/overview`, { replace: true });
  }

  function onDeviceClick() {
    navRpc.call("set_nav", { name: "" });
    ui.setDevice();
    goto(`/config/${config_name}/device`, { replace: true });
  }

  function onTaskQueueClick() {
    navRpc.call("set_nav", { name: "" });
    ui.setTaskQueue();
    goto(`/config/${config_name}/taskqueue`, { replace: true });
  }

  // Track the route only: the click sets the ui state first and the route
  // follows, so reacting to the state would reset it before the route lands
  // and the auto select effect below would cancel the navigation to the
  // overview. The mark is dropped when a history / page navigation leaves the
  // task queue. Runs before the auto select effect, so a reload on /taskqueue is
  // not sent back to the overview.
  let lastPath = page.url.pathname;
  $effect(() => {
    const path = page.url.pathname;
    untrack(() => {
      if (path.endsWith("/taskqueue")) {
        if (!ui.isTaskQueue) ui.setTaskQueue();
      } else if (lastPath.endsWith("/taskqueue") && ui.isTaskQueue) {
        ui.setOverview();
      }
      lastPath = path;
    });
  });

  // Auto select overview when opened_nav is empty
  $effect(() => {
    if (!ui.opened_nav) {
      untrack(() => {
        onOverviewClick();
      });
    }
  });

  // Scheduler queues
  const queue = useTaskQueue(() => config_name);
</script>

{#snippet nav(layout: NavLayout)}
  <div class="flex h-full flex-col gap-2 overflow-hidden">
    <Scheduler
      class="pb-0"
      mode={layout}
      {config_name}
      workerState={queue.workerState}
      taskRunning={queue.taskRunning}
      taskPending={queue.taskPending}
      taskWaiting={queue.taskWaiting}
      {onOverviewClick}
    />
    <div class="mx-3 border-t border-border"></div>
    <ScrollArea class="min-h-0 w-full flex-1" bind:viewportRef={navViewport}>
      <ConfigNav {onCardClick} {onOverviewClick} {onDeviceClick} {onTaskQueueClick} viewport={navViewport} />
    </ScrollArea>
  </div>
{/snippet}

{@render children()}
