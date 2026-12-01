<script lang="ts">
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import ModManager from "./ModManager.svelte";
</script>

<ScrollAreaOnBackground>
  <div class="flex w-full flex-col gap-4 px-2.5 py-4">
    <ModManager />
  </div>
</ScrollAreaOnBackground>
