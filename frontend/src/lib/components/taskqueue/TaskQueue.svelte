<script lang="ts">
  import CircleDotDashed from "@lucide/svelte/icons/circle-dot-dashed";
  import Hourglass from "@lucide/svelte/icons/hourglass";
  import ConfigState from "$lib/components/aside/ConfigState.svelte";
  import { useWorkerState } from "$lib/components/aside/state.svelte";
  import type { WORKER_STATE } from "$lib/components/aside/types";
  import * as Card from "$lib/components/ui/card";
  import { t } from "$lib/i18n";
  import { cardWidth } from "$lib/use/cardWidth.svelte";
  import { elementSize } from "$lib/use/size.svelte";
  import { cn } from "$lib/utils";
  import { workerStateLabel } from "../scheduler/status";
  import type { TaskItem } from "../scheduler/types";
  import { type AgendaGroup, type AgendaRow, buildAgenda } from "./agenda";

  type $props = {
    workerState?: WORKER_STATE;
    /** Translated name of the running task */
    taskRunning?: string;
    /** Due tasks of the queue, translated */
    taskPending?: TaskItem[];
    /** Tasks scheduled later, translated */
    taskWaiting?: TaskItem[];
    class?: string;
  };
  let { workerState = "idle", taskRunning, taskPending = [], taskWaiting = [], class: className }: $props = $props();

  const displayState = useWorkerState(() => workerState);
  const isRunning = $derived(Boolean(taskRunning) && displayState.value !== "idle");
  // A due row spins while a task runs; the waiting rows and their hourglass
  // never spin (the same rule as the Scheduler card)
  const spinTaskIcon = $derived(isRunning && displayState.value !== "error");

  // One clock for the whole list: rows and cards follow it every second, so
  // the clock text ticks and rows change group at midnight and at their NextRun
  let now = $state(Date.now());
  $effect(() => {
    const interval = setInterval(() => {
      now = Date.now();
    }, 1000);
    return () => clearInterval(interval);
  });

  const groups = $derived(
    buildAgenda(now, {
      // A stale task name without a live worker is not shown as running
      taskRunning: isRunning ? taskRunning : undefined,
      taskPending,
      taskWaiting,
    }),
  );

  /**
   * The running card is always on screen: it is the head of the page and holds
   * the worker state and the total of the page. An empty agenda still shows it
   * with its no-task hint; every other group only gets a card while it has
   * rows.
   */
  const emptyNowGroup: AgendaGroup = { kind: "now", key: "now", date: null, rows: [] };
  const cards = $derived.by(() => {
    const nowGroup = groups.find((group) => group.kind === "now") ?? emptyNowGroup;
    return [nowGroup, ...groups.filter((group) => group.kind !== "now")];
  });
  const nowCard = $derived(cards[0]);

  // The no-task hint waits half a second, like the Scheduler card: the queues
  // arrive shortly after a mount / worker change and must not flash it
  let showNoTask = $state(false);
  $effect(() => {
    if (nowCard.rows.length > 0) {
      showNoTask = false;
    } else {
      const timer = setTimeout(() => {
        showNoTask = true;
      }, 500);
      return () => clearTimeout(timer);
    }
  });

  // The cards share the card column width of the arg / settings pages, so the
  // pages line up when the user moves between them
  const containerSize = $state({ width: 0, height: 0 });
  const columnClass = $derived(cardWidth(containerSize.width));

  /** Header text of a card: the running card, localized kinds or a date */
  function cardTitle(group: AgendaGroup): string {
    if (group.kind === "now") return t.Scheduler.Running();
    if (group.kind === "today") return `${t.TaskQueue.Today()} ${group.date ?? ""}`.trim();
    if (group.kind === "tomorrow") return `${t.TaskQueue.Tomorrow()} ${group.date ?? ""}`.trim();
    if (group.kind === "later") return t.TaskQueue.Later();
    return group.date ?? "";
  }

  /** Short time column: running / pending read their state, waiting rows their clock */
  function shortLabel(row: AgendaRow): string {
    if (row.kind === "running") return t.Scheduler.Running();
    if (row.kind === "pending") return t.TaskQueue.Pending();
    return row.shortTime ?? "";
  }
