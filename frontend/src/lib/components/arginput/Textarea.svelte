<script lang="ts">
  import { type InputProps, useArgValue } from "$lib/components/arg/utils.svelte";
  import { Textarea } from "$lib/components/ui/textarea";
  import { cn } from "$lib/utils";
  import Reset from "./_Reset.svelte";

  let { data = $bindable(), class: className, handleEdit, handleReset, isDesc }: InputProps = $props();
  const arg = $derived(useArgValue<string>(data));

  // Pending reset flag: set on mousedown (fires before blur), checked in onBlur to prevent
  // unwanted submit(handleEdit) when user clicks the reset button.
  let _pendingReset = $state(false);

  let textareaEl: HTMLTextAreaElement | null = $state(null);

  let debounceTimer: ReturnType<typeof setTimeout>;
  function onInput(event: Event) {
    // Clear the previous timer on each keystroke
    clearTimeout(debounceTimer);
    // Set a new timer to trigger the edit callback after a delay
    debounceTimer = setTimeout(() => {
      arg.submit(handleEdit);
      // Remove focus after submission to prevent focus ring from persisting
      setTimeout(() => {
        textareaEl?.blur();
      }, 0);
    }, 3000);
  }
  function onBlur() {
    // To prevent double-firing, clear any pending timer
    clearTimeout(debounceTimer);
    if (_pendingReset) {
      _pendingReset = false;
      return;
    }
    // Immediately trigger the edit callback when the user leaves the textarea
    arg.submit(handleEdit);
  }
  function onReset() {
    _pendingReset = false;
    // Trigger the provided reset callback
    arg.reset(handleReset);
  }
</script>

<div class={cn("group relative flex w-full items-start focus-within:z-10", className)}>
  <Textarea
    class={cn(
      "peer min-h-[80px] resize-y bg-accent font-mono text-xs shadow-none md:text-xs",
      "focus-visible:shadow-none",
      "focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-5 focus-visible:ring-offset-background",
    )}
    bind:value={arg.value}
    bind:ref={textareaEl}
    oninput={onInput}
    onblur={onBlur}
  />

  <!-- Reset button is visible only on focus -->
  <Reset
    {onReset}
    onmousedown={() => (_pendingReset = true)}
    class={cn(
      "pointer-events-none absolute top-1 right-1 opacity-0 group-focus-within:pointer-events-auto group-focus-within:opacity-100",
      "hover:bg-card dark:hover:bg-card",
    )}
  />
</div>
