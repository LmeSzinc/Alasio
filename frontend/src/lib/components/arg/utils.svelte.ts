import type { Component, Snippet } from "svelte";
import { t } from "$lib/i18n";

export const DEFAULT_TIME = "2020-01-01T00:00:00Z";
export const DEFAULT_TIME_DISPLAY = "2020-01-01 00:00:00";
export const DEFAULT_TIME_MS = new Date(DEFAULT_TIME).getTime();

/**
 * A translated text: one line, or one entry per line.
 *
 * The i18n files may write a text with multiple lines either as a str with
 * `\n` or as a list of lines, the generator normalizes both to a str when the
 * text has one line and to a list of str when it has more.
 */
export type I18nTextData = string | string[];

export type ArgData = {
  task: string;
  group: string;
  arg: string;
  dt: string;
  value: any;
  name?: I18nTextData;
  help?: I18nTextData;

  /**
   * Dashboard type if arg is dashboard arg (`dt` startswith "dashboard")
   * Might be "Amount", "Total", "Remain", "DynamicTotal", "SoftTotal", "AmountReserve", "Progress",
   * "Planner"
   */
  dashboard?: string;
  /**
   * Dot color if arg is dashboard arg (`dt` startswith "dashboard")
   * Might be #RGB, #RGBA, #RRGGBB, #RRGGBBAA
   * dashboard_color is defined at group level and insert to arg level
   */
  dashboard_color?: string;
  /**
   * True to expand the args of a dashboard group into the card, below its
   * summary row, instead of keeping them in the edit dialog only
   */
  dashboard_expand?: boolean;
  /**
   * True to hide arg on UI, but still accessible in runtime config
   */
  hide?: boolean;
  /**
   * True to collapse help text by default, user need to click to expand
   */
  fold_help?: boolean;
  /**
   * Level of the advanced settings the row belongs to, 0 when it is a plain row.
   *
   * - 0: a plain setting, always shown
   * - 1: an advanced setting, also shown while its value differs from the default
   * - 2: an advanced setting, shown only after the advanced settings are opened
   *
   * A config generated before the levels existed marks an advanced row with
   * `true`, which then meant level 1, see getAdvancedLevel().
   */
  advanced?: 0 | 1 | 2 | boolean;
  /**
   * Default value the generated config declares, sent for a level 1 advanced arg
   * only. A row whose value differs from it stays visible while the advanced
   * settings of the card are closed, so a change the user made never hides in
   * the toggle.
   */
  default?: any;
  /**
   * Layout style, layout is determined according to `dt` by frontend (see $lib/component/arg/Arg.svelte)
   * Most `dt` are show as horizontal, some are special e.g. dt=textarea is vertical
   * If you need custom layout, set this value
   * 1. "hori" for horizontal layout
   *    - {name} {input}
   *    - {help} (placeholder)
   *    placeholder disappear when component in compact mode
   * 2. "vert" for vertical layout with 3 rows:
   *    - {name}
   *    - {help}
   *    - {input}
   * 3. "vert-rev" for reversed vertical layout with 3 rows:
   *    - {name}
   *    - {input}
   *    - {help}
   * 4. "desc" to show arg like plain text
   *    - {name} {input}
   *    help is ignored, input follows name instead of right aligned
   */
  layout?: "hori" | "vert" | "vert-rev" | "desc";
  /**
   * Width of the frontend input, relative to one input box width (1 = one
   * input box). dt="secondary-select" and dt="secondary-select-compact"
   * validate and read it as the two popup columns: `{ group: 0.65, option: 1 }`
   * by default, or a single number for the option column. dt="select" and
   * dt="select-compact" validate and read it as the single popup width in 1~5
   * relative to the trigger, 1 is the trigger width and the default. Other
   * datatypes pass it through untouched.
   */
  width?: any;

  option?: any[];
  /**
   * Secondary options of an item if arg is `dt=filter-order-select`,
   * `dt=filter-order-select-group` or `dt=filter-order-pair`, might be
   * `{PlateT4: [gun, general], BookT3: [red, blue]}`. An item of the value then
   * carries one of its own secondary options as `item-option` (`PlateT4-gun`),
   * an item without an entry here is stored as itself (`Chip`)
   */
  option_dict?: Record<string, any[]>;
  /**
   * Two levels of `dt=secondary-select` or `dt=secondary-select-compact`
   * (group to items), might be `{chapter1: [1-1, 1-2], chapter2: [2-1, 2-2]}`:
   * the group is only a navigation aid of the frontend, the items are the
   * options of the arg and the value stores the item only.
   *
   * Display groups of `dt=filter-order-select-group` (group to primary items)
   * or `dt=filter-order-group` (group to options): the group name only orders
   * and labels the unused column of the editor, it never enters the value.
   */
  option_group?: Record<string, any[]>;
  /**
   * Built-in commands of a `dt=filter-order-pair` or `dt=filter-order-group`
   * value: entries that carry no item at all and turn into a concrete behaviour
   * at runtime, like the `shortest` of a commission filter
   */
  option_command?: any[];
  /**
   * Candidate tables of a `dt=filter-regex`, one entry per level: `pattern`
   * decodes a stored item into one value per level, and each level offers the
   * candidates of the first table the selection is written with. The tables are
   * ordered from the most specific match to the fallback, and a key is the
   * values of its match joined by the separator: the frontend never parses a
   * prefix.
   */
  levels?: { name: string; option: { match: string[]; option: Record<string, string[]> }[] }[];
  option_i18n?: Record<any, string>;
  // Msgspec constraints
  // https://jcristharif.com/msgspec/constraints.html

  // The annotated value must be greater than gt.
  gt?: number;
  // The annotated value must be greater than or equal to ge.
  ge?: number;
  // The annotated value must be less than lt.
  lt?: number;
  // The annotated value must be less than or equal to le.
  le?: number;
  // The annotated value must be a multiple of multiple_of.
  multiple_of?: number;
  // A regex pattern that the annotated value must match against.
  // On a dt="filter-regex" it is the decoder of every stored item instead (one
  // named group per level), it is not a constraint there
  pattern?: string;
  // The annotated value must have a length greater than or equal to min_length.
  min_length?: number;
  // The annotated value must have a length less than or equal to max_length.
  max_length?: number;
  // Configures the timezone-requirements for annotated datetime/time types.
  tz?: boolean;
};

