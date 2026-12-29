<script lang="ts">
  import { type ArgData, type InputProps } from "$lib/components/arg/utils.svelte";
  import Input from "./Input.svelte";
  import OptionalToggle from "./OptionalToggle.svelte";
  import { optionalInnerDt } from "./optionalInput";

  /**
  /**
   * The field of a dt="input-*-optional" arg: the state switch and the input of
   * the base datatype in one field row.
   *
   * The inner input is the plain Input.svelte of the base datatype: the
   * validation, the 3s debounce submit, the error help, the box of
   * dt="input-line" and the reset button are reused, not copied. This
   * component only adapts the `{ enable, value }` pair around it: the inner
   * input sees a view of its own whose `value` follows the inner value and
   * whose identity stays the same while `enable` flips, so toggling the switch
   * keeps the draft the user is typing (including a text the input refuses and
   * keeps showing the error for).
   *
   * The switch is handed to Input.svelte as the leading control of the field
   * row, so the switch and the text share one underline (or one box) and one
   * focus ring, see the `toggle` prop of Input.svelte.
   */
  let {
    data = $bindable(),
    class: className,
    handleEdit,
    handleReset,
    isDesc = false,
    onInvalidChange,
  }: InputProps = $props();

  const innerDt = $derived(optionalInnerDt(data.dt) ?? data.dt);
  const enable = $derived(Boolean(data.value?.enable));

  // Stable view of the inner arg: a `$state` object keeps its identity across
  // renders, so the inner Input is not rebuilt when the switch flips. Only the
  // two fields that can change are mirrored by the effect below; `enable` is
  // never part of this view, it belongs to the switch.
  const innerData: ArgData = $state({
    ...data,
    dt: optionalInnerDt(data.dt) ?? data.dt,
    value: data.value?.value,
  });
  $effect(() => {
    innerData.dt = innerDt;
    innerData.value = data.value?.value;
  });

  /** Wrap the inner value the inner input submitted back into the pair */
  function onInnerEdit(inner: ArgData) {
    // Read the enable of `data` at call time: the switch may have flipped it
    // after the inner input rendered its last frame
    data.value = { enable: Boolean(data.value?.enable), value: inner.value };
    handleEdit?.(data);
  }

  /** The reset button of the inner input resets the whole arg, switch included */
  function onInnerReset() {
    handleReset?.(data);
  }
</script>

<Input
  data={innerData}
  class={className}
  {isDesc}
  {onInvalidChange}
  inactive={!enable}
  handleEdit={onInnerEdit}
  handleReset={onInnerReset}
>
  {#snippet toggle()}
    <OptionalToggle {data} {handleEdit} />
  {/snippet}
</Input>
