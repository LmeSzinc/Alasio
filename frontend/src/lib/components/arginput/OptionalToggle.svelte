<script lang="ts">
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CircleMinus from "@lucide/svelte/icons/circle-minus";
  import { type InputProps, getArgName, i18nTextToOneLine, useArgValue } from "$lib/components/arg/utils.svelte";
  import * as Tooltip from "$lib/components/ui/tooltip";
  import { t } from "$lib/i18n";
  import { cn } from "$lib/utils";

  /**
   * The state switch of a dt="input-*-optional" arg: an icon button that flips
   * the `enable` flag of the value and keeps the inner value as it is.
   *
   * The switch is the leading control of the field, not a control of its own:
   * OptionalInput.svelte renders it inside the field row of Input.svelte, which
   * draws one underline (or one box) and one focus ring around the switch and
   * the text together. The switch itself therefore draws neither of them, it
   * only holds the icon of the state and the tooltip naming that state.
   *
   * The icon mirrors the task state mark of the navigation (see
   * NavButton.svelte): a filled disc with a hole cut check mark in the theme
   * color while enabled, the same disc with a minus in a faint muted color
   * while disabled. The icon is as tall as the text of the input next to it.
   */
  let { data = $bindable(), class: className, handleEdit }: InputProps = $props();

  const arg = $derived(useArgValue<{ enable: boolean; value: any }>(data));
  const enable = $derived(Boolean(data.value?.enable));
  const label = $derived(t.Input.OptionalEnable({ name: i18nTextToOneLine(getArgName(data)) }));
  const stateText = $derived(enable ? t.Input.OptionalEnabled() : t.Input.OptionalDisabled());

  /** Flip the flag, the inner value is untouched */
  function toggle() {
    // Read the pair here: the flag flips the value of now, not the one of the
    // last render, and the inner value must survive the switch
    const value = data.value ?? { enable: false, value: undefined };
    arg.value = { enable: !value.enable, value: value.value };
    // submit() does the dirty check, the optimistic update of data.value and
    // the handleEdit call, the same way as the other inputs
    arg.submit(handleEdit);
  }
</script>

<Tooltip.Provider>
  <Tooltip.Root>
    <Tooltip.Trigger>
      {#snippet child({ props })}
        <!-- The switch is the trigger itself: the tooltip props go on the
             button, a second button around it would be an interactive element
             inside an interactive element -->
        <!-- The button is as wide as the icon, so the icon sits exactly on the
             left inset the field row gives it; the pseudo element widens the
             hit area without moving the icon -->
        <button
          {...props}
          type="button"
          aria-pressed={enable}
          aria-label={label}
          onclick={toggle}
          class={cn(
            "relative flex h-7 w-3.5 shrink-0 items-center justify-center outline-none after:absolute after:-inset-x-1 after:inset-y-0",
            enable ? "text-primary/70" : "text-muted-foreground/25 hover:text-muted-foreground/40",
            className,
          )}
        >
          {#if enable}
            <CircleCheck
              strokeWidth={2.5}
              class="size-3.5 [&>circle]:fill-current [&>circle]:stroke-none [&>path]:stroke-card"
            />
          {:else}
            <CircleMinus
              strokeWidth={2.5}
              class="size-3.5 [&>circle]:fill-current [&>circle]:stroke-none [&>path]:stroke-card"
            />
          {/if}
        </button>
      {/snippet}
    </Tooltip.Trigger>
    <Tooltip.Content>
      <p>{stateText}</p>
    </Tooltip.Content>
  </Tooltip.Root>
</Tooltip.Provider>
