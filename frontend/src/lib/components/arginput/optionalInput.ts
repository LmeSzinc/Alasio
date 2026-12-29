/**
 * The optional input datatypes: a base input datatype whose value is gated by
 * an "enable" flag.
 *
 * The stored value is always the `{ enable, value }` pair and both entries are
 * kept while the arg is disabled, so disabling an arg never loses the value the
 * user typed. The frontend renders the inner value with the input of the base
 * datatype and the flag with the state icon leading that field: the switch and
 * the text share one underline and one focus ring (see OptionalInput.svelte
 * and OptionalToggle.svelte).
 */

/** The base input datatype of each optional datatype */
export const OPTIONAL_INNER_DT = {
  "input-optional": "input",
  "input-line-optional": "input-line",
  "input-int-optional": "input-int",
  "input-float-optional": "input-float",
} as const;

/** Value of a dt="input-*-optional" arg */
export type OptionalValue<T = any> = {
  enable: boolean;
  value: T;
};

/**
 * The base input datatype of an optional datatype.
 *
 * Args:
 *   dt: Datatype of the argument
 *
 * Returns:
 *   The base datatype (`input`, `input-line`, `input-int` or `input-float`),
 *   or null when the datatype is not optional
 */
export function optionalInnerDt(dt: string): string | null {
  return (OPTIONAL_INNER_DT as Record<string, string>)[dt] ?? null;
}
