/**
 * Behavior of the "return to login" tool.
 *
 * The button ends the session in the backend (POST /api/auth/logout clears the
 * login cookie) and only then leaves for the login page: clearing the cookie
 * is what makes the login page the only page the browser may still open. When
 * the request fails the cookie is still in place, so the page stays and an
 * error is reported instead of moving to a login form the browser would skip.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { goto } from "$app/navigation";
import { t } from "$lib/i18n";
import { clearSessionNotice, isSessionEnded, sessionNotice } from "$lib/session-notice.svelte";
import { flushEffects } from "$lib/test-utils/flush-effects";
import { toast } from "svelte-sonner";
import Tool from "./ReturnToLoginTool.svelte";

// Hoisted: the component module is imported before this file's body runs, and
// the mock factory needs the fn before that import is evaluated
const mocks = vi.hoisted(() => ({ logout: vi.fn() }));

vi.mock("$lib/api/auth", () => ({
  authApi: {
    login: { call: vi.fn() },
    renew: { call: vi.fn() },
    logout: { call: mocks.logout },
  },
}));

vi.mock("svelte-sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}));

/** The subset of the api response the tool reads */
function response(status: number, data: unknown = null) {
  return { status, data, is: (code: number) => code === status };
}

let mounted: Record<string, any> | undefined;
let target: HTMLElement;
let button: HTMLButtonElement;

beforeEach(() => {
  vi.clearAllMocks();
  clearSessionNotice();
  target = document.createElement("div");
  document.body.appendChild(target);
  mounted = mount(Tool, { target });
  button = target.querySelector("button") as HTMLButtonElement;
});

afterEach(() => {
  if (mounted) unmount(mounted);
  mounted = undefined;
  target.remove();
});

describe("TestReturnToLogin", () => {
  it("shows the tool label", () => {
    expect(target.textContent).toContain(t.DevTool.ReturnToLogin());
  });

  it("logs out, then leaves for the login page", async () => {
    mocks.logout.mockResolvedValue(response(204));

    button.click();

    await vi.waitFor(() => expect(goto).toHaveBeenCalledWith("/auth", { replaceState: true }));
    expect(mocks.logout).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
    // the login page shows the reason the user is there
    expect(sessionNotice.value).toEqual({ kind: "logged-out", error: null });
    expect(isSessionEnded()).toBe(true);
  });

  it("stays on the page when the session was not ended", async () => {
    mocks.logout.mockResolvedValue(response(403, { err: "DEPLOY_PASSWORD_NOT_SET" }));

    button.click();

    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith(t.Auth.ErrDeployPasswordNotSet()));
    // the cookie is still there: the login page would be skipped by the next
    // private page load, so there is nothing to gain by navigating
    expect(goto).not.toHaveBeenCalled();
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });

  it("reports a network failure and stays", async () => {
    // the client maps a failed fetch to status 0 with a generic payload
    mocks.logout.mockResolvedValue(response(0, { message: "Network error" }));

    button.click();

    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith(t.Auth.NetworkError()));
    expect(goto).not.toHaveBeenCalled();
  });

  it("sends one request per click", async () => {
    // a controlled promise: the click must be observed while the request is
    // still in flight, and the test resolves it before it ends
    let resolveLogout!: (value: unknown) => void;
    mocks.logout.mockReturnValue(
      new Promise((resolve) => {
        resolveLogout = resolve;
      }),
    );

    button.click();
    button.click();

    expect(mocks.logout).toHaveBeenCalledTimes(1);
    // the busy state reaches the DOM with the next flush of the effects
    await flushEffects();
    expect(button.disabled).toBe(true);

    // the settled request frees the button again, so a failure is retryable
    resolveLogout(response(0, { message: "Network error" }));
    await vi.waitFor(() => expect(button.disabled).toBe(false));
  });
});
