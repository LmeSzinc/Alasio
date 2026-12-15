/**
 * Tests for the private layout load: it verifies the session over
 * `/api/auth/renew` and tells the login page why an unauthenticated visitor
 * was sent there.
 */
import { isRedirect } from "@sveltejs/kit";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearSessionNotice, isSessionEnded, noticeLoggedOut, sessionNotice } from "$lib/session-notice.svelte";
import { load } from "./+layout";

const mocks = vi.hoisted(() => ({ renew: vi.fn() }));

const electron = vi.hoisted(() => ({ isElectron: { value: false }, isElectronSession: false }));

vi.mock("$lib/use/useElectronEnv.svelte", () => ({
  isElectron: electron.isElectron,
  get isElectronSession() {
    return electron.isElectronSession;
  },
}));

vi.mock("$lib/api/auth", () => ({
  authApi: {
    renew: { call: mocks.renew },
  },
}));

/** The subset of the api response the layout reads */
function response(status: number, data: unknown = null) {
  return { status, data, is: (code: number) => code === status };
}

/**
 * Run a load that must throw a SvelteKit redirect and return it.
 *
 * Args:
 *     promise (Promise<unknown>): The load call
 *
 * Returns:
 *     Promise<{ status: number; location: string }>: The redirect error
 */
async function redirectOf(promise: Promise<unknown>) {
  try {
    await promise;
  } catch (error) {
    if (!isRedirect(error)) throw error;
    return error;
  }
  throw new Error("expected the load to redirect");
}

beforeEach(() => {
  vi.clearAllMocks();
  clearSessionNotice();
  electron.isElectron.value = false;
  electron.isElectronSession = false;
});

describe("TestPrivateLayoutLoad", () => {
  it("keeps the session when renew succeeds", async () => {
    mocks.renew.mockResolvedValue(response(200));

    await expect(load({} as never)).resolves.toEqual({ success: true, data: null });
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });

  it("records an expired session before redirecting on 401", async () => {
    mocks.renew.mockResolvedValue(response(401, { err: "AUTH_TOKEN_INVALID" }));

    const redirect = await redirectOf(load({} as never) as never);

    expect(redirect.status).toBe(307);
    expect(redirect.location).toBe("/auth");
    expect(sessionNotice.value).toEqual({ kind: "expired", error: null });
    expect(isSessionEnded()).toBe(true);
  });

  it("keeps the backend reason of a 403 refusal", async () => {
    mocks.renew.mockResolvedValue(response(403, { err: "DEPLOY_PASSWORD_NOT_SET" }));

    await redirectOf(load({} as never) as never);

    expect(sessionNotice.value).toEqual({
      kind: "expired",
      error: { err: "DEPLOY_PASSWORD_NOT_SET" },
    });
  });

  it("skips the renew request when the session already ended", async () => {
    noticeLoggedOut();

    const redirect = await redirectOf(load({} as never) as never);

    expect(redirect.status).toBe(307);
    expect(redirect.location).toBe("/auth");
    expect(mocks.renew).not.toHaveBeenCalled();
    expect(sessionNotice.value).toEqual({ kind: "logged-out", error: null });
  });

  it("still asks renew for the electron client after a logout", async () => {
    // the desktop client's own token makes renew succeed: it is not locked
    // out by a logout in the remote browser
    noticeLoggedOut();
    electron.isElectron.value = true;
    mocks.renew.mockResolvedValue(response(200));

    await expect(load({} as never)).resolves.toEqual({ success: true, data: null });
    expect(mocks.renew).toHaveBeenCalledTimes(1);
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });

  it("still asks renew for an embedded electron session after a logout", async () => {
    noticeLoggedOut();
    electron.isElectronSession = true;
    mocks.renew.mockResolvedValue(response(200));

    await expect(load({} as never)).resolves.toEqual({ success: true, data: null });
    expect(mocks.renew).toHaveBeenCalledTimes(1);
  });
});
