/**
 * Unit tests for the main window lifecycle: how a window is revealed, how
 * ensureWindow() recovers it, and how the quit path leaves nothing behind.
 *
 * electron cannot start in the node test environment, so BrowserWindow is a
 * fake that records what the code does to it. The window frame, load, reveal
 * and destroy are all observable from the fake; nothing is rendered.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BrowserWindow } from "electron";

const { appMock, instances, FakeBrowserWindow, shutdownBackend, ShutdownStage } = vi.hoisted(() => {
  class FakeBrowserWindow {
    static all: FakeBrowserWindow[] = [];

    options: Record<string, unknown>;
    destroyed = false;
    visible = false;
    minimized = false;
    shown = 0;
    hidden = 0;
    focused = 0;
    restored = 0;
    loadedUrl = "";
    listeners = new Map<string, Array<(...args: unknown[]) => void>>();
    onceListeners = new Map<string, Array<(...args: unknown[]) => void>>();
    webContents = {
      send: vi.fn(),
      isDestroyed: () => this.destroyed,
      on: (_event: string, _listener: (...args: unknown[]) => void) => {},
      setWindowOpenHandler: (_handler: () => unknown) => {},
      getURL: () => "app://bundle/",
      openDevTools: () => {},
    };

    constructor(options: Record<string, unknown>) {
      this.options = options;
      FakeBrowserWindow.all.push(this);
    }

    on(event: string, listener: (...args: unknown[]) => void) {
      const bucket = this.listeners.get(event) ?? [];
      bucket.push(listener);
      this.listeners.set(event, bucket);
    }

    once(event: string, listener: (...args: unknown[]) => void) {
      const bucket = this.onceListeners.get(event) ?? [];
      bucket.push(listener);
      this.onceListeners.set(event, bucket);
    }

    /** Fire an event, running the "once" listeners only this time. */
    emit(event: string) {
      const once = this.onceListeners.get(event) ?? [];
      this.onceListeners.delete(event);
      for (const listener of [...(this.listeners.get(event) ?? []), ...once]) {
        listener();
      }
    }

    loadURL(url: string) {
      this.loadedUrl = url;
    }

    show() {
      this.visible = true;
      this.shown += 1;
    }

    hide() {
      this.visible = false;
      this.hidden += 1;
    }

    focus() {
      this.focused += 1;
    }

    isVisible() {
      return this.visible;
    }

    isMinimized() {
      return this.minimized;
    }

    restore() {
      this.minimized = false;
      this.restored += 1;
    }

    isMaximized() {
      return false;
    }

    maximize() {}

    minimize() {
      this.minimized = true;
    }

    isDestroyed() {
      return this.destroyed;
    }

    destroy() {
      this.destroyed = true;
      this.emit("closed");
    }
  }

  return {
    appMock: { quit: vi.fn() },
    instances: FakeBrowserWindow.all,
    FakeBrowserWindow,
    shutdownBackend: vi.fn(),
    ShutdownStage: { WaitingGraceful: "waiting", ForcingGraceful: "forcing", Killing: "killing", Done: "done" },
  };
});

vi.mock("electron", () => ({
  app: appMock,
  ipcMain: { on: vi.fn(), handle: vi.fn() },
  BrowserWindow: FakeBrowserWindow,
}));

vi.mock("./app-state", () => ({
  appState: { displayTheme: "light", displayLang: "en-US" },
}));

vi.mock("./backend", () => ({
  ShutdownStage,
  setQuittingProbe: () => {},
  shutdownBackend,
}));

/** A fresh window module: isQuitting and hasCreatedWindow start clean. */
async function loadWindow() {
  vi.resetModules();
  return await import("./window");
}

/**
 * The fake behind a window the module under test returned.
 *
 * The module is typed against electron's BrowserWindow, while the test only
 * observes the fake's extra bookkeeping (shown/visible/destroyed).
 *
 * Args:
 *     win (BrowserWindow): Window returned by createWindow()
 *
 * Returns:
 *     FakeBrowserWindow: The same object, typed as the fake
 */
function asFake(win: BrowserWindow) {
  return win as unknown as InstanceType<typeof FakeBrowserWindow>;
}

/** Wait for the setImmediate in quitApp() that destroys the window. */
function nextImmediate() {
  return new Promise<void>((resolve) => setImmediate(resolve));
}

const originalArgv = process.argv;

beforeEach(() => {
  instances.length = 0;
  appMock.quit.mockClear();
  shutdownBackend.mockReset();
  // The staged shutdown reports its last stage, then resolves.
  shutdownBackend.mockImplementation(async (onStage: (stage: string) => void) => {
    onStage(ShutdownStage.Done);
  });
  process.argv = [...originalArgv];
});

afterEach(() => {
  process.argv = originalArgv;
});

describe("TestCreateWindow", () => {
  it("registers the window and starts loading the bundled renderer", async () => {
    const { createWindow } = await loadWindow();
    const { getMainWindow } = await import("./main-window");

    const win = asFake(createWindow());

    expect(getMainWindow()).toBe(win);
    expect(win.loadedUrl).toBe("app://bundle/");
    expect(win.visible).toBe(false);
  });

  it("applies the startup mode to the window it creates", async () => {
    process.argv.push("--window=maximize");
    const { createWindow } = await loadWindow();

    const win = asFake(createWindow());
    win.emit("ready-to-show");

    expect(win.shown).toBeGreaterThan(0);
  });

  it("reveals a window rebuilt after startup instead of hiding it for the tray", async () => {
    // --window=tray keeps the launch window hidden. A window rebuilt later is
    // a deliberate request from the user, so the startup mode must not silence
    // it.
    process.argv.push("--window=tray");
    const { createWindow, ensureWindow } = await loadWindow();
    const first = asFake(createWindow());
    first.destroy();

    ensureWindow();

    expect(instances).toHaveLength(2);
    const rebuilt = instances[1];
    expect(rebuilt.visible).toBe(false);
    rebuilt.emit("ready-to-show");
    expect(rebuilt.visible).toBe(true);
    expect(rebuilt.focused).toBe(1);
  });
});

describe("TestEnsureWindow", () => {
  it("does nothing while the startup path has not created a window yet", async () => {
    const { ensureWindow } = await loadWindow();

    ensureWindow();

    expect(instances).toHaveLength(0);
  });

  it("reveals a hidden window instead of building a second one", async () => {
    const { createWindow, ensureWindow } = await loadWindow();
    const win = asFake(createWindow());
    win.hide();

    ensureWindow();

    expect(instances).toHaveLength(1);
    expect(win.visible).toBe(true);
    expect(win.focused).toBe(1);
  });

  it("restores a minimized window", async () => {
    const { createWindow, ensureWindow } = await loadWindow();
    const win = asFake(createWindow());
    win.minimize();

    ensureWindow();

    expect(win.restored).toBe(1);
    expect(win.minimized).toBe(false);
    expect(win.visible).toBe(true);
  });

  it("rebuilds the window once it is destroyed", async () => {
    const { createWindow, ensureWindow } = await loadWindow();
    asFake(createWindow()).destroy();

    ensureWindow();

    expect(instances).toHaveLength(2);
  });

  it("does nothing while the app is quitting", async () => {
    const { createWindow, ensureWindow, quitApp } = await loadWindow();
    const win = asFake(createWindow());

    await quitApp();
    await nextImmediate();
    ensureWindow();

    // the shutdown destroyed the window and no rebuild raced it
    expect(instances).toHaveLength(1);
    expect(win.destroyed).toBe(true);
    expect(appMock.quit).toHaveBeenCalled();
  });
});
