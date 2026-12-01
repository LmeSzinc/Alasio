<script lang="ts">
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";
  import ModManager from "./ModManager.svelte";
</script>

<ScrollAreaOnBackground>
  <div class="container mx-auto flex w-full flex-col gap-4 p-4 pb-20">
    <ModManager />
  </div>
</ScrollAreaOnBackground>
