<script lang="ts">
  import { HeaderContext } from "$lib/slotcontext.svelte";
  import ConfigNav from "./ConfigNav.svelte";

  // Test fixture: mounts ConfigNav under an initialized HeaderContext and
  // renders the header snippet it declared, the way the app shell does.
  let { onTaskQueueClick, onOverviewClick }: { onTaskQueueClick?: () => void; onOverviewClick?: () => void } = $props();
  HeaderContext.init();
</script>

<header data-slot="header">
  {#if HeaderContext.snippet}
    {@render HeaderContext.snippet()}
  {/if}
</header>
<ConfigNav {onTaskQueueClick} {onOverviewClick} />
