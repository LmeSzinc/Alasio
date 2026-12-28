<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import CircleDotDashed from "@lucide/svelte/icons/circle-dot-dashed";
  import Hourglass from "@lucide/svelte/icons/hourglass";
  import ConfigState from "$lib/components/aside/ConfigState.svelte";
  import { useWorkerState } from "$lib/components/aside/state.svelte";
  import type { RestartTopicLike, WORKER_STATE } from "$lib/components/aside/types";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";
  import { useTopic } from "$lib/ws";
  import ActionCancelResume from "./ActionCancelResume.svelte";
  import ActionKill from "./ActionKill.svelte";
  import ActionSchedulerContinue from "./ActionSchedulerContinue.svelte";
  import ActionSchedulerStop from "./ActionSchedulerStop.svelte";
  import ActionStart from "./ActionStart.svelte";
  import ConfigName from "./ConfigName.svelte";
  import FitText from "./FitText.svelte";
  import NextRun from "./NextRun.svelte";
  import type { RestartPhase, TaskItem } from "./types";

  /**
   * Where the scheduler is rendered.
   *
   * `sidebar` is the fixed nav column of the desktop layout: the card keeps the
   * width of that column and nothing floats over it. `sheet` is the drawer the
   * mobile layout opens: the card takes the whole column, and the drawer's close
   * button floats over the top right corner of the title row, so the row keeps
   * that corner clear.
   */
  export type SchedulerMode = "sidebar" | "sheet";

  type $props = {
    config_name: string;
    workerState?: WORKER_STATE;
    taskRunning?: string;
    /** Due tasks of the queue (NextRun reached), the running task included */
    taskPending?: TaskItem[];
    /** Tasks scheduled later (NextRun in the future) */
    taskWaiting?: TaskItem[];
    /**
     * Restart phase override, e.g. for the dev page. Undefined reads the
     * Restart topic (`null` = no restart in progress).
     */
    restartPhase?: RestartPhase | null;
    onOverviewClick?: () => void;
    /** Layout of the column that holds the card, `sidebar` when omitted */
    mode?: SchedulerMode;
    class?: string;
  };
  let {
    config_name,
    workerState = "idle",
    taskRunning,
    taskPending = [],
    taskWaiting = [],
    restartPhase: restartPhaseOverride,
    onOverviewClick,
    mode = "sidebar",
    class: className,
  }: $props = $props();

  const isSheet = $derived(mode === "sheet");

  // The label of the worker state, as the status at the right of the title row
  const statusText = $derived.by(() => {
    if (workerState === "idle") return t.Scheduler.Idle();
    if (workerState === "starting") return t.Scheduler.Starting();
    if (workerState === "running") return t.Scheduler.Running();
    if (workerState === "disconnected") return t.Scheduler.Disconnected();
    if (workerState === "error") return t.Scheduler.Error();
    if (workerState === "scheduler-stopping") return t.Scheduler.SchedulerStopping();
    if (workerState === "scheduler-waiting") return t.Scheduler.SchedulerWaiting();
    if (workerState === "killing") return t.Scheduler.Killing();
    if (workerState === "force-killing") return t.Scheduler.ForceKilling();
    if (workerState === "restarting") return t.Scheduler.Restarting();
    if (workerState === "updating") return t.Scheduler.Updating();
    if (workerState === "resuming") return t.Scheduler.Resuming();
    return workerState;
  });
  // Status sizes, largest first: the label steps down to text-xs when it does
  // not fit the reserve at text-sm
  const STATUS_SIZES = [
    { probe: "text-sm", display: "text-sm" },
    { probe: "text-xs", display: "text-xs" },
  ];

  const displayState = useWorkerState(() => workerState);
  const isRunning = $derived(taskRunning && displayState.value !== "idle");
  // The circle icon of the task rows spins while a task runs; the pending half
  // of the summary row follows the same rule (its waiting half never spins)
  const spinTaskIcon = $derived(isRunning && displayState.value !== "error");

  // Restart topic: a non-empty phase means a graceful backend restart is in
  // progress ('done' is pushed right before the topic is cleared)
  const restartClient = useTopic<RestartTopicLike>("Restart");
  const restartPhase = $derived(
    restartPhaseOverride === undefined ? (restartClient.data?.phase ?? null) : restartPhaseOverride,
  );
  const isBackendRestarting = $derived(restartPhase !== null && restartPhase !== "done");
  // 'shutting-down' = the resume list is frozen and the backend is about to
  // exit: a config recorded for the resume cannot cancel it any more (the
  // backend refuses, the config resumes after the restart)
  const isResumeFrozen = $derived(restartPhase === "shutting-down");

  // Show 3 tasks, or 2 if a task is running (the running task is filtered out
  // of the queue lists, it is never shown as a next task). Each row keeps the
  // list it came from: a due (pending) row spins its circle, a later (waiting)
  // row shows the static hourglass.
  let nextTasksToShow = $derived.by(() => {
    let rows = [
      ...taskPending.map((task) => ({ task, waiting: false })),
      ...taskWaiting.map((task) => ({ task, waiting: true })),
    ];
    if (isRunning) {
      rows = rows.filter((row) => row.task.TaskName !== taskRunning);
    }
    const limit = 3 - (isRunning ? 1 : 0);
    return rows.slice(0, limit);
  });

  // Summary of the whole task table: the task rows only show the head of the
  // queue, the summary carries the totals of both lists (a zero side is dropped)
  const hasTaskSummary = $derived(taskPending.length > 0 || taskWaiting.length > 0);

  let showNoTask = $state(false);
  $effect(() => {
    if (taskRunning || nextTasksToShow.length > 0) {
      showNoTask = false;
    } else {
      const timer = setTimeout(() => {
        showNoTask = true;
      }, 500);
      return () => clearTimeout(timer);
    }
  });

  // The action row swaps its controls in place: the ring is the graceful stop
  // while running and the continue while stopping, the pill is the kill in both
  // rows. A click landing right after a swap would run the opposite action (a
  // double click on the continue stops the worker again), so the whole row is
  // locked for a moment after its actions changed or after one of them was
  // pressed. Stopping and continuing are the same hazard seen from the two
  // sides, one guard covers both directions.
  const ROW_GUARD_MS = 400;
  /**
   * The button row the card renders. The worker state picks the row and the
   * Restart phase splits the stopping one in two; the template switches on it
   * and the guard watches it, so the two can never disagree about which row is
   * up. The identity changes exactly when the row swaps.
   */
  type ActionRow =
    "idle" | "starting" | "running" | "stopping" | "stopping-restart" | "parked" | "resuming" | "killing";
  const actionRow = $derived.by<ActionRow>(() => {
    const state = displayState.value;
    if (state === "idle" || state === "error") return "idle";
    if (state === "starting") return "starting";
    if (state === "running" || state === "scheduler-waiting") return "running";
    if (state === "scheduler-stopping") return isBackendRestarting ? "stopping-restart" : "stopping";
    if (state === "restarting" || state === "updating") return "parked";
    if (state === "resuming") return "resuming";
    return "killing";
  });
  let rowLocked = $state(false);
  let rowGuardTimer: number | undefined;
  function lockActionRow() {
    rowLocked = true;
    clearTimeout(rowGuardTimer);
    rowGuardTimer = window.setTimeout(() => {
      rowLocked = false;
      rowGuardTimer = undefined;
    }, ROW_GUARD_MS);
  }
  let lastActionRow: ActionRow | undefined;
  $effect(() => {
    const row = actionRow;
    untrack(() => {
      // The first render locks nothing: no control swapped under the pointer
      if (lastActionRow !== undefined && lastActionRow !== row) {
        lockActionRow();
      }
      lastActionRow = row;
    });
  });
  onDestroy(() => clearTimeout(rowGuardTimer));

  // RPCs
  const workerClient = useTopic("Worker");
  const startRpc = workerClient.rpc();
  const schedulerStopRpc = workerClient.rpc();
  const schedulerContinueRpc = workerClient.rpc();
  const killRpc = workerClient.rpc();
  const killKeepResumeRpc = workerClient.rpc();
  function handleStart(e: Event) {
    e.stopPropagation();
    lockActionRow();
    startRpc.call("start", { config: config_name });
  }
  function handleSchedulerStop(e: Event) {
    e.stopPropagation();
    lockActionRow();
    schedulerStopRpc.call("scheduler_stop", { config: config_name });
  }
  function handleSchedulerContinue(e: Event) {
    e.stopPropagation();
    lockActionRow();
    schedulerContinueRpc.call("scheduler_continue", { config: config_name });
  }
  function handleKill(e: Event) {
    e.stopPropagation();
    lockActionRow();
    // during a graceful restart wait the default kill also cancels the resume
    killRpc.call("kill", { config: config_name });
  }
  function handleKillKeepResume(e: Event) {
    e.stopPropagation();
    lockActionRow();
    // force stop now, the worker is still resumed after the backend restart
    killKeepResumeRpc.call("kill", { config: config_name, restart_resume: true });
  }
  function handleCancelResume(e: Event) {
    e.stopPropagation();
    lockActionRow();
    // "restarting" / "resuming" entry: stop = cancel the auto-resume
    killRpc.call("kill", { config: config_name });
  }
