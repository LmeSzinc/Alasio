/**
 * Bridge between the tests and DndProviderStub.svelte.
 *
 * The stub registers its drop callback for the mounted page; a test calls
 * `dropStub()` to report a finished drop the way the real provider would after
 * a pointer drag, without needing the laid out page dnd-kit sensors require.
 */

type DropPosition = "top" | "bottom" | "left" | "right";

type DropHandler = (active: any, over: any, position: DropPosition) => void;

let handler: DropHandler | null = null;

/** Registers the handler of the mounted stub (null on unmount). */
export function registerDropHandler(next: DropHandler | null): void {
  handler = next;
}

/** Reports a finished drop to the handler of the mounted stub. */
export function dropStub(active: any, over: any, position: DropPosition = "bottom"): void {
  handler?.(active, over, position);
}
