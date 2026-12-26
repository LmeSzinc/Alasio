<script lang="ts">
  // !!![svelte-drop-dev-page]!!!
  import ArgGroupCard from "$lib/components/arg/ArgGroupCard.svelte";
  import type { RestartTopicLike, WORKER_STATE } from "$lib/components/aside/types";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import { cardWidth } from "$lib/use/cardWidth.svelte";
  import { elementSize } from "$lib/use/size.svelte";
  import RestartBackendTool from "$private/dev/setting/RestartBackendTool.svelte";
  import RestartStatus from "$private/dev/setting/RestartStatus.svelte";

  // the width of the cards follows the config pages, see cardWidth()
  let containerSize = $state({ width: 0, height: 0 });
  const cardClass = $derived(cardWidth(containerSize.width));

  // A restart is fast and transient, so every state of RestartStatus is
  // rendered here with explicit phase / worker states: the props override the
  // Restart and Worker topics the component subscribes in production.
  //
  // Every preview is the settings page composition and not the banner alone:
  // the System Tool card holding the restart tool row with the status banner
  // right below it, so the combination of the two components is what gets
  // checked here.

  type RestartPhase = NonNullable<RestartTopicLike["phase"]>;

  type TestCase = {
    label: string;
    note: string;
    /** null = no restart in progress, the component renders nothing */
    phase: RestartPhase | null;
    workers: Record<string, WORKER_STATE>;
  };

  const cases: TestCase[] = [
    {
      label: "Idle",
      note: "No restart, no restarting worker: the banner renders nothing, only the tool row is left.",
      phase: null,
      workers: {},
    },
    {
      label: "Stopping",
      note: "cfg_a already stopped (restarting), cfg_b is running, cfg_c is finishing its task.",
      phase: "stopping",
      workers: { cfg_a: "restarting", cfg_b: "running", cfg_c: "scheduler-stopping" },
    },
    {
      label: "Stopping · one stopped",
      note: "One config of two stopped: the counter shows 1/2.",
      phase: "stopping",
      workers: { cfg_a: "restarting", cfg_b: "scheduler-waiting" },
    },
    {
      label: "Stopping · all stopped",
      note: "Every config stopped, the backend is about to write the resume file.",
      phase: "stopping",
      workers: { cfg_a: "restarting", cfg_b: "restarting" },
    },
    {
      label: "Stopping · no running config",
      note: "Restart with nothing running: the phase is shown without any config.",
      phase: "stopping",
      workers: {},
    },
    {
      label: "Stopping · leftover resume queue",
      note: "A restart takes over while the previous auto-resume queue is still waiting: the queued configs have no process, so they count as stopped and are not part of the waiting list.",
      phase: "stopping",
      workers: { cfg_a: "restarting", cfg_b: "resuming", cfg_c: "running" },
    },
    {
      label: "Stopping · update flow",
      note: "The update flow stops the workers the same way and parks them in 'updating' instead of 'restarting': a parked config counts as stopped and leaves the waiting list, the running ones stay.",
      phase: "stopping",
      workers: { cfg_a: "updating", cfg_b: "running", cfg_c: "scheduler-stopping" },
    },
    {
      label: "Stopping · long config name",
      note: "The name truncates, the state stays at the right edge of the row.",
      phase: "stopping",
      workers: {
        cfg_with_a_very_long_name_that_should_not_push_the_state_away: "running",
        cfg_b: "scheduler-stopping",
      },
    },
    {
      label: "Shutting down",
      note: "Every config stopped, the backend process is restarting.",
      phase: "shutting-down",
      workers: { cfg_a: "restarting", cfg_b: "restarting" },
    },
    {
      label: "Resuming",
      note: "New backend: cfg_a waits for its turn, cfg_b is starting, cfg_c already runs.",
      phase: "resuming",
      workers: { cfg_a: "resuming", cfg_b: "starting", cfg_c: "running" },
    },
    {
      label: "Resuming · queue done",
      note: "'done' is pushed right before the topic is cleared (transient).",
      phase: "done",
      workers: { cfg_a: "starting", cfg_b: "running" },
    },
    {
      label: "Reconnect · stopping state missed",
      note: "Phase gone but a config is still restarting, e.g. the frontend reconnected late.",
      phase: null,
      workers: { cfg_a: "restarting", cfg_b: "restarting" },
    },
    {
      label: "Reconnect · resuming state missed",
      note: "Phase gone but a config is queued for the auto-resume.",
      phase: null,
      workers: { cfg_a: "resuming" },
    },
    {
      label: "Many configs",
      note: "A long waiting list renders one config per row.",
      phase: "stopping",
      workers: {
        cfg_a: "restarting",
        cfg_b: "running",
        cfg_c: "scheduler-stopping",
        cfg_d: "scheduler-waiting",
        cfg_e: "restarting",
        cfg_f: "killing",
        cfg_g: "force-killing",
        cfg_h: "disconnected",
      },
    },
  ];
</script>

<ScrollAreaOnBackground>
  <div class="container mx-auto flex w-full flex-col gap-6 p-4 pb-20" {@attach elementSize(containerSize)}>
    <h1 class="text-3xl font-bold">RestartStatus Debug Page</h1>

    <section class="space-y-2">
      <div>
        <h2 class="text-lg font-semibold">Live</h2>
        <p class="text-xs text-muted-foreground">
          Subscribes the real Restart and Worker topics: the banner stays hidden unless a graceful restart is in
          progress. The tool buttons call the real rpc.
        </p>
      </div>
      <ArgGroupCard title="System Tool" class={cardClass}>
        <RestartBackendTool />
        <RestartStatus />
      </ArgGroupCard>
    </section>

    <div class="flex flex-col gap-6">
      {#each cases as testCase (testCase.label)}
        <section class="space-y-2">
          <div>
            <h2 class="text-lg font-semibold">{testCase.label}</h2>
            <p class="text-xs text-muted-foreground">{testCase.note}</p>
          </div>
          <ArgGroupCard title="System Tool" class={cardClass}>
            <!-- the phase override drives the tool row too: the cancel button of a
               restart still waiting for the configs to stop -->
            <RestartBackendTool phase={testCase.phase} />
            <RestartStatus phase={testCase.phase} workers={testCase.workers} />
          </ArgGroupCard>
          <pre
            class="text-xs break-all whitespace-pre-wrap text-muted-foreground">phase={testCase.phase} workers={JSON.stringify(
              testCase.workers,
            )}</pre>
        </section>
      {/each}
    </div>
  </div>
</ScrollAreaOnBackground>
