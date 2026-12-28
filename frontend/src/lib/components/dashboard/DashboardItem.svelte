<script lang="ts">
  import { untrack } from "svelte";
  import { cn } from "$lib/utils";
  import { type ArgData, getArgName, i18nTextToOneLine } from "../arg/utils.svelte";
  import ColorDot from "./ColorDot.svelte";
  import FlashArrow from "./FlashArrow.svelte";
  import PrettyValue from "./PrettyValue.svelte";
  import ReadableTime from "./ReadableTime.svelte";

  let {
    data,
    overrideFlash,
    class: className,
  }: {
    data: Record<string, ArgData>;
    /**
     * Pin the flash state of the item: `true` keeps it highlighted, `false`
     * keeps it plain, whatever its values do. Left undefined, the item flashes
     * on its own when one of its values is updated. The debug page pins items
     * to show both states without waiting for an update.
     */
    overrideFlash?: boolean;
    class?: string;
  } = $props();

  const info = $derived(data._info ?? {}) as ArgData;
  // The label of the item is one row, so a name of multiple lines is flattened
  const displayName = $derived(i18nTextToOneLine(getArgName(info)));
  const time = $derived(data.Time?.value ?? "");

  // --- Flash on value change ---

  // How long the item stays highlighted after one of its values changed. An
  // update that arrives while the item still flashes restarts that second, so
  // the highlight ends one second after the last update instead of blinking
  // off in the middle of a burst of them (trading terminal).
  const FLASH_DURATION = 1000;

  // Direction of a value change: the arrow the item shows on its dot (see
  // FlashArrow).
  type FlashDirection = "up" | "down";

  /**
   * The number the item leads with, the one the arrow of the flash follows: the
   * value of the value line. Amount / Total / Remain / DynamicTotal / SoftTotal
   * read `Value`, Planner reads `Progress` (see PrettyValue). A record whose
   * value is not a number (missing, empty, NaN, a non-numeric string) has no
   * number to compare, so its update flashes without an arrow.
   *
   * @param record The args of one dashboard item
   * @returns The number, or null when the item carries none
   */
  function leadingNumber(record: Record<string, ArgData>): number | null {
    const raw = record._info?.dashboard === "Planner" ? record.Progress?.value : record.Value?.value;
    let number: number;
    if (typeof raw === "number") {
      number = raw;
    } else if (typeof raw === "string" && raw.trim() !== "") {
      number = Number(raw);
    } else {
      return null;
    }
    return Number.isFinite(number) ? number : null;
  }

  // The values the item displays (see PrettyValue), as one comparable string:
  // every arg but the timestamp and the static `_info` metadata. The timestamp
  // is republished on every dashboard update, including the ones that carry no
  // new number, so it must never flash on its own.
  const valueKey = $derived(
    Object.entries(data)
      .filter(([argName]) => argName !== "_info" && argName !== "Time")
      .map(([argName, arg]) => `${argName}=${arg?.value}`)
      .join("|"),
  );

  let valueFlash = $state(false);
  // The direction of the last value change: `null` when the change carries no
  // number to follow (see leadingNumber), in which case the dot flashes alone.
  let flashDirection = $state<FlashDirection | null>(null);
  // A fresh token per value update: it keys the arrow (see the markup), so
  // every update remounts the element and replays the motion from the edge of
  // the row. The token is replaced, never counted, and the effect below does
  // not read it: reading it there would make the write re-run the effect and
  // drop the deadline it just set.
  let flashToken = $state<object>({});
  // The value the item is mounted with is its starting point, not a change: an
  // item that appears with the first snapshot of the dashboard flashes only
  // once a later update changes one of its values.
  let lastValueKey = untrack(() => valueKey);
  // The record those values were read from (see the effect below).
  let lastData = untrack(() => data);
  // The number of the record the item showed (see the effect below).
  let lastNumber = untrack(() => leadingNumber(data));

  $effect(() => {
    const record = data;
    const key = valueKey;
    // Switching to another config re-delivers the dashboard: the backend sends
    // the view of the new config and the websocket client puts it in place of
    // the view it held, so every record of the new view is a new object. An
    // update of the running config does the opposite, it patches one value of
    // the record in place (`set`) and leaves the record the very object it
    // was. A record that is not the object the item showed is therefore a view
    // delivered anew: its values were not updated under the item, they replace
    // what it displayed, which makes them a starting point like the values of
    // a mount, never a flash. A highlight that is still running belongs to the
    // values that just left the screen, so it ends with them.
    if (record !== lastData) {
      lastData = record;
      lastValueKey = key;
      lastNumber = leadingNumber(record);
      valueFlash = false;
      flashDirection = null;
      return;
    }
    if (key === lastValueKey) {
      return;
    }
    lastValueKey = key;
    const number = leadingNumber(record);
    const previous = lastNumber;
    lastNumber = number;
    // A pinned item follows its caller, not its values.
    if (untrack(() => overrideFlash) !== undefined) {
      return;
    }
    valueFlash = true;
    // An up arrow rises from the bottom edge of the row for a value that grew,
    // a down arrow drops from the top edge for one that shrank. A change with
    // no direction to show keeps the dot alone.
    flashDirection =
      number !== null && previous !== null && number !== previous ? (number > previous ? "up" : "down") : null;
    // Every update replays the motion, including one that lands while the
    // arrow of the previous update is still travelling.
    flashToken = {};
    // The highlight ends one second after the last update, and it ends in one
    // frame for everything it shows: the row, its text, the dot and the arrow
    // return together, so nothing is left half lit or half restored.
    const timeout = setTimeout(() => {
      valueFlash = false;
      flashDirection = null;
    }, FLASH_DURATION);
    // Runs before the next value change and on destroy: the previous deadline
    // is dropped here, which is what makes only the last update count.
    return () => clearTimeout(timeout);
  });

  const flashing = $derived(overrideFlash ?? valueFlash);
  // The arrow of the flash: a pinned item has no update of its own to follow,
  // so only a flash started by a value change carries a direction.
  const arrow = $derived(flashing ? flashDirection : null);