export type InfoData = {
  group: string;
  // usually to be "_info"
  arg: string;
  // usually to be "card-{task}-{group}"
  card: string;
  name?: I18nTextData;
  help?: I18nTextData;
};

export type CardData = {
  _info: InfoData;
} & {
  // {group_name: {arg_name: ArgData}}
  [K in string as K extends "_info" ? never : K]: Record<string, ArgData>;
};

export type InputProps = {
  data: ArgData;
  class?: string;
  handleEdit?: (data: ArgData) => void;
  handleReset?: (data: ArgData) => void;
  isDesc?: boolean;
  /**
   * True for the inner input of a dt="input-*-optional" arg whose switch is
   * off (see OptionalInput.svelte): the row is weakened (muted text, no
   * underline or box border until it is hovered or focused), it stays
   * editable because the value is kept while the arg is disabled. Every other
   * caller of Input leaves it false and keeps the plain look.
   */
  inactive?: boolean;
  /**
   * Called with the validity of the field: true while the text it shows is not
   * accepted. Such a text is kept inside the input and never committed to
   * `data.value`, so this is the only way for a form around the input to know
   * that a field is refusing what was typed.
   */
  onInvalidChange?: (invalid: boolean) => void;
  /**
   * Leading control of the field, the state switch of a dt="input-*-optional"
   * arg (see OptionalInput.svelte). The field row then draws the underline (or
   * the box) and the focus ring around the control and the text together, so
   * the switch and the text are one control. A field without one keeps drawing
   * them itself and is unchanged.
   */
  toggle?: Snippet;
};

