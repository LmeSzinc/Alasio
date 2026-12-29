<script lang="ts">
  import type { Component } from "svelte";
  import Checkbox from "../arginput/Checkbox.svelte";
  import Enable from "../arginput/Enable.svelte";
  import Input from "../arginput/Input.svelte";
  import OptionalInput from "../arginput/OptionalInput.svelte";
  import SecondarySelect from "../arginput/SecondarySelect.svelte";
  import SecondarySelectCompact from "../arginput/SecondarySelectCompact.svelte";
  import Select from "../arginput/Select.svelte";
  import SelectCompact from "../arginput/SelectCompact.svelte";
  import Static from "../arginput/Static.svelte";
  import Textarea from "../arginput/Textarea.svelte";
  import FilterOrder from "../arginput/filter-order/FilterOrder.svelte";
  import FilterOrderAction from "../arginput/filter-order/FilterOrderAction.svelte";
  import { OPTIONAL_INNER_DT } from "../arginput/optionalInput";
  import LayoutDescription from "./LayoutDescription.svelte";
  import LayoutHorizontal from "./LayoutHorizontal.svelte";
  import LayoutVertical from "./LayoutVertical.svelte";
  import LayoutVerticalReverse from "./LayoutVerticalReverse.svelte";
  import type { ArgProps, InputProps, LayoutProps } from "./utils.svelte";

  let { data = $bindable(), ...restProps }: ArgProps = $props();

  // --- MAPPING LOGIC ---
  const componentMap: Record<string, Component<InputProps>> = {
    input: Input,
    "input-line": Input,
    checkbox: Checkbox,
    select: Select,
    "select-compact": SelectCompact,
    "secondary-select": SecondarySelect,
    "secondary-select-compact": SecondarySelectCompact,
    enable: Enable,
    textarea: Textarea,
    filter: Textarea,
    static: Static,
    "filter-order": FilterOrder,
    "filter-order-select": FilterOrder,
    "filter-order-select-group": FilterOrder,
    "filter-order-pair": FilterOrder,
    "filter-order-group": FilterOrder,
    "filter-regex": FilterOrder,
    // dt="input-*-optional": the inner input of the base datatype, the state
    // switch is part of the field it renders (see OptionalInput.svelte)
    ...Object.fromEntries(Object.keys(OPTIONAL_INNER_DT).map((dt) => [dt, OptionalInput])),
  };
  // Row actions are rendered by the layout next to the name, e.g. the edit
  // button of the ordered filter datatypes (see FilterOrderAction.svelte)
  const actionMap: Record<string, Component<InputProps>> = {
    "filter-order": FilterOrderAction,
    "filter-order-select": FilterOrderAction,
    "filter-order-select-group": FilterOrderAction,
    "filter-order-pair": FilterOrderAction,
    "filter-order-group": FilterOrderAction,
    "filter-regex": FilterOrderAction,
  };
  const layoutMap: Record<string, Component<LayoutProps>> = {
    filter: LayoutVertical,
  };
  const layoutAliasMap: Record<string, Component<LayoutProps>> = {
    hori: LayoutHorizontal,
    vert: LayoutVertical,
    "vert-rev": LayoutVerticalReverse,
    desc: LayoutDescription,
  };

  // --- COMPONENT RESOLUTION ---
  const InputComponent = $derived(componentMap[data.dt] || Input);
  const ActionComponent = $derived(actionMap[data.dt]);
  const LayoutComponent = $derived.by(() => {
    // Priority 1: Use `data.layout` if it's provided AND maps to a known layout component.
    if (data.layout && layoutAliasMap[data.layout]) {
      return layoutAliasMap[data.layout];
    }
    // Priority 2: If the above fails, try to find a default layout based on `data.dt`.
    if (data.dt && layoutMap[data.dt]) {
      return layoutMap[data.dt];
    }
    // Priority 3: As a final fallback, use the system's hardcoded default layout.
    return LayoutHorizontal;
  });
</script>

<!-- Pass all props, including parentWidth, down to the chosen layout -->
<LayoutComponent {data} {InputComponent} {ActionComponent} {...restProps} />
