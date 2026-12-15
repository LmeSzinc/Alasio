/**
 * Submission behavior of the login page.
 *
 * The form is the single entry point: the submit button and the Enter key both
 * reach login() through the form event, and an in-flight login drops further
 * submissions. The backend counts every failed login against fail2ban (five
 * attempts, then the IP is banned for ten minutes), so a click that reached the
 * endpoint twice — the button's own click handler plus the form submit — spent
 * two attempts for one mistake.
 *
 * An empty password is a legitimate submission and the button is never
 * disabled on it: the backend is the authority on what an empty password
 * means. A deployment without a password answers 403 DEPLOY_PASSWORD_NOT_SET
 * (which is the only hint a remote visitor can get), the desktop client is
 * admitted by its electron token and an empty password matching the empty
 * configured one logs it back in, and a configured password simply rejects the
 * attempt like any wrong one.
 */
import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { beforeNavigate, goto } from "$app/navigation";
import { t } from "$lib/i18n";
import {
  clearSessionNotice,
  isSessionEnded,
  noticeExpired,
  noticeLoggedOut,
  sessionNotice,
} from "$lib/session-notice.svelte";
import Page from "./+page.svelte";

// Hoisted: the component module is imported before this file's body runs, and
// the mock factory needs the fn before that import is evaluated
const mocks = vi.hoisted(() => ({ login: vi.fn() }));

const electron = vi.hoisted(() => ({
  embedded: false,
  isElectron: { value: false },
  isElectronSession: false,
}));

vi.mock("$lib/use/useElectronEnv.svelte", () => ({
  electronEnv: {
    get embedded() {
      return electron.embedded;
    },
  },
  isElectron: electron.isElectron,
  get isElectronSession() {
    return electron.isElectronSession;
  },
  reportRoute: vi.fn(),
}));

vi.mock("$lib/api/auth", () => ({
  authApi: {
    login: { call: mocks.login },
    renew: { call: vi.fn() },
  },
}));

/** The subset of the api response the page reads */
function response(status: number, data: unknown = null) {
  return { status, data, is: (code: number) => code === status };
}

let mounted: Record<string, any> | undefined;
let target: HTMLElement;
let button: HTMLButtonElement;
let form: HTMLFormElement;

interface FakeNavigation {
  type: string;
  to: { url: URL } | null;
  cancel: ReturnType<typeof vi.fn>;
}

let guard: ((navigation: FakeNavigation) => void) | undefined;

function render() {
  target = document.createElement("div");
  document.body.appendChild(target);
  mounted = mount(Page, { target });
  button = target.querySelector("button[type=submit]") as HTMLButtonElement;
  form = target.querySelector("form") as HTMLFormElement;
  guard = vi.mocked(beforeNavigate).mock.calls.at(-1)?.[0] as typeof guard;
}

/**
 * One press of the submit button, as a browser runs it: the button's own click
 * handling first, then the form's submit event its activation behavior
 * dispatches. jsdom does not implement form submission, so the submit event is
 * dispatched here instead of being triggered by the click.
 */
function pressButton() {
  button.click();
  form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
}

/** One press of the Enter key in the form */
function pressEnter() {
  form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
}

beforeEach(() => {
  vi.clearAllMocks();
  electron.isElectron.value = false;
  electron.isElectronSession = false;
  clearSessionNotice();
  render();
});

afterEach(() => {
  if (mounted) unmount(mounted);
  mounted = undefined;
  target.remove();
});