</script>

<div
  data-slot="scheduler"
  class={cn(
    "relative flex flex-col border-muted-foreground/35 px-3 pb-3",
    // The sidebar column has a width of its own; a drawer hands the card the
    // whole column and expects it to fill it
    isSheet ? "max-w-none" : "max-w-60",
    className,
  )}
  onclick={onOverviewClick}
  onkeydown={(e) => (e.key === "Enter" || e.key === " ") && onOverviewClick?.()}
  role="button"
  tabindex="0"
>
  <!-- Title -->
  <!-- Keep h-12 aligned with AppHeader bottom (h-12 = 48px) -->
  <!-- minor padding-left for visual compensation of title -->
  <!-- In a drawer the close button floats over the right end of this row: it
       is 32px wide and sits `right` from the edge of the sheet, while the row
       already ends 12px inside it (the card's px-3). The reserve is what keeps
       a gap between the right-aligned state and the button:
       gap = padding-right + 12 - 32 - right.
       A wide drawer (right-2.5, 10px) keeps 4px (34 + 12 - 32 - 10); a narrow
       one moves the button to 4px from the edge and closes the gap to 0
       (24 + 12 - 32 - 4), so the reserve drops from 34px to 24px and the row
       hands the config name 10px more. The breakpoint is the sheet's own width
       (the sheet is the container `sheet`). -->
  <div class={cn("flex h-12 items-center gap-1 pl-0.25", isSheet && "pr-8.5 @max-[360px]/sheet:pr-6")}>
    <!-- Config Name: takes whatever the state leaves, so a wider column shows
         more of the name (it is truncated, never wrapped past two lines) -->
    <ConfigName text={config_name} class="min-w-0 flex-1" />
    <!-- Worker Status: a fixed reserve, not the leftover, so the states of
         different lengths line up on the right instead of moving the name. The
         reserve is the width this text had while the name was fixed at 120px:
         a 240px card, minus its two 12px paddings (216), minus the 1px pl-0.25
         and the 4px gap of this row, minus those 120px, i.e. 90px.
         The text steps down to text-xs when the label does not fit at text-sm
         (the same mechanism the config name uses), so no label has to be cut:
         "Desconectado" is 90px at text-sm and 77px at text-xs. A label that
         still does not fit at text-xs wraps at its spaces into a second line,
         and one that would need a third line ends in an ellipsis, so the 48px
         title row can never grow.
         A narrow sheet hands 10px of the reserve to the config name. The
         smaller box is where the step down pays off: at 80px "Desconectado"
         and "Disconnected" fit on one line at text-xs, while every label of
         every locale stays within two lines. The breakpoint is the sheet's own
         width (the sheet is the container `sheet`). -->
    <div
      class={cn(
        "w-22.5 shrink-0 text-right @max-[360px]/sheet:w-20",
        workerState === "error" ? "text-destructive" : "text-primary",
      )}
    >
      <FitText text={statusText} sizes={STATUS_SIZES} textClass="font-semibold" />
    </div>
  </div>

  <hr class="mb-1" />

  <!-- Task list: always 4 rows tall (up to 3 tasks + the summary row in the
       last one), so the card height never follows the queue content. A row is
       one text-xs line (1rem) and the empty rows of a short queue keep their
       track. No bottom padding: the last row ends the block.
       grid-cols-1 makes the single column minmax(0, 1fr): without the zero
       minimum the column is sized by the min-content width of its rows, and a
       task name is one unbreakable line (truncate sets white-space: nowrap), so
       a long name would widen the whole row past the card. -->
  <div class="mb-1 grid grid-cols-1 grid-rows-[repeat(4,1rem)] gap-0.5 pt-0.5 text-sm">
    {#if taskRunning || nextTasksToShow.length > 0}
      <!-- Task running -->
      {#if isRunning}
        <div class="flex items-center gap-1">
          <ConfigState {workerState} displayIdle={true} iconClass="h-3 w-3" class="shrink-0" />
          <!-- min-w-0 on a truncating flex item: without it the item keeps its
               min-content width (the whole name, as it is one line) and is
               clipped at that width instead of at the row, so no ellipsis -->
          <span class="min-w-0 flex-1 truncate text-xs">{taskRunning}</span>
          <span class="min-w-8 shrink-0 text-right text-xs">now</span>
        </div>
      {/if}
      <!-- Task next: the icon tells due (pending, circle) from later (waiting,
           hourglass); a due row spins while a task runs, the waiting rows and
           the hourglass never spin. The hourglass is a solid glyph (the circles
           are dashed): /70 compensates its heavier look -->
      {#each nextTasksToShow as row}
        <div class="flex items-center gap-1 text-muted-foreground">
          {#if row.waiting}
            <Hourglass class="h-3 w-3 shrink-0 text-muted-foreground/70" strokeWidth="2" />
          {:else}
            <CircleDotDashed
              class={cn("h-3 w-3 shrink-0 text-muted-foreground", spinTaskIcon ? "animate-spin" : "")}
              strokeWidth="2"
            />
          {/if}
          <span class="min-w-0 flex-1 truncate text-xs">{row.task.TaskName}</span>
          <!-- now, hh:mm, >24h -->
          <NextRun timestamp={row.task.NextRun} class="min-w-8 shrink-0 text-right text-xs" />
        </div>
      {/each}
      <!-- Summary row: pending (due) and waiting (scheduled) halves of the
           whole task table, laid out in one line with a gap, left aligned. A
           zero half is dropped and the other keeps its place; the pending
           icon spins with the task rows, the hourglass never does. -->
      {#if hasTaskSummary}
        <div class="row-start-4 flex items-center gap-2 text-muted-foreground">
          {#if taskPending.length > 0}
            <div class="flex min-w-0 items-center gap-1">
              <CircleDotDashed class={cn("h-3 w-3 shrink-0", spinTaskIcon ? "animate-spin" : "")} strokeWidth="2" />
              <span class="min-w-0 truncate text-xs">{t.Scheduler.PendingCount({ count: taskPending.length })}</span>
            </div>
          {/if}
          {#if taskWaiting.length > 0}
            <div class="flex min-w-0 items-center gap-1">
              <Hourglass class="h-3 w-3 shrink-0 text-muted-foreground/70" strokeWidth="2" />
              <span class="min-w-0 truncate text-xs">{t.Scheduler.WaitingCount({ count: taskWaiting.length })}</span>
            </div>
          {/if}
        </div>
      {/if}
    {:else if showNoTask}
      <div class="flex items-center justify-center gap-1 text-muted-foreground">
        <span class="shrink-0 text-xs">{t.Scheduler.NoTask()}</span>
      </div>
    {/if}
  </div>

  <!-- Buttons: fixed h-7 row so the card height does not follow the button
       sizes (the filled pill is h-6, the outlined pill h-6.5, the icon
       buttons h-7) -->
  <div class="flex h-7 items-center gap-1">
    {#if actionRow === "idle"}
      <!-- idle, show one start button-->
      <ActionStart disabled={rowLocked} onclick={handleStart} title={t.Scheduler.Start()} />
    {:else if actionRow === "starting"}
      <ActionStart disabled title={t.Scheduler.Start()} />
    {:else if actionRow === "running"}
      <!-- running: kill (flex-1) + scheduler stop (right) -->
      <ActionKill disabled={rowLocked} onclick={handleKill} title={t.Scheduler.Kill()} class="flex-1" />
      <ActionSchedulerStop disabled={rowLocked} onclick={handleSchedulerStop} title={t.Scheduler.SchedulerStop()} />
    {:else if actionRow === "stopping"}
      <!-- scheduler-stopping: kill (flex-1) + scheduler continue (right) -->
      <ActionKill disabled={rowLocked} onclick={handleKill} title={t.Scheduler.Kill()} class="flex-1" />
      <ActionSchedulerContinue
        disabled={rowLocked}
        onclick={handleSchedulerContinue}
        title={t.Scheduler.SchedulerContinue()}
      />
    {:else if actionRow === "stopping-restart"}
      <!-- stopping for a graceful backend restart: the wide button force-stops
           and keeps the auto-resume, the round X stops without resuming (the
           default kill cancels the pending resume) -->
      <ActionKill
        disabled={rowLocked}
        onclick={handleKillKeepResume}
        title={t.Scheduler.KillKeepResume()}
        class="flex-1"
      />
      <ActionCancelResume disabled={rowLocked} onclick={handleKill} title={t.Scheduler.KillNoResume()} />
    {:else if actionRow === "parked"}
      <!-- restarting / updating: the backend will resume it, start is disabled;
           the round button cancels the auto-resume (disabled once the resume
           list is frozen: 'shutting-down' is beyond the point of no return) -->
      <ActionStart disabled title={t.Scheduler.Start()} class="flex-1" />
      <ActionCancelResume
        onclick={handleCancelResume}
        disabled={rowLocked || isResumeFrozen}
        title={t.Scheduler.CancelResume()}
      />
    {:else if actionRow === "resuming"}
      <!-- queued for auto-resume: start is refused (it starts by itself soon),
           a stop cancels the resume -->
      <ActionStart disabled title={t.Scheduler.Start()} class="flex-1" />
      <ActionCancelResume onclick={handleCancelResume} disabled={rowLocked} title={t.Scheduler.CancelResume()} />
    {:else if actionRow === "killing"}
      <!-- killing / disconnected: both actions are dead until the entry settles -->
      <ActionKill disabled title={t.Scheduler.Kill()} class="flex-1" />
      <ActionSchedulerStop disabled title={t.Scheduler.SchedulerStop()} />
    {/if}
  </div>
</div>