</script>

<!--
  The vertical padding is deliberately not symmetric: the value line keeps a
  24px line box for its 16px text, which leaves 7.5px of leading above the
  digits, while the 12px info line sits 2px above its 16px box bottom. With an
  even padding the highlight would show visibly more air over the value than
  under the name (measured 13.5px vs 8px); 4px over / 8px under balances the
  ink, and the item keeps its 54px height (the overview page budgets two whole
  items into its min-height).
-->
<div
  class={cn(
    "flex min-w-0 items-stretch gap-2.5 overflow-hidden rounded-md px-2.5 pt-1 pb-2",
    // The highlight fades in over the colors' transition and ends at once: a
    // fade back would leave the row half lit after the values settled, racing
    // the indicator that already returned to the dot.
    flashing && "bg-indigo-500 text-primary-foreground transition-colors duration-200 dark:bg-indigo-400",
    className,
  )}
  data-flashing={flashing ? "true" : undefined}
>
  <!--
    The dot's column is exactly the box of the dot (`h-2 w-2`): the row
    stretches its children, so a column without a height would be as tall as
    the row and the arrow would settle below the dot instead of on it.
  -->
  <div class="relative mt-2 h-2 w-2 shrink-0">
    <!--
      The dot joins the highlight while the item flashes, when it takes the
      same color as the text (`bg-(--dot-color)`, the color of the config,
      yields to it in ColorDot). An update with a direction hands the dot's
      place over to the arrow (see FlashArrow): the dot steps aside as it is,
      without fading or recoloring, so it is back in the color of the config
      the moment the arrow leaves.
    -->
    <ColorDot
      color={data._info?.dashboard_color ?? "#777"}
      class={cn(
        "h-2 w-2 rounded-full",
        // The color transition belongs to the highlight as well: the dot fades
        // into the flash color with the row and snaps back out of it.
        flashing && "transition-colors duration-200",
        flashing && !arrow && "bg-primary-foreground",
        arrow && "invisible",
      )}
    />
    {#if arrow}
      <span class="pointer-events-none absolute inset-0 flex items-center justify-center">
        {#key flashToken}
          <FlashArrow direction={arrow} class="text-primary-foreground" />
        {/key}
      </span>
    {/if}
  </div>

  <div class="flex min-w-0 flex-1 flex-col gap-0.5">
    <!-- Pretty Value -->
    <PrettyValue {data} mutedClass={flashing ? "text-primary-foreground" : undefined} mutedTransition={flashing} />

    <!-- Info -->
    <!-- Arg Name - Time -->
    <!--
      The name is the primary text, the time is the tail, and the line degrades
      in one direction only as the item gets narrower:
        "Oil - 3h ago" -> "Oil - 3..." -> "Oil" -> "O.."
      "O.. - ..." must never show up: an ellipsized name next to an ellipsized
      time spends the row on two pieces of text that both stop carrying
      information, while either of them alone still would.

      So the name does not yield at all (`max-w-full shrink-0`), it only gets
      clamped by the row, and the tail is the one that gives up room. Dropping
      the tail is all or nothing, never a bare separator left behind: the tail
      is worth showing from `basis-[2.5em]` (separator, one character and the
      ellipsis) up, and a flex line only takes the items whose hypothetical
      size fits, so a tail with less room than that wraps onto a second line,
      which `h-4` (the `text-xs` line-height) plus `overflow-hidden` clips
      away. Above that minimum the tail grows to the whole time and ellipsizes
      down to it, so the separator can only be seen together with the time.
    -->
    <div
      class={cn(
        "flex h-4 flex-wrap content-start items-center gap-0.5 overflow-hidden text-xs whitespace-nowrap",
        flashing ? "text-primary-foreground transition-colors duration-200" : "text-muted-foreground",
      )}
    >
      <span class="max-w-full shrink-0 truncate" title={displayName}>
        {displayName}
      </span>
      <span class="max-w-max min-w-0 grow basis-[2.5em] truncate">
        <span class="opacity-50">-</span>
        <ReadableTime {time} class="inline" />
      </span>
    </div>
  </div>
</div>