export type LayoutProps = InputProps & {
  InputComponent: Component<InputProps>;
  /**
   * Optional row action rendered by the layout, e.g. the edit button of
   * dt=filter-order (see FilterOrderAction.svelte). Most layouts ignore it.
   */
  ActionComponent?: Component<InputProps>;
  parentWidth?: number;
  isAdvanced?: boolean;
};

export type ArgProps = InputProps & {
  parentWidth?: number;
  isAdvanced?: boolean;
};

export function getArgName(arg: ArgData | InfoData): I18nTextData {
  // Show name if available
  if (arg.name) {
    return arg.name;
  }
  // Othersize show as {group_name}.{arg_name}
  return `${arg.group || "<UnknownGroup>"}.${arg.arg || "<UnknownArg>"}`;
}

/**
 * Compare two values of an arg, nested arrays and objects included.
 *
 * The backend sends a value and its default in the same JSON form, so a
 * structural comparison is enough: a tuple default arrives as an array.
 *
 * @param a First value
 * @param b Second value
 * @returns True when both values are structurally equal
 */
function isDeepEqual(a: any, b: any): boolean {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => isDeepEqual(item, b[index]));
  }
  const keysA = Object.keys(a);
  const keysB = Object.keys(b);
  if (keysA.length !== keysB.length) return false;
  return keysA.every((key) => Object.prototype.hasOwnProperty.call(b, key) && isDeepEqual(a[key], b[key]));
}

/**
 * The visibility level of a row behind the advanced settings of its card.
 *
 * The backend sends the level as is (see ArgData.advanced), except for a config
 * generated before the levels existed: it marks an advanced row with `true`,
 * which then meant the row waited for the toggle, i.e. level 1.
 *
 * @param arg Arg data of the row
 * @returns 0 for a plain row, 1 for an advanced row that also shows a changed
 *     value, 2 for an advanced row shown only after the toggle is opened
 */
export function getAdvancedLevel(arg: ArgData): 0 | 1 | 2 {
  if (arg.advanced === 2) return 2;
  if (arg.advanced === 1 || arg.advanced === true) return 1;
  return 0;
}

/**
 * Whether a row holds a value the user changed away from its default.
 *
 * Only a level 1 advanced arg carries a default; a row without one has nothing
 * to compare against and is never treated as changed.
 *
 * @param arg Arg data of the row
 * @returns True when the row carries a default and its value differs from it
 */
export function isArgModified(arg: ArgData): boolean {
  if (!("default" in arg)) return false;
  return !isDeepEqual(arg.value, arg.default);
}

/**
 * Whether a group holds a row the user changed away from its default.
 *
 * Only a row of level 1 carries a default; a row without one has nothing to
 * compare against and is never treated as changed. Used for the summary row of
 * a dashboard group: the row shows the args of the group, so it shows while
 * one of them differs from its default.
 *
 * @param group Args of the group, the meta rows (_info) are skipped
 * @returns True when any arg of the group carries a default and differs from it
 */
export function isGroupModified(group: Record<string, ArgData>): boolean {
  return Object.entries(group).some(([key, arg]) => !key.startsWith("_") && isArgModified(arg));
}

/**
 * The rows a group shows in its card, in display order.
 *
 * A level 2 row waits for the toggle. A level 1 row is on screen as well while
 * its value differs from the default: a change the user made must not hide
 * behind the toggle. The meta rows start with "_" and are no entries.
 *
 * @param groupData Args of one group
 * @param isAdvanced True while the advanced settings of the card are open
 * @returns (tuple): [argKey, arg] pairs of the rows on screen
 */
export function visibleEntries(groupData: Record<string, ArgData>, isAdvanced: boolean): [string, ArgData][] {
  return Object.entries(groupData).filter(([key, arg]) => {
    if (key.startsWith("_")) return false;
    const level = getAdvancedLevel(arg);
    if (level === 0 || isAdvanced) return true;
    return level === 1 && isArgModified(arg);
  });
}

/**
 * Name prefix of one side of a Value/Total pair.
 *
 * A pair is a `{prefix}Value` arg and its `{prefix}Total` arg: "GreenValue" and
 * "GreenTotal" share the prefix "Green", the plain "Value"/"Total" pair of a
 * record has an empty one.
 *
 * @param argKey Arg name
 * @returns (str | undefined): The prefix, undefined when the arg is no side of a pair
 */
