import type { ArgData } from "$lib/components/arg/utils.svelte";

/**
 * Which input component a dt="select-compact" arg renders with.
 *
 * A single option has nothing to choose, so it is shown as static; any other
 * option list renders the normal select.
 */
export type SelectCompactView = "static" | "select";

/**
 * Which input component a dt="secondary-select-compact" arg renders with.
 *
 * - static: only one option in total, there is nothing to choose;
 * - select: one group with several options, a plain select with the group name
 *   as its heading;
 * - secondary-select: several groups, the two column secondary select.
 */
export type SecondarySelectCompactView = "static" | "select" | "secondary-select";

/** One group of a compact secondary select collapsed to a plain select */
export type SecondarySelectCompactGroup = {
  group: string;
  options: any[];
};

/**
 * Which component a dt="select-compact" arg renders with.
 *
 * Args:
 *   data (ArgData): The arg of the row
 *
 * Returns:
 *   (SelectCompactView): "static" for a single option, otherwise "select"
 */
export function selectCompactView(data: ArgData): SelectCompactView {
  return (data.option?.length ?? 0) === 1 ? "static" : "select";
}

/**
 * Which component a dt="secondary-select-compact" arg renders with.
 *
 * Every key of option_group counts as a group, an empty group included: the
 * compact variant has the same constraints as secondary-select, so an empty
 * group is never dropped. A single option in total is static even when other
 * groups are empty.
 *
 * Args:
 *   data (ArgData): The arg of the row
 *
 * Returns:
 *   (SecondarySelectCompactView): "static", "select" or "secondary-select"
 */
export function secondarySelectCompactView(data: ArgData): SecondarySelectCompactView {
  const optionDict = data.option_group ?? {};
  const groups = Object.keys(optionDict);
  const total = groups.reduce((sum, group) => sum + (optionDict[group]?.length ?? 0), 0);
  if (total === 1) return "static";
  if (groups.length === 1 && total > 1) return "select";
  return "secondary-select";
}

/**
 * The only group of a dt="secondary-select-compact" arg, used when it
 * collapses to a plain select.
 *
 * Args:
 *   data (ArgData): The arg of the row
 *
 * Returns:
 *   (SecondarySelectCompactGroup | null): The group name and its options, or
 *     null when option_group does not hold exactly one group
 */
export function secondarySelectSingleGroup(data: ArgData): SecondarySelectCompactGroup | null {
  const optionDict = data.option_group ?? {};
  const groups = Object.keys(optionDict);
  if (groups.length !== 1) return null;
  const group = groups[0];
  return { group, options: optionDict[group] ?? [] };
}
