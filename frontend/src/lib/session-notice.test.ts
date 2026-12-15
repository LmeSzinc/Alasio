/**
 * Tests for the session notice shown on the login page.
 */
import { beforeEach, describe, expect, it } from "vitest";
import { clearSessionNotice, noticeExpired, noticeLoggedOut, sessionNotice } from "./session-notice.svelte";

beforeEach(() => {
  sessionNotice.value = null;
});

describe("TestSessionNotice", () => {
  it("starts empty", () => {
    expect(sessionNotice.value).toBeNull();
  });

  it("records an explicit logout", () => {
    noticeLoggedOut();
    expect(sessionNotice.value).toEqual({ kind: "logged-out", error: null });
  });

  it("records an expired session with an optional backend error", () => {
    noticeExpired({ err: "DEPLOY_PASSWORD_NOT_SET" });
    expect(sessionNotice.value).toEqual({
      kind: "expired",
      error: { err: "DEPLOY_PASSWORD_NOT_SET" },
    });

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
  });
});
