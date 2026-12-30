<script lang="ts">
  // !!![svelte-drop-dev-page]!!!
  import Arg from "$lib/components/arg/Arg.svelte";
  import type { ArgData } from "$lib/components/arg/utils.svelte";
  import type { WORKER_STATE } from "$lib/components/aside/types";
  // Every worker state, in display order (the array the WORKER_STATE type is
  // derived from): this page can never miss a state
  import { WORKER_STATES } from "$lib/components/aside/types";
  import type { TaskItem } from "$lib/components/scheduler/types";
  import { TaskQueue } from "$lib/components/taskqueue";
  import * as Card from "$lib/components/ui/card";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";

  // Real task list of an alas config: the enabled tasks and their NextRun,
  // with the built-in task names as the queue carries them.
  const REAL_TASKS: TaskItem[] = [
    { TaskName: "Restart", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Main", NextRun: "2026-12-30 17:17:01" },
    { TaskName: "GemsFarming", NextRun: "2026-12-30 15:21:23" },
    { TaskName: "EventShop", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Commission", NextRun: "2026-12-30 16:25:50" },
    { TaskName: "Tactical", NextRun: "2026-12-30 18:09:06" },
    { TaskName: "Research", NextRun: "2026-12-30 17:29:11" },
    { TaskName: "Dorm", NextRun: "2026-12-30 20:23:18" },
    { TaskName: "Meowfficer", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Guild", NextRun: "2026-12-30 18:00:00" },
    { TaskName: "Reward", NextRun: "2026-12-30 19:07:13" },
    { TaskName: "Awaken", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Daily", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Hard", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Exercise", NextRun: "2026-12-30 18:00:00" },
    { TaskName: "ShopFrequent", NextRun: "2026-12-30 18:00:00" },
    { TaskName: "ShopOnce", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Shipyard", NextRun: "2026-12-31 04:00:00" },
    { TaskName: "Gacha", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Freebies", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "Minigame", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiAshBeacon", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiAshAssist", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiExplore", NextRun: "2027-01-01 00:00:00" },
    { TaskName: "OpsiShop", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiVoucher", NextRun: "2027-01-01 00:00:00" },
    { TaskName: "OpsiDaily", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiObscure", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiAbyssal", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiArchive", NextRun: "2027-01-06 00:00:00" },
    { TaskName: "OpsiStronghold", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiMonthBoss", NextRun: "2027-01-01 00:00:00" },
    { TaskName: "OpsiMeowfficerFarming", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiHazard1Leveling", NextRun: "2026-12-31 00:00:00" },
    { TaskName: "OpsiCrossMonth", NextRun: "2026-12-31 23:50:00" },
  ];

  type QueueCase = {
    taskRunning?: string;
    taskPending?: TaskItem[];
    taskWaiting?: TaskItem[];
  };

  const nowMs = Date.now();

  /** Epoch milliseconds of a NextRun (the real config carries local date-time strings) */
  function nextRunMs(task: TaskItem): number {
    return typeof task.NextRun === "number" ? task.NextRun * 1000 : new Date(task.NextRun).getTime();
  }

  // The real queue as a scheduler would split it: NextRun reached -> pending,
  // still in the future -> waiting (the TaskQueue groups the waiting rows by day)
  const DUE_TASKS = REAL_TASKS.filter((task) => nextRunMs(task) <= nowMs);
  const UPCOMING_TASKS = REAL_TASKS.filter((task) => nextRunMs(task) > nowMs);

  // Each preset drives one Queue Case through the TaskQueue component
  const PRESETS: Record<string, QueueCase> = {
    full: {
      taskRunning: "Main",
      taskPending: DUE_TASKS.filter((task) => task.TaskName !== "Main"),
      taskWaiting: UPCOMING_TASKS,
    },
    empty: { taskRunning: undefined, taskPending: [], taskWaiting: [] },
    "running-only": { taskRunning: "Main", taskPending: [], taskWaiting: [] },
    "pending-only": {
      taskRunning: undefined,
      taskPending:
        DUE_TASKS.length > 0
          ? DUE_TASKS
          : REAL_TASKS.slice(0, 3).map((task) => ({
              TaskName: task.TaskName,
              NextRun: Math.floor(nowMs / 1000) - 5,
            })),
      taskWaiting: [],
    },
    "waiting-only": {
      taskWaiting: UPCOMING_TASKS.length > 0 ? UPCOMING_TASKS : REAL_TASKS,
    },
    "long-names": {
      taskRunning: "OpsiMeowfficerFarming",
      taskPending: [
        { TaskName: "OpsiHazard1Leveling", NextRun: Math.floor(nowMs / 1000) - 5 },
        { TaskName: "OpsiMeowfficerFarming", NextRun: Math.floor(nowMs / 1000) - 1 },
      ],
      taskWaiting: [
        { TaskName: "OpsiCrossMonth", NextRun: "2026-12-31 23:50:00" },
        { TaskName: "OpsiMonthBoss", NextRun: "2027-01-01 00:00:00" },
        { TaskName: "OpsiArchive", NextRun: "2027-01-06 00:00:00" },
      ],
    },
  };
  const PRESET_LABELS = Object.keys(PRESETS);

  let workerInput = $state<ArgData>({
    task: "",
    group: "",
    arg: "worker_state",
    dt: "select",
    value: "running",
    name: "Worker State",
    option: [...WORKER_STATES],
  });

  let presetInput = $state<ArgData>({
    task: "",
    group: "",
    arg: "preset",
    dt: "select",
    value: "full",
    name: "Queue Preset",
    option: PRESET_LABELS,
  });

  const previewQueue = $derived(PRESETS[presetInput.value as string] ?? PRESETS.full);
</script>

<!-- Two columns: the left column holds the controls and the selected preview,
     the right column the fixed demo cases. The TaskQueue cards are the only
     cards on the page: previews are NOT wrapped in another card (no card in
     card), they sit straight on the page background under a small label. -->
<ScrollAreaOnBackground>
  <div class="mx-auto flex w-full max-w-[1600px] flex-col gap-4 p-4 md:flex-row md:items-start">
    <!-- Left column: control panel + selected preview -->
    <div class="flex w-full min-w-0 flex-col gap-4 md:w-72 md:shrink-0">
      <Card.Root class="neushadow border-none">
        <Card.Header>
          <Card.Title>Control Panel</Card.Title>
        </Card.Header>
        <Card.Content>
          <div class="space-y-3">
            <Arg bind:data={workerInput} />
            <Arg bind:data={presetInput} />
          </div>
        </Card.Content>
      </Card.Root>

      <section class="flex min-w-0 flex-col gap-2">
        <h2 class="px-1 font-mono text-xs text-muted-foreground">selected preview</h2>
        <TaskQueue workerState={workerInput.value as WORKER_STATE} {...previewQueue} />
      </section>
    </div>

    <!-- Right column: fixed demo cases -->
    <div class="flex min-w-0 flex-1 flex-col gap-6">
      <!-- Queue presets: full, empty, single states and long names -->
      <div class="flex flex-col gap-3">
        <h2 class="px-1 font-mono text-xs text-muted-foreground">queue presets</h2>
        {#each PRESET_LABELS as label (label)}
          <section class="flex min-w-0 flex-col gap-2">
            <h3 class="px-1 font-mono text-xs text-muted-foreground">{label}</h3>
            <TaskQueue workerState="running" {...PRESETS[label]} />
          </section>
        {/each}
      </div>

      <!-- Worker states: the state pill of the running card, every state once -->
      <div class="flex flex-col gap-3">
        <h2 class="px-1 font-mono text-xs text-muted-foreground">worker states</h2>
        {#each WORKER_STATES as workerState (workerState)}
          <section class="flex min-w-0 flex-col gap-2">
            <h3 class="px-1 font-mono text-xs text-muted-foreground">{workerState}</h3>
            <TaskQueue {workerState} taskRunning="Main" taskPending={[]} taskWaiting={[]} />
          </section>
        {/each}
      </div>
    </div>
  </div>
</ScrollAreaOnBackground>