</script>

<div data-slot="taskqueue" class={cn("relative space-y-4", className)} {@attach elementSize(containerSize)}>
  {#each cards as card (card.key)}
    <Card.Root
      data-taskqueue-card={card.kind}
      class={cn("group/card neushadow relative mx-auto gap-0 border-none", columnClass)}
    >
      <Card.Header class="flex flex-col gap-y-1.5">
        <div class="flex w-full items-center justify-between gap-x-4">
          <div class="flex min-w-0 flex-1 items-end gap-x-2">
            <!-- Same title size as the mod manager cards (Card.Title default) -->
            <Card.Title class="truncate">{cardTitle(card)}</Card.Title>
            <!-- Total of this card, small, bottom aligned with the title; mb-0.5
                 lifts the 12px line box ~2px so its glyphs line up with the title -->
            <span data-slot="taskqueue-total" class="mb-0.5 shrink-0 text-xs text-muted-foreground tabular-nums">
              {t.TaskQueue.Total({ count: card.rows.length })}
            </span>
          </div>
          {#if card.kind === "now"}
            <!-- Worker state of the config, at the top right corner of the running card -->
            <span
              data-slot="taskqueue-worker"
              class={cn(
                "inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs leading-none font-medium",
                workerState === "error" ? "bg-destructive/10 text-destructive" : "bg-primary/10 text-primary",
              )}
            >
              <span
                class={cn("size-1.5 rounded-full", workerState === "error" ? "bg-destructive" : "bg-primary")}
                aria-hidden="true"
              ></span>
              {workerStateLabel(workerState)}
            </span>
          {/if}
        </div>
      </Card.Header>
      {#if card.rows.length > 0 || card.kind === "now"}
        <Card.Content class="flex flex-col gap-y-2 pt-2">
          <!-- Same card layout as the settings page: a divider right under the title -->
          <hr />
          {#if card.rows.length > 0}
            <div class="flex flex-col">
              {#each card.rows as row, index (index)}
                <!-- Row columns as the mod manager commit rows: icon, short time,
                     name, full time; h-8, gap-x-2, 12px meta / 14px name -->
                <div
                  data-slot="agenda-row"
                  data-row-kind={row.kind}
                  class="grid h-8 grid-cols-[1rem_3.5rem_minmax(0,1fr)_7.5rem] items-center gap-x-2"
                >
                  <span class="flex items-center justify-center">
                    {#if row.kind === "running"}
                      <ConfigState {workerState} displayIdle={true} iconClass="h-4 w-4" />
                    {:else if row.kind === "waiting"}
                      <Hourglass class="size-4 text-muted-foreground" strokeWidth="2" />
                    {:else}
                      <CircleDotDashed
                        class={cn("size-4 text-muted-foreground", spinTaskIcon && "animate-spin")}
                        strokeWidth="2"
                      />
                    {/if}
                  </span>
                  <span data-slot="agenda-short" class="truncate text-xs text-muted-foreground">
                    {shortLabel(row)}
                  </span>
                  <span
                    data-slot="agenda-name"
                    class={cn("min-w-0 truncate text-sm text-foreground", row.kind === "running" && "font-medium")}
                    title={row.fullTime || undefined}
                  >
                    {row.name}
                  </span>
                  <span
                    data-slot="agenda-full"
                    class="truncate text-right text-xs text-muted-foreground tabular-nums"
                    title={row.fullTime || undefined}
                  >
                    {row.fullTime}
                  </span>
                </div>
              {/each}
            </div>
          {:else if showNoTask}
            <div data-slot="taskqueue-empty" class="flex h-8 items-center justify-center text-sm text-muted-foreground">
              {t.Scheduler.NoTask()}
            </div>
          {/if}
        </Card.Content>
      {/if}
    </Card.Root>
  {/each}
</div>