function dashboardPairPrefix(argKey: string): string | undefined {
  if (argKey.endsWith("Value")) return argKey.slice(0, -"Value".length);
  if (argKey.endsWith("Total")) return argKey.slice(0, -"Total".length);
  return undefined;
}

/**
 * The Total arg that goes with a Value arg.
 *
 * @param valueKey Name of an arg ending with "Value"
 * @returns (str): Name of the matching Total arg
 */
function dashboardPairTotalKey(valueKey: string): string {
  return `${valueKey.slice(0, -"Value".length)}Total`;
}

/**
 * True when arg is one side of a complete Value/Total pair.
 *
 * @param argKey Arg name
 * @param groupData Args of one dashboard group
 * @returns (bool): True for both the Value and the Total of a complete pair
 */
export function isDashboardPairArg(argKey: string, groupData: Record<string, ArgData>): boolean {
  const prefix = dashboardPairPrefix(argKey);
  if (prefix === undefined) return false;
  if (argKey.endsWith("Value")) return `${prefix}Total` in groupData;
  return `${prefix}Value` in groupData;
}

/**
 * Args of a dashboard group its summary row renders itself.
 *
 * The value line prints the record Value of a record, or the Progress and Eta
 * of a planner; a record with a dynamic or soft total prints its Total as well,
 * an amount with a reserve prints its Reserve as well; the record time sits
 * under them. They stay out of the rows a card expands, so the same number is
 * not shown twice.
 *
 * @param argKey Arg name
 * @param dashboardType Dashboard type from `_info.dashboard`, e.g. "Planner"
 * @returns (bool): True when the summary row of the type shows the arg
 */
export function isDashboardInternalArg(argKey: string, dashboardType: string): boolean {
  if (argKey === "_info") return true;
  if (argKey === "Time" || argKey === "ServerUpdate") return true;
  // Value is the built-in dashboard value of every type except Planner, where
  // it is a regular arg and may be used as a Value/Total pair.
  if (argKey === "Value" && dashboardType !== "Planner") return true;
  if ((dashboardType === "DynamicTotal" || dashboardType === "SoftTotal") && argKey === "Total") return true;
  if (dashboardType === "AmountReserve" && argKey === "Reserve") return true;
  if (dashboardType === "Planner" && (argKey === "Progress" || argKey === "Eta")) return true;
  return false;
}

/**
 * The rows a dashboard group expands into the card below its summary row.
 *
 * Only the settings of the group become rows: an arg its summary row renders
 * itself stays in the summary row and the edit dialog (see
 * isDashboardInternalArg), and a planner prints its complete Value/Total pairs
 * under the progress line (see isDashboardPairArg). The rows follow the
 * visibility of a normal group.
 *
 * @param groupData Args of one dashboard group
 * @param isAdvanced True while the advanced settings of the card are open
 * @returns (tuple): [argKey, arg] pairs of the rows on screen
 */
export function dashboardExpandedEntries(groupData: Record<string, ArgData>, isAdvanced: boolean): [string, ArgData][] {
  const dashboardType = (groupData._info as ArgData | undefined)?.dashboard ?? "";
  return visibleEntries(groupData, isAdvanced).filter(([key]) => {
    if (isDashboardInternalArg(key, dashboardType)) return false;
    if (dashboardType === "Planner" && isDashboardPairArg(key, groupData)) return false;
    return true;
  });
}

/**
 * The advanced marks of a card of the navigation.
 *
 * `advanced`: every row of the card waits behind its advanced toggle, so the
 * row carries the cog that marks an advanced setting. The mark names the shape
 * of the card and stays while a changed level 1 row brings the content on
 * screen.
 *
 * `folded`: nothing of the card shows in plain sight either, so the card folds
 * into a bar on the page and its row is hidden in the navigation.
 */
export type CardAdvancedMarks = {
  /** Every row of the card waits behind the advanced toggle */
  advanced: boolean;
  /** Nothing of the card shows in plain sight, not even a changed level 1 row */
  folded: boolean;
};

