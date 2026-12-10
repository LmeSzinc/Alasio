import * as path from "path";
import { app, ipcMain } from "electron";
import { IPC_BACKEND_LOG_SUBSCRIBE, IPC_BACKEND_START } from "../shared/ipc";
import { appState } from "./app-state";
import { registerTokenInjection, setBackendStatusCallback, startBackend, subscribeBackendLogs } from "./backend";
import { loadConfig } from "./config";
import { setupEmbeddedRouteIPC } from "./embedded-route";
import { getMainWindow } from "./main-window";
import { registerAppProtocol } from "./protocol";
import { initSharedState, setBackendStatus, setRoute, setupSharedStateIPC } from "./shared-state";
import { createTray } from "./tray";
import { createWindow, ensureWindow, setupQuitGuard, setupWindowIPC } from "./window";

// Disable GPU and configure Electron
app.disableHardwareAcceleration();
app.commandLine.appendSwitch("no-sandbox");
app.commandLine.appendSwitch("disable-http-cache");
app.commandLine.appendSwitch("no-proxy-server");

// Wire backend startup status into shared state so the loading/setup
// pages can show the running/failure states. Injected here (instead of
// backend.ts importing shared-state) to keep the module graph acyclic:
// shared-state registers an appState.onChange listener at module scope,
// and a direct import would create the cycle shared-state -> app-state ->
// backend -> shared-state. By this point every module has finished
// loading.
setBackendStatusCallback(setBackendStatus);

// Load the deploy config synchronously before app ready: the dpi scaling
// preference must be applied as a Chromium command-line switch
// (force-device-scale-factor), which only takes effect when appended
// before app ready. loadConfig() is pure node code (path/fs/yaml) and
// touches no electron API, so calling it at module level is safe. The
// loaded values (lang/theme/backend host/port) are then consumed in the
// ready handler below; on failure only appState.configError is set and
// the error page is shown.
loadConfig();
// Dpi scaling only affects the electron window through its startup
// parameters: true (default) follows the system DPI scaling (no switch),
// false forces scale factor 1 so the window renders at 100%. Changes to
// the preference therefore apply on the next launch.
if (!appState.dpiScaling) {
  app.commandLine.appendSwitch("force-device-scale-factor", "1");
}

// Single instance lock
const gotTheLock = app.requestSingleInstanceLock();

// Register the app:// protocol serving the built renderer (must be before app ready)
registerAppProtocol(path.join(__dirname, "../renderer"));

if (!gotTheLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    const win = getMainWindow();
    if (win) {
      if (win.isMinimized()) win.restore();
      if (!win.isVisible()) win.show();
      win.focus();
    }
  });

  app.whenReady().then(async () => {
    // The config was already loaded at module level (before app ready)
    // so the dpi scaling could be applied as a Chromium command-line
    // switch. On failure only appState.configError is set and the error
    // page is shown below.
    // Register the nativeTheme listener and derive the initial display
    // values (must happen after app ready).
    appState.init();

    // Inject X-Alasio-Token into local backend requests (http + ws).
    // Registered once; the callback reads the live authToken variable.
    registerTokenInjection();

    // Route of the embedded web app, kept in main memory across a window
    // reload. Registered before any window exists: the renderer reads it
    // synchronously while its first page renders.
    setupEmbeddedRouteIPC();

    // Handle config errors
    if (appState.configError) {
      initSharedState({
        backendPort: 22267,
        route: "error",
        isFirstTimeSetup: false,
      });

      // IPC first, for the same reason as the normal startup below.
      setupSharedStateIPC();
      setupWindowIPC();

      createWindow();

      setRoute("error", appState.configError.type, appState.configError.currentPath);

      createTray(appState.displayLang);
      return;
    }

    // Initialize shared state
    initSharedState({
      backendPort: appState.backendPort,
      route: appState.isFirstTimeSetup ? "setup" : "loading",
      isFirstTimeSetup: appState.isFirstTimeSetup,
    });

    // Setup IPC before the window exists: the renderer's pre-paint script
    // reads the shared state synchronously (getSharedStateSync), and the
    // window starts loading as soon as createWindow() returns. Registering
    // the handlers first means the read can never run before its handler is
    // installed (a missing handler does not throw, it answers undefined, and
    // the first paint would silently fall back to light).
    setupSharedStateIPC();
    setupWindowIPC();

    // Create window
    createWindow();

    // Startup log subscription: the invoke reply replays the buffered
    // startup log (chronological snapshot); lines recorded after the
    // subscription are pushed through IPC_BACKEND_LOG by backend.ts.
    ipcMain.handle(IPC_BACKEND_LOG_SUBSCRIBE, () => subscribeBackendLogs());

    // Start the backend on first-time setup: the setup page has already
    // saved the language/theme into the AppState (via setLanguage/
    // setTheme IPC), and the backend persists them into deploy.yaml once
    // it is ready (broadcastPrefs).
    ipcMain.handle(IPC_BACKEND_START, async () => {
      try {
        await startBackend(appState.pythonExecutable, appState.rootPath, appState.backendHost, appState.backendPort);
        setRoute("app");
      } catch (err) {
        // The failure was already published to the renderer through shared
        // state (setBackendStatus in startBackend), so the current page
        // (loading/setup) stays put and shows the failure hint with a retry
        // action instead of navigating to the error route.
        console.error("Failed to start backend:", err);
      }
    });

    // Create tray
    createTray(appState.displayLang);

    // Start backend if not first time setup
    if (!appState.isFirstTimeSetup) {
      try {
        await startBackend(appState.pythonExecutable, appState.rootPath, appState.backendHost, appState.backendPort);
        setRoute("app");
      } catch (err) {
        // Stay on the loading page: the failure is published through shared
        // state (setBackendStatus in startBackend), and the loading page
        // shows the failure hint with a retry button.
        console.error("Failed to start backend:", err);
      }
    }
  });

  // No window left means the process is on its way out: both quit paths (the
  // title bar X through the confirmation, the tray Exit) end in quitApp(),
  // and the app has no windowless mode to fall back to. Quitting here instead
  // of keeping a dock or taskbar entry alive keeps the rule "a window exists
  // or the app does not".
  app.on("window-all-closed", () => {
    app.quit();
  });

  // macOS activation (dock icon, re-launch): reveal the window, rebuilding it
  // when it is gone. Never emitted on windows and linux.
  app.on("activate", ensureWindow);

  // Cmd+Q and the dock's Quit item request an application quit, which electron
  // turns into a close of every window. The close guard would cancel that and
  // the app would stay open, so those requests are routed through the same
  // shutdown as the title bar and the tray.
  setupQuitGuard();
}