describe("TestLoginSubmission", () => {
  it("button stays enabled with an empty password", () => {
    expect(button.disabled).toBe(false);
  });

  it("button submits the form it lives outside of", () => {
    // the button sits in the card footer, outside the form element: without
    // the form attribute a click would not submit anything
    expect(button.form).toBe(form);
  });

  it("hints that the electron client needs no password", () => {
    electron.isElectron.value = true;
    unmount(mounted!);
    target.remove();
    render();

    expect(target.textContent).toContain(t.Auth.ElectronHint());
  });

  it("does not show the electron hint in a remote browser", () => {
    expect(target.textContent).not.toContain(t.Auth.ElectronHint());
  });

  it("tells the user who just logged out why they are here", () => {
    noticeLoggedOut();
    unmount(mounted!);
    target.remove();
    render();

    expect(target.textContent).toContain(t.Auth.NoticeLoggedOut());
  });

  it("tells the user an expired session brought them back", () => {
    noticeExpired();
    unmount(mounted!);
    target.remove();
    render();

    expect(target.textContent).toContain(t.Auth.NoticeExpired());
  });

  it("shows the backend reason when the session was refused", () => {
    noticeExpired({ err: "DEPLOY_PASSWORD_NOT_SET" });
    unmount(mounted!);
    target.remove();
    render();

    expect(target.textContent).toContain(t.Auth.ErrDeployPasswordNotSet());
  });

  it("cancels a popstate back to a private path after the session ended", () => {
    noticeLoggedOut();
    const navigation: FakeNavigation = {
      type: "popstate",
      to: { url: new URL("http://127.0.0.1:5173/dev/setting") },
      cancel: vi.fn(),
    };

    guard!(navigation);

    expect(navigation.cancel).toHaveBeenCalledTimes(1);
  });

  it("lets a popstate back pass while the session is alive", () => {
    const navigation: FakeNavigation = {
      type: "popstate",
      to: { url: new URL("http://127.0.0.1:5173/dev/setting") },
      cancel: vi.fn(),
    };

    guard!(navigation);

    expect(navigation.cancel).not.toHaveBeenCalled();
  });

  it("leaves the electron client's own authentication alone", () => {
    noticeLoggedOut();
    electron.isElectron.value = true;
    const navigation: FakeNavigation = {
      type: "popstate",
      to: { url: new URL("http://127.0.0.1:5173/dev/setting") },
      cancel: vi.fn(),
    };

    guard!(navigation);

    expect(navigation.cancel).not.toHaveBeenCalled();
  });

  it("leaves an embedded electron session alone", () => {
    noticeLoggedOut();
    electron.isElectronSession = true;
    const navigation: FakeNavigation = {
      type: "popstate",
      to: { url: new URL("http://127.0.0.1:5173/dev/setting") },
      cancel: vi.fn(),
    };

    guard!(navigation);

    expect(navigation.cancel).not.toHaveBeenCalled();
  });

  it("does not cancel a goto or a popstate that stays on the login page", () => {
    noticeLoggedOut();
    const gotoNavigation: FakeNavigation = {
      type: "goto",
      to: { url: new URL("http://127.0.0.1:5173/") },
      cancel: vi.fn(),
    };
    const authNavigation: FakeNavigation = {
      type: "popstate",
      to: { url: new URL("http://127.0.0.1:5173/auth") },
      cancel: vi.fn(),
    };

    guard!(gotoNavigation);
    guard!(authNavigation);

    expect(gotoNavigation.cancel).not.toHaveBeenCalled();
    expect(authNavigation.cancel).not.toHaveBeenCalled();
  });

  it("sends one request per press", async () => {
    mocks.login.mockResolvedValue(response(401, { err: "FAIL2BAN_LOGIN_FAILED", data: { remain: 4 } }));

    // the click fires the submit event on top of the click itself: both must
    // end up in a single attempt
    pressButton();
    await vi.waitFor(() => expect(mocks.login).toHaveBeenCalledTimes(1));
    expect(mocks.login).toHaveBeenCalledWith("");

    // the Enter key is the same entry point, and a settled attempt frees the
    // form again for the next one
    pressEnter();
    await vi.waitFor(() => expect(mocks.login).toHaveBeenCalledTimes(2));
  });

  it("drops the submissions of an in-flight login", () => {
    mocks.login.mockReturnValue(new Promise(() => {}));

    pressButton();
    pressButton();
    pressEnter();

    expect(mocks.login).toHaveBeenCalledTimes(1);
  });

  it("shows the reason of a deployment without a password", async () => {
    mocks.login.mockResolvedValue(response(403, { err: "DEPLOY_PASSWORD_NOT_SET" }));

    pressButton();

    await vi.waitFor(() => expect(target.textContent).toContain(t.Auth.ErrDeployPasswordNotSet()));
  });

  it("enters the app on a successful login and stays busy meanwhile", async () => {
    mocks.login.mockResolvedValue(response(200));

    pressButton();

    await vi.waitFor(() => expect(goto).toHaveBeenCalledWith("/", { replaceState: true }));
    // a resubmission would mint a second token while the navigation is in
    // flight, so the form stays busy
    pressButton();
    expect(mocks.login).toHaveBeenCalledTimes(1);
    expect(button.disabled).toBe(true);
  });

  it("clears the session notice after a successful login", async () => {
    noticeLoggedOut();
    mocks.login.mockResolvedValue(response(200));

    pressButton();

    await vi.waitFor(() => expect(goto).toHaveBeenCalledWith("/", { replaceState: true }));
    expect(sessionNotice.value).toBeNull();
    expect(isSessionEnded()).toBe(false);
  });

  it("frees the form again when the navigation fails", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    mocks.login.mockResolvedValue(response(200));
    vi.mocked(goto).mockRejectedValueOnce(new Error("navigation superseded"));

    pressButton();

    // the cookie is already set, so the page must not stay on a button that
    // can never be pressed again
    await vi.waitFor(() => expect(errorSpy).toHaveBeenCalled());
    await vi.waitFor(() => expect(button.disabled).toBe(false));

    pressButton();
    await vi.waitFor(() => expect(mocks.login).toHaveBeenCalledTimes(2));
    errorSpy.mockRestore();
  });
});