/**
 * The advanced marks of a card, see CardAdvancedMarks.
 *
 * A card that would only show a folded bar instead of the card is folded: every
 * row is behind the toggle, a changed level 1 row keeps its card normal so a
 * change the user made never disappears into the toggle. An empty or all-hidden
 * group is not content.
 *
 * The summary row of a dashboard group is its only row, the generated `_info`
 * row carries the level of the group.
 *
 * A card with a Scheduler group is never advanced nor folded: its header holds
 * Enable and NextRun, which are running state, not advanced settings.
 *
 * @param cardData Card data of the ConfigArg topic, undefined for a card of
 *     another nav
 * @returns (object): The marks of the card, both false without a card or for a
 *     Scheduler card
 */
function cardAdvancedMarks(cardData: CardData | undefined): CardAdvancedMarks {
  if (!cardData || cardData.Scheduler) return { advanced: false, folded: false };
  let hasAdvanced = false;
  let hasPlain = false;
  let hasChanged = false;
  for (const [groupKey, group] of Object.entries(cardData)) {
    if (groupKey === "_info") continue;
    const groupData = group as Record<string, ArgData>;
    const info = groupData._info as ArgData | undefined;
    // the rows the card shows: the summary row of a dashboard group is its only one
    const rows: [0 | 1 | 2, boolean][] = info?.dashboard
      ? [[getAdvancedLevel(info), isGroupModified(groupData)]]
      : Object.entries(groupData)
          .filter(([argKey]) => !argKey.startsWith("_"))
          .map(([, arg]) => [getAdvancedLevel(arg), isArgModified(arg)] as [0 | 1 | 2, boolean]);
    for (const [level, modified] of rows) {
      if (level === 0) hasPlain = true;
      else hasAdvanced = true;
      // only a level 1 row carries a default, a change of it stays in sight
      if (level === 1 && modified) hasChanged = true;
    }
  }
  const advanced = hasAdvanced && !hasPlain;
  return { advanced, folded: advanced && !hasChanged };
}

/**
 * Whether every row of the card waits behind its advanced toggle.
 *
 * The card shows the cog of an advanced setting while this holds, even when a
 * changed level 1 row keeps its content on screen (see cardAdvancedMarks()).
 *
 * @param cardData Card data of the ConfigArg topic, undefined for a card of
 *     another nav
 * @returns True when the card holds advanced settings only
 */
export function cardIsAllAdvanced(cardData: CardData | undefined): boolean {
  return cardAdvancedMarks(cardData).advanced;
}

/**
 * Whether the card shows nothing at all while its advanced settings are closed.
 *
 * @param cardData Card data of the ConfigArg topic, undefined for a card of
 *     another nav
 * @returns True when the card holds advanced content only
 */
export function cardIsFullyAdvanced(cardData: CardData | undefined): boolean {
  return cardAdvancedMarks(cardData).folded;
}

/**
 * The view of a configuration nav as the ConfigArg topic sends it.
 *
 * `_info.nav` names the nav the rows of the view belong to. The topic keeps the
 * previous snapshot while a nav switch is in flight, so a snapshot may only
 * describe the state of the nav it names: card keys repeat across navs. The
 * metadata key is not a card, see viewCard().
 */
export type ConfigViewData = {
  /** Nav the rows of the view belong to, written by the backend */
  _info?: { nav?: string };
  [cardName: string]: CardData | { nav?: string } | undefined;
};

/**
 * One card of a nav view.
 *
 * @param view: Snapshot of the ConfigArg topic
 * @param cardKey: Key of the card
 * @returns The card data, undefined when the nav has no such card
 */
export function viewCard(view: ConfigViewData | undefined, cardKey: string): CardData | undefined {
  if (!view || cardKey === "_info") return undefined;
  const card = view[cardKey];
  return card && "_info" in card ? (card as CardData) : undefined;
}

