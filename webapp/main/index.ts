import * as path from "path";
import { app, dialog, ipcMain } from "electron";
import { IPC_BACKEND_LOG_SUBSCRIBE, IPC_BACKEND_START, IPC_CONFIG_RELOAD } from "../shared/ipc";
import { appState } from "./app-state";
import { registerTokenInjection, setBackendStatusCallback, startBackend, subscribeBackendLogs } from "./backend";
import { loadConfig } from "./config";
import { reloadConfigFromError } from "./config-reload";
import { devShmErrorMessage, shouldReportDevShmCrash } from "./dev-shm";
import { setupEmbeddedRouteIPC } from "./embedded-route";
import { getMainWindow } from "./main-window";
import { registerAppProtocol } from "./protocol";
import { initSharedState, setBackendStatus, setRoute, setupSharedStateIPC } from "./shared-state";
import { createTray } from "./tray";
import { createWindow, ensureWindow, setupQuitGuard, setupWindowIPC } from "./window";

/**
 * Start the backend with the loaded config and enter the app page on success.
 *
 * Failures stay on the current page (loading/setup): startBackend publishes
 * the failure through shared state so the page shows the retry action.
 */
async function startBackendFromConfig(): Promise<void> {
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
}

// Disable GPU and configure Electron
app.disableHardwareAcceleration();
app.commandLine.appendSwitch("no-sandbox");
app.commandLine.appendSwitch("disable-http-cache");
app.commandLine.appendSwitch("no-proxy-server");

let devShmCrashReported = false;

/**
 * Report a /dev/shm failure after a Chromium process crashed.
 *
 * The directory is only checked here, on the crash path: a normal startup
 * does no probe. A renderer that aborts while creating shared memory leaves
 * the window hidden forever, so report the cause on stderr and in an error
 * dialog instead of failing silently.
 *
 * Args:
 *     reason (str): Crash reason of the process-gone event
 */
function reportDevShmCrash(reason: string): void {
  if (devShmCrashReported) return;
  const devShmReason = shouldReportDevShmCrash(
    reason,
    process.platform,
    app.commandLine.hasSwitch("disable-dev-shm-usage"),
  );
  if (!devShmReason) return;
  devShmCrashReported = true;
  const message = devShmErrorMessage(devShmReason);
  console.error(message);
  dialog.showErrorBox("Alasio", message);
  app.exit(1);
}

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

  // A renderer or GPU process that aborts while creating shared memory is the
  // visible symptom of an unusable /dev/shm on Linux.
  app.on("web-contents-created", (_event, contents) => {
    contents.on("render-process-gone", (_event, details) => reportDevShmCrash(details.reason));
  });
  app.on("child-process-gone", (_event, details) => {
    if (details.type === "GPU") reportDevShmCrash(details.reason);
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

    // Pick the initial route: the error page for a broken config, otherwise
    // the normal startup route.
    const configError = appState.configError;
    initSharedState({
      backendPort: appState.backendPort,
      route: configError ? "error" : appState.isFirstTimeSetup ? "setup" : "loading",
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

    // Backend log subscription: the invoke reply replays the buffered
    // startup log (chronological snapshot); lines recorded after the
    // subscription are pushed through IPC_BACKEND_LOG by backend.ts.
    // Registered unconditionally: the error page can reload a broken config
    // and land on loading/setup, where this channel is used. ipcMain.handle
    // throws on duplicate registration, so it is installed exactly once here.
    ipcMain.handle(IPC_BACKEND_LOG_SUBSCRIBE, () => subscribeBackendLogs());

    // Start or retry the backend. Registered unconditionally for the same
    // reason: the setup and loading pages use it after a config reload too.
    ipcMain.handle(IPC_BACKEND_START, startBackendFromConfig);

    // Error page retry: reload deploy.yaml and leave the error route when the
    // config is fixed. Only handled in the config error state. The in-flight
    // flag keeps a double click from reloading twice before the first run
    // returns.
    let configReloading = false;
    ipcMain.handle(IPC_CONFIG_RELOAD, () => {
      if (configReloading) return false;
      configReloading = true;
      try {
        return reloadConfigFromError(() => {
          // Not awaited: the reply reaches the error page at once and the
          // loading page takes over while the backend starts.
          void startBackendFromConfig();
        });
      } finally {
        configReloading = false;
      }
    });

    // Create window
    createWindow();

    if (configError) {
      setRoute("error", configError.type, configError.currentPath);
      createTray(appState.displayLang);
      return;
    }

    // Create tray
    createTray(appState.displayLang);

    // First-time setup waits for the setup page's Start button: the page has
    // already saved the language/theme into the AppState (via setLanguage/
    // setTheme IPC), and the backend persists them into deploy.yaml once
    // ready (broadcastPrefs).
    if (!appState.isFirstTimeSetup) {
      await startBackendFromConfig();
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
