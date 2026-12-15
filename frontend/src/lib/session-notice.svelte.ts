// Why the user was sent back to the login page, and whether this document
// already knows its session is over.
//
// The login page is the only page an unauthenticated browser can open, but
// the navigation that lands there is silent: a user who logged out (or whose
// session expired) and pressed Back would see the URL change and come back
// with no explanation. The notice records the reason before the navigation so
// the login page can tell them why.
//
// Kinds:
// - "logged-out": the user ended this session from the settings tool.
// - "expired": the login layer refused the session (renew 401/403, ws close
//   4001): the cookie was cleared or the session no longer exists.
//
// The first notice wins: a logout followed by a Back navigation whose renew
// check fails keeps "logged-out" instead of being overwritten by "expired".
//
// The state lives in memory for the lifetime of the document: it is enough to
// stop a Back navigation in the same page session from calling renew again. A
// full reload starts a fresh document, so the next private navigation asks
// renew once and records "expired" when the backend refuses it.
import type { jwtError } from "$lib/api/auth";

export type SessionNoticeKind = "logged-out" | "expired";

export interface SessionNotice {
  kind: SessionNoticeKind;
  /** Backend error that ended the session (403), translated on the login page */
  error: jwtError | null;
}

// Exported as an object reference (read via `.value`): svelte 5 forbids
// exporting $state that is reassigned, so the mutable value lives on a
// property instead of the exported binding itself.
export const sessionNotice = $state<{ value: SessionNotice | null }>({ value: null });

/**
 * Record an explicit logout: the user asked to end the session.
 */
export function noticeLoggedOut() {
  sessionNotice.value = { kind: "logged-out", error: null };
}

/**
 * Record a session the login layer refused. An existing notice is kept so an
 * explicit logout is not rewritten by a later failed renew check.
 *
 * Args:
 *     error (jwtError | null): Backend error that refused the session, if any
 */
export function noticeExpired(error: jwtError | null = null) {
  if (sessionNotice.value) return;
  sessionNotice.value = { kind: "expired", error };
}

/**
 * Forget the notice: a new session started or the login succeeded.
 */
export function clearSessionNotice() {
  sessionNotice.value = null;
}

/**
 * Returns:
 *     bool: True when this document already knows its session is over (an
 *         explicit logout or a refused renew), so a renew request would only
 *         fail again
 */
export function isSessionEnded(): boolean {
  return sessionNotice.value !== null;
}