/**
 * The advanced marks of a card of the navigation.
 *
 * Only a snapshot naming the displayed nav decides; every other snapshot (of
 * another nav, or none yet) falls back to the static `advanced` mark of the
 * generated nav index. The mark is the conservative upper bound of the live
 * rule: a card the index marks advanced may come back when the user changes a
 * level 1 row, never the other way round.
 *
 * Args:
 *   view: Snapshot of the ConfigArg topic, carrying `_info.nav`
 *   navName: Nav the navigation is showing
 *   cardKey: Key of the card
 *   staticAdvanced: `advanced` mark of the nav index
 *
 * Returns:
 *   The marks, see CardAdvancedMarks
 */
export function viewCardAdvanced(
  view: ConfigViewData | undefined,
  navName: string,
  cardKey: string,
  staticAdvanced: boolean,
): CardAdvancedMarks {
  const fallback: CardAdvancedMarks = { advanced: staticAdvanced, folded: staticAdvanced };
  if (!view || view._info?.nav !== navName) return fallback;
  const card = viewCard(view, cardKey);
  return card ? cardAdvancedMarks(card) : fallback;
}

/**
 * The rows of a translated text, as one entry per line.
 *
 * A caller that lays out each line itself (a row of the navigation, a label
 * that measures its own wrapping) uses this instead of the text itself, so a
 * str and a str[] read the same way.
 *
 * Args:
 *   text: Translated text of an arg or a group, or nothing
 *
 * Returns:
 *   The lines of the text, empty for an empty text
 */
export function i18nTextToLines(text: I18nTextData | undefined | null): string[] {
  if (!text) return [];
  if (typeof text === "string") return [text];
  return text;
}

/**
 * Flatten a translated text to one line, for the places that can only show a
 * str: a fixed height bar, an aria-label, a sentence of a dialog.
 *
 * Args:
 *   text: Translated text of an arg or a group, or nothing
 *
 * Returns:
 *   The lines joined by a space, empty for an empty text
 */
export function i18nTextToOneLine(text: I18nTextData | undefined | null): string {
  if (!text) return "";
  if (typeof text === "string") return text;
  return text.join(" ");
}

/**
 * Format the Value/Total pairs of a dashboard group for display.
 *
 * A pair is an arg ending with "Value" and its matching "Total" arg. Unpaired
 * args are ignored. One pair renders as "8 / 10"; multiple pairs render as
 * "(8, 33) / (10, 44)" in the order of the Value args.
 *
 * The editable args of a dashboard group (its Value/Total pairs included) are
 * listed by dashboardFields() in $lib/components/dashboard/dashboardEdit.
 *
 * @param groupData Dashboard group args
 * @returns Pair text, empty when no complete pair exists
 */
export function getDashboardPairText(groupData: Record<string, ArgData>): string {
  const values: string[] = [];
  const totals: string[] = [];
  for (const [argKey, arg] of Object.entries(groupData)) {
    if (!argKey.endsWith("Value") || !isDashboardPairArg(argKey, groupData)) continue;
    const total = groupData[dashboardPairTotalKey(argKey)];
    values.push(String(arg.value ?? "NaN"));
    totals.push(String(total.value ?? "NaN"));
  }
  if (values.length === 0) return "";
  if (values.length === 1) return `${values[0]} / ${totals[0]}`;
  return `(${values.join(", ")}) / (${totals.join(", ")})`;
}

/**
 * A Svelte 5 composable function (hook) to manage the state of an argument input.
 * It handles local state, synchronization with parent props, optimistic updates,
 * and conditional submission.
 *
 * Note that you should always deco with $derived because this is an enclosure
 * function that arg won't get update if the entire data changed.
 * Usage:
 *    const arg = $derived(useArgValue<boolean>(data));
 *    <Checkbox bind:checked={arg.value} onCheckedChange={onChange} />
 *
 * @param data The ArgData object passed from the parent component. For optimistic
 *             updates to work, the parent must use `bind:data`.
 * @returns An object containing the current value and a submit function.
 */
