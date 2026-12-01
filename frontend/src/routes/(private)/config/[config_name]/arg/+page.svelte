<script lang="ts">
  import { untrack } from "svelte";
  import { toast } from "svelte-sonner";
  import type { ArgData, CardData, InfoData } from "$lib/components/arg/utils.svelte";
  import type { DashboardEditEvent } from "$lib/components/dashboard/dashboardEdit";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import { t } from "$lib/i18n";
  import { useTopic } from "$lib/ws";
  import ArgCardList from "$src/lib/components/arg/ArgCardList.svelte";
  import { uiState as ui } from "../state.svelte";

  // --- WebSocket & RPC Setup ---
  type ConfigArgData = Record<string, CardData>;
  const topicClient = useTopic<ConfigArgData>("ConfigArg");
  const setRpc = topicClient.rpc();
  const batchSetRpc = topicClient.rpc();
  const resetRpc = topicClient.rpc();
  const cardResetRpc = topicClient.rpc();

  // --- Event Handlers (passed down to ArgCardList) ---
  function handleEdit(data: ArgData) {
    setRpc.call("set", {
      task: data.task,
      group: data.group,
      arg: data.arg,
      value: data.value,
    });
  }
  function handleMultiEdit(events: DashboardEditEvent[]) {
    // One dashboard record (Value + Time) is one edit: the backend saves the
    // batch atomically, so a value never lands without its timestamp
    batchSetRpc.call("batch_set", { events });
  }
  function handleReset(data: ArgData) {
    resetRpc.call("reset", {
      task: data.task,
      group: data.group,
      arg: data.arg,
    });
  }
  function handleCardReset(data: InfoData) {
    cardResetRpc.call("card_reset", {
      card: data.card,
    });
  }

  // --- Toast on RPC success ---
  // RPC framework will have its toast on failure, so we only need to handle success case
  // (the Toaster already keeps every toast below the app header)
  const toastOptions = {
    duration: 2000,
  };
  $effect(() => {
    if (setRpc.successMsg) {
      untrack(() => {
        toast.success(t.Input.ConfigSet(), toastOptions);
      });
    }
  });
  $effect(() => {
    if (batchSetRpc.successMsg) {
      untrack(() => {
        toast.success(t.Input.ConfigSet(), toastOptions);
      });
    }
  });
  $effect(() => {
    if (resetRpc.successMsg) {
      untrack(() => {
        toast.success(t.Input.ConfigReset(), toastOptions);
      });
    }
  });
  $effect(() => {
    if (cardResetRpc.successMsg) {
      untrack(() => {
        toast.success(t.Input.ConfigReset(), toastOptions);
      });
    }
  });
</script>

<div class="h-full w-full">
  {#if topicClient.data}
    <ScrollAreaOnBackground>
      <ArgCardList
        class="w-full px-2.5 py-4"
        bind:data={topicClient.data}
        {ui}
        {handleEdit}
        {handleReset}
        {handleMultiEdit}
        {handleCardReset}
      />
    </ScrollAreaOnBackground>
  {/if}
</div>
