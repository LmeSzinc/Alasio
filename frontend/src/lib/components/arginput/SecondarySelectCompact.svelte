<script lang="ts">
  import { type InputProps, useArgValue } from "$lib/components/arg/utils.svelte";
  import SecondarySelect from "./SecondarySelect.svelte";
  import Select from "./Select.svelte";
  import Static from "./Static.svelte";
  import { secondarySelectCompactView, secondarySelectSingleGroup } from "./selectCompact";

  let { data = $bindable(), ...restProps }: InputProps = $props();

  // useArgValue is only used for the option_i18n lookup, like Select.svelte
  const arg = $derived(useArgValue<string>(data));
  // A single option is static, a single group is a plain select showing the
  // group name as its heading, several groups keep the secondary select.
  const view = $derived(secondarySelectCompactView(data));
  const singleGroup = $derived(secondarySelectSingleGroup(data));
</script>

{#if view === "static"}
  <Static {data} {...restProps} />
{:else if view === "select" && singleGroup}
  <Select {data} options={singleGroup.options} groupLabel={arg.getLabel(singleGroup.group)} {...restProps} />
{:else}
  <SecondarySelect {data} {...restProps} />
{/if}