export function useArgValue<T>(data: ArgData) {
  // 1. LOCAL STATE: Create a local, reactive state for the input's value.
  //    This `currentValue` is what the UI component will bind to (e.g., `bind:value`).
  //    It's initialized from the `data` prop.
  let currentValue = $state(data.value as T);
  $effect(() => {
    // reset current value if remote changed
    currentValue = data.value;
  });

  /**
   * Submits the current value if it has changed.
   * This function performs an optimistic update and then calls an optional handler.
   *
   * @param handleEdit An optional callback function to execute the side effect,
   *                   like an API call.
   */
  function submit(handleEdit?: InputProps["handleEdit"]) {
    // 2. DIRTY CHECK: Only proceed if the local value is different from the
    //    last known value from the prop. This prevents redundant operations.
    if (currentValue !== data.value) {
      // a. OPTIMISTIC UPDATE: Directly mutate the `data` prop's value.
      //    This is a "controlled mutation" that Svelte 5 allows and understands
      //    when the parent uses `bind:data`. It makes the UI feel instantaneous.
      //    Svelte translates this mutation into an update of the parent's state.
      data.value = currentValue;

      // b. EXECUTE SIDE EFFECT: Call the provided `handleEdit` callback with the
      //    new data object. This is where the API call would happen.
      handleEdit?.(data);
    }
  }

  function reset(handleReset?: InputProps["handleReset"]) {
    // Set data.value, so we can rollback current value later
    data.value = currentValue;
    handleReset?.(data);
  }

  function getLabel(val: any): string {
    if (data.option_i18n && data.option_i18n[val]) {
      return data.option_i18n[val];
    }
    return val !== undefined && val !== null ? String(val) : "";
  }

  // 3. RETURN API: Expose the local value and the submit function to the component.
  //    The getter/setter pair allows the component to use `bind:value={arg.value}`.
  return {
    get value() {
      return currentValue;
    },
    set value(newValue: T) {
      currentValue = newValue;
    },
    submit,
    reset,
    getLabel,
  };
}

/**
 * Visibility of a text that folds behind a toggle of its own row, and that also
 * opens while the setting around it is expanded (a card's advanced settings).
 *
 * The two inputs are getters rather than values, so this composable is created
 * once during component init and still follows its inputs: a plain value would
 * freeze at what it had on the first render. Call it at the top level of the
 * component and do NOT wrap it in `$derived` the way `useArgValue` is wrapped:
 * rebuilding the object would drop a fold the user made by hand.
 *
 * The toggle of the row keeps its own say. Flipping `visible` by hand is not
 * undone by the next run of the expand sync, because that effect reads only its
 * two inputs.
 *
 * example:
 *   const help = useVisible(() => !!data.fold_help, () => isAdvanced);
 *   <ToggleHelp bind:helpVisible={help.visible} />
 *   {#if data.help && help.shown}...{/if}
 *
 * @param foldHelp A function returning true when the row has a folded text
 * @param expanded A function returning true while the setting around it is open
 * @returns An object with the expanded state of the text (`visible`, usable as
 *     the bind target of the toggle) and whether to render the text (`shown`)
 */
export function useVisible(foldHelp: () => boolean, expanded: () => boolean) {
  // Seed with the state the row mounts in: a row that the expand just revealed
  // lands on screen already expanded, and must not flash folded for one frame.
  let visible = $state(foldHelp() && expanded());
  $effect(() => {
    // A row without a folded text has nothing to sync, and a row that appears
    // behind the expand is already seeded above
    if (foldHelp()) visible = expanded();
  });

  return {
    get visible() {
      return visible;
    },
    set visible(newVisible: boolean) {
      visible = newVisible;
    },
    get shown() {
      return !foldHelp() || visible;
    },
  };
}

/**
 * Validate input value based on data type (dt field) and convert to appropriate type
 *
 * @param value The input value to validate
 * @param dt Data type from ArgData (e.g., "input", "input-int", "input-float")
 * @returns Object containing the validated/converted value and error message (if any)
 */
