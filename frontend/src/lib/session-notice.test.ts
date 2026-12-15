/**
 * Tests for the session notice shown on the login page and the in-memory
 * "session ended" marker that keeps the private layout from replaying a
 * renew request that can only fail.
 */
import { beforeEach, describe, expect, it } from "vitest";
import {
  clearSessionNotice,
  isSessionEnded,
  noticeExpired,
  noticeLoggedOut,
  sessionNotice,
} from "./session-notice.svelte";

beforeEach(() => {
  clearSessionNotice();
});

describe("TestSessionNotice", () => {
  it("starts empty", () => {
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });

  it("records an explicit logout", () => {
    noticeLoggedOut();
    expect(sessionNotice.value).toEqual({ kind: "logged-out", error: null });
    expect(isSessionEnded()).toBe(true);
  });

  it("records an expired session with an optional backend error", () => {
    noticeExpired({ err: "DEPLOY_PASSWORD_NOT_SET" });
    expect(sessionNotice.value).toEqual({
      kind: "expired",
      error: { err: "DEPLOY_PASSWORD_NOT_SET" },
    });
    expect(isSessionEnded()).toBe(true);

    clearSessionNotice();
    noticeExpired();
    expect(sessionNotice.value).toEqual({ kind: "expired", error: null });
  });

  it("keeps the first notice", () => {
    // a Back navigation after an explicit logout fails the renew check with
    // 401; the user should still read that they logged out
    noticeLoggedOut();
    noticeExpired({ err: "AUTH_TOKEN_INVALID" });
    expect(sessionNotice.value).toEqual({ kind: "logged-out", error: null });
  });

  it("clears on request", () => {
    noticeExpired();
    clearSessionNotice();
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });
});
