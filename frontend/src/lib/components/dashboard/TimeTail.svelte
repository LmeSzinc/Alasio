<script lang="ts">
  import { cn } from "$lib/utils";
  import ReadableTime from "./ReadableTime.svelte";

  let {
    time,
    title,
    class: className,
  }: {
    /** Value of the `Time` arg of a dashboard group, the instant it was recorded at */
    time: string;
    /**
     * Tooltip of the tail, e.g. the exact time the relative text only rounds
     * off. Left undefined, the tail has no tooltip of its own.
     */
    title?: string;
    /**
     * Typography of the tail, e.g. the muted `0.8em` of a value line. The
     * separator takes it as well.
     */
    class?: string;
  } = $props();
</script>

<!--
  The tail of a line that leads with a text of its own: the separator and the
  time of the record, e.g. the `- 3h ago` of `Oil - 3h ago` (see DashboardItem)
  or of `8654 - 3h ago` (see ArgCard).

  It yields its room to the text it follows, with the same all-or-nothing rule
  the value lines use:

    "Oil - 3h ago" -> "Oil - 3..." -> "Oil"

  The tail is worth showing from `basis-[2.5em]` (separator, one character and
  the ellipsis) up. A flex line only takes the items whose hypothetical size
  fits, so a tail with less room than that wraps onto a second line, which the
  one-line-high clipped row of the caller hides. Above that minimum the tail
  grows to the whole time and truncates down to it, so the separator can only
  be seen together with the time, never as a bare `-`.
-->
<span class={cn("max-w-max min-w-0 grow basis-[2.5em] truncate", className)} {title}>
  <span class="opacity-50">-</span>
  <ReadableTime {time} class="inline" />
</span>