export function validateByDataType(value: string, dt: string): { value: any; error: string | null } {
  // For input-int, parse and validate integer
  if (dt === "input-int") {
    // If already a number, check if it's an integer
    if (typeof value === "number") {
      if (Number.isInteger(value)) {
        return { value, error: null };
      } else {
        return { value, error: t.Input.InvalidInteger() };
      }
    }

    // Convert to string if needed and parse
    const stringValue = String(value);
    const parsedValue = parseInt(stringValue, 10);
    // Check if parsing resulted in NaN or if the string representation doesn't match
    // This catches cases like "123abc" where parseInt would return 123
    if (isNaN(parsedValue) || parsedValue.toString() !== stringValue.trim()) {
      return { value, error: t.Input.InvalidInteger() };
    }
    return { value: parsedValue, error: null };
  }

  // For input-float, parse and validate float
  if (dt === "input-float") {
    // If already a number, return it
    if (typeof value === "number" && !isNaN(value)) {
      return { value, error: null };
    }

    // Convert to string if needed and parse
    const stringValue = String(value);
    const parsedValue = parseFloat(stringValue);
    // Check if parsing resulted in NaN
    if (isNaN(parsedValue)) {
      return { value, error: t.Input.InvalidFloat() };
    }
    return { value: parsedValue, error: null };
  }

  // For datetime, validate if it's a valid date
  if (dt === "datetime") {
    const date = new Date(value);
    if (isNaN(date.getTime())) {
      return { value, error: t.Input.InvalidDatetime() };
    }
    return { value, error: null };
  }

  // For regular input, return as-is
  return { value, error: null };
}

/**
 * Validate input value based on constraints from ArgData
 *
 * @param value The input value to validate (can be string, number, etc.)
 * @param data ArgData object containing constraint fields
 * @returns Error message string if validation fails, null if valid
 */
export function validateByConstraints(value: any, data: ArgData): string | null {
  // Convert value to number for numeric constraints (if not already a number)
  const numValue = typeof value === "number" ? value : parseFloat(value);
  const isNumeric = !isNaN(numValue);

  // Check gt (greater than) constraint
  if (data.gt !== undefined && isNumeric) {
    if (numValue <= data.gt) {
      return t.Input.GreaterThan({ value: data.gt });
    }
  }

  // Check ge (greater than or equal) constraint
  if (data.ge !== undefined && isNumeric) {
    if (numValue < data.ge) {
      return t.Input.GreaterThanOrEqual({ value: data.ge });
    }
  }

  // Check lt (less than) constraint
  if (data.lt !== undefined && isNumeric) {
    if (numValue >= data.lt) {
      return t.Input.LessThan({ value: data.lt });
    }
  }

  // Check le (less than or equal) constraint
  if (data.le !== undefined && isNumeric) {
    if (numValue > data.le) {
      return t.Input.LessThanOrEqual({ value: data.le });
    }
  }

  // Check multiple_of constraint
  if (data.multiple_of !== undefined && isNumeric) {
    // Use modulo to check if value is a multiple
    // Handle floating point precision issues
    const remainder = numValue % data.multiple_of;
    if (Math.abs(remainder) > 1e-10 && Math.abs(remainder - data.multiple_of) > 1e-10) {
      return t.Input.MultipleOf({ value: data.multiple_of });
    }
  }

  // Check pattern constraint (regex)
  if (data.pattern !== undefined) {
    try {
      const regex = new RegExp(data.pattern);
      const stringValue = typeof value === "string" ? value : String(value);
      if (!regex.test(stringValue)) {
        return t.Input.PatternMismatch();
      }
    } catch (e) {
      // Invalid regex pattern, skip validation
      console.warn(`Invalid regex pattern: ${data.pattern}`, e);
    }
  }

  // Check min_length constraint
  if (data.min_length !== undefined) {
    const stringValue = typeof value === "string" ? value : String(value);
    if (stringValue.length < data.min_length) {
      return t.Input.MinLength({ value: data.min_length });
    }
  }

  // Check max_length constraint
  if (data.max_length !== undefined) {
    const stringValue = typeof value === "string" ? value : String(value);
    if (stringValue.length > data.max_length) {
      return t.Input.MaxLength({ value: data.max_length });
    }
  }

  // All validations passed
  return null;
}
