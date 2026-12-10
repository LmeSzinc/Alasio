import type { BrowserWindow } from "electron";

// The one main window of the app.
//
// window.ts creates the window, but several modules talk to it (the window
// IPC, the shared state, the backend startup log, the tray), and a per-module
// copy of the reference goes stale: electron destroys the window from more
// than one path (tray exit, the close confirmation, a crashed renderer), and
// every access on a destroyed BrowserWindow throws "Object has been
// destroyed". Keeping the reference in one place, dropping it on "closed" and
// routing every send through sendToRenderer() keeps the destroyed state out
// of the callers.
let mainWindow: BrowserWindow | null = null;

/**
 * Register the main window. Called by createWindow() right after the
 * BrowserWindow exists; the reference is dropped again on "closed".
 *
 * Args:
 *     window (BrowserWindow): The window to register
 */
export function setMainWindow(window: BrowserWindow) {
  mainWindow = window;
  // "closed" fires once the window and its webContents are gone. The
  // identity check keeps a late event of a replaced window from clearing
  // the current one.
  window.once("closed", () => {
    if (mainWindow === window) {
      mainWindow = null;
    }
  });
}

/**
 * Get the main window.
 *
 * Returns:
 *     BrowserWindow | null: The window, or null when there is none (not
 *         created yet, or already destroyed)
 */
export function getMainWindow(): BrowserWindow | null {
  const target = mainWindow;
  // A destroyed window throws on nearly every access, so report it as
  // absent instead of handing it out.
  if (!target || target.isDestroyed()) {
    return null;
  }
  return target;
}

/**
 * Send a message to the renderer, ignoring windows that are already gone.
 *
 * The senders outlive the window: the shutdown flow keeps reporting progress
 * while the window may have been destroyed by another path, and a backend
 * that finishes starting after the user closed the window still reaches its
 * ready branch.
 *
 * Args:
 *     channel (str): IPC channel name
 *     args (list[any]): Payload of the message
 */
export function sendToRenderer(channel: string, ...args: unknown[]) {
  const target = getMainWindow();
  if (!target) {
    return;
  }
  // The webContents can be destroyed on its own (a crashed renderer) while
  // the window object still lives.
  if (target.webContents.isDestroyed()) {
    return;
  }
  target.webContents.send(channel, ...args);
}
