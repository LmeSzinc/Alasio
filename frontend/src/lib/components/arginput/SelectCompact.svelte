<script lang="ts">
  import { type InputProps } from "$lib/components/arg/utils.svelte";
  import Select from "./Select.svelte";
  import Static from "./Static.svelte";
  import { selectCompactView } from "./selectCompact";

  let { data = $bindable(), ...restProps }: InputProps = $props();

  // A single option has nothing to choose: reuse the static row, otherwise
  // reuse the normal select. This component only picks the input.
  const view = $derived(selectCompactView(data));
</script>

{#if view === "static"}
  <Static {data} {...restProps} />
{:else}
  <Select {data} {...restProps} />
{/if}
