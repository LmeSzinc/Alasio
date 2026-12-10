/**
 * Unit tests for the main window registry.
 *
 * The registry exists because a destroyed BrowserWindow throws on nearly every
 * access: these tests pin that a destroyed window (or one whose webContents is
 * gone) is never touched, and that a closed window is forgotten instead of
 * being handed out again.
 *
 * electron is not started: the module under test imports its types only, and a
 * fake window is enough to observe the decisions it makes.
 */
import { describe, expect, it, vi } from "vitest";
import type { BrowserWindow } from "electron";

interface FakeWebContents {
  send: ReturnType<typeof vi.fn>;
  destroyed: boolean;
  isDestroyed: () => boolean;
}

interface FakeWindow {
  webContents: FakeWebContents;
  closed: Array<() => void>;
  destroyed: boolean;
  isDestroyed: () => boolean;
  once: (event: string, listener: () => void) => void;
  emitClosed: () => void;
}

/**
 * Fake BrowserWindow that records sends and "closed" listeners.
 *
 * Args:
 *     options (object): `destroyed` marks the window as already destroyed,
 *         `webContentsDestroyed` marks only its webContents as destroyed
 *
 * Returns:
 *     FakeWindow: The fake, with emitClosed() to fire the electron event
 *         without destroying the fake window
 */
function makeWindow(options: { destroyed?: boolean; webContentsDestroyed?: boolean } = {}): FakeWindow {
  const contents: FakeWebContents = {
    send: vi.fn(),
    destroyed: options.webContentsDestroyed ?? false,
    isDestroyed: () => contents.destroyed,
  };
  const win: FakeWindow = {
    webContents: contents,
    closed: [],
    destroyed: options.destroyed ?? false,
    isDestroyed: () => win.destroyed,
    once: (event, listener) => {
      if (event === "closed") win.closed.push(listener);
    },
    emitClosed: () => {
      // A real window is destroyed by the time 'closed' arrives. The flag is
      // left alone here so a test can observe the registry dropping the
      // reference itself instead of passing through the isDestroyed() guard.
      for (const listener of win.closed.splice(0)) listener();
    },
  };
  return win;
}

function asWindow(fake: FakeWindow): BrowserWindow {
  return fake as unknown as BrowserWindow;
}

/** A fresh registry module: its single window reference starts empty. */
async function loadRegistry() {
  vi.resetModules();
  return await import("./main-window");
}

describe("TestSendToRenderer", () => {
  it("sends the channel and its arguments to a live window", async () => {
    const { sendToRenderer, setMainWindow } = await loadRegistry();
    const win = makeWindow();
    setMainWindow(asWindow(win));

    sendToRenderer("channel", "line", 1);

    expect(win.webContents.send).toHaveBeenCalledExactlyOnceWith("channel", "line", 1);
  });

  it("sends nothing when no window is registered", async () => {
    const { sendToRenderer } = await loadRegistry();

    expect(() => sendToRenderer("channel")).not.toThrow();
  });

  it("does not touch a destroyed window", async () => {
    const { sendToRenderer, setMainWindow } = await loadRegistry();
    const win = makeWindow({ destroyed: true });
    setMainWindow(asWindow(win));

    sendToRenderer("channel");

    expect(win.webContents.send).not.toHaveBeenCalled();
  });

  it("does not send into destroyed webContents", async () => {
    const { sendToRenderer, setMainWindow } = await loadRegistry();
    const win = makeWindow({ webContentsDestroyed: true });
    setMainWindow(asWindow(win));

    sendToRenderer("channel");

    expect(win.webContents.send).not.toHaveBeenCalled();
  });
});

describe("TestWindowLifecycle", () => {
  it("forgets the window once it is closed", async () => {
    const { getMainWindow, sendToRenderer, setMainWindow } = await loadRegistry();
    const win = makeWindow();
    setMainWindow(asWindow(win));

    win.emitClosed();

    expect(getMainWindow()).toBeNull();
    // the fake is still a live window: only dropping the reference stops the
    // send, the isDestroyed() guard cannot cover for it
    sendToRenderer("channel");
    expect(win.webContents.send).not.toHaveBeenCalled();
  });

  it("keeps the current window when an older one closes late", async () => {
    const { getMainWindow, setMainWindow } = await loadRegistry();
    const first = makeWindow();
    const second = makeWindow();
    setMainWindow(asWindow(first));
    setMainWindow(asWindow(second));

    first.emitClosed();

    expect(getMainWindow()).toBe(asWindow(second));
  });
});
