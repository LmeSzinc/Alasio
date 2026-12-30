<script lang="ts">
  import { useTaskQueue } from "$lib/components/scheduler/queue.svelte";
  import { TaskQueue } from "$lib/components/taskqueue";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";

  // The task queue page: every queue of the config as time cards (running,
  // today, tomorrow, dates, later). The entry is the icon at the right of the
  // overview row; the header title comes from ConfigNav (uiState.isTaskQueue),
  // like the device page.

  let { data } = $props();
  const config_name = $derived(data.config_name);
  const queue = useTaskQueue(() => config_name);
</script>

<div class="h-full w-full">
  <ScrollAreaOnBackground>
    <TaskQueue
      class="w-full px-2.5 py-4"
      workerState={queue.workerState}
      taskRunning={queue.taskRunning}
      taskPending={queue.taskPending}
      taskWaiting={queue.taskWaiting}
    />
  </ScrollAreaOnBackground>
</div>
