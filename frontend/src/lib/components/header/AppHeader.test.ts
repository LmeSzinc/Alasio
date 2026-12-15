import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeWebSocket } from "$lib/test-utils/fake-websocket";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { routeState } from "$lib/ws/route-state.svelte";
import AppHeader from "./AppHeader.svelte";

// The rpc layer surfaces timeouts through svelte-sonner; keep the real
// toast library out of the jsdom tests.
vi.mock("svelte-sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

vi.stubGlobal("WebSocket", FakeWebSocket);

let component: any;
let target: HTMLElement;

beforeEach(() => {
  routeState.public = true;
  target = document.createElement("div");
  document.body.appendChild(target);
});

afterEach(() => {
  if (component) unmount(component);
  target.remove();
});

describe("TestAppHeaderActionsLayer", () => {
  it("portals the language and theme switches above modal overlays", async () => {
    component = mount(AppHeader, { target });
    await flushEffects();

    const header = target.querySelector("header")!;
    // The placeholders keep the header layout slots; the controls themselves
    // are not inside the header's stacking context any more.
    expect(header.querySelectorAll("div[aria-hidden='true'].size-9")).toHaveLength(2);
    expect(header.querySelector("[aria-label]")).toBeNull();

    // The controls live in a fixed layer at the document root, above the z-50
    // modal overlays, positioned where the header's trailing actions were.
    const layer = document.body.querySelector("[data-slot='header-actions']") as HTMLElement | null;
    expect(layer).not.toBeNull();
    expect(header.contains(layer)).toBe(false);
    expect(layer!.classList.contains("fixed")).toBe(true);
    expect(layer!.classList.contains("z-60")).toBe(true);
    expect(layer!.style.paddingRight).toBe("16px");
    expect(layer!.querySelectorAll("button")).toHaveLength(2);
  });
});
