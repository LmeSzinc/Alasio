import { appState } from "./app-state";
import { loadConfig } from "./config";
import { setRoute, setStartupConfig } from "./shared-state";

/**
 * Reload deploy.yaml after a config error and route to the page matching the
 * loaded config.
 *
 * Only handled while appState.configError is set: once the config loaded (the
 * backend is starting or running), deploy.yaml is not reloaded again. On a
 * still broken config the error route is re-published with the new error type
 * and path. On success the startup config is applied to shared state, the app
 * leaves the error route and, unless this is the first-time setup, the caller
 * starts the backend.
 *
 * Args:
 *     startBackend (function): Starts the backend for the freshly loaded
 *         config; called without awaiting so the reload reply can return
 *         while the loading page shows the startup log
 *
 * Returns:
 *     bool: True when the config loaded and the app left the error route
 */
export function reloadConfigFromError(startBackend: () => void): boolean {
  // The error page is the only entry point, and only a broken config may be
  // reloaded: a running backend keeps its startup arguments and config.
  if (!appState.configError) return false;

  loadConfig();
  // loadConfig() writes the config fields directly; re-derive the display
  // values and notify listeners so the tray, shared state and renderer follow
  // the reloaded language/theme/dpi values.
  appState.refreshFromConfig();

  if (appState.configError) {
    setRoute("error", appState.configError.type, appState.configError.currentPath);
    return false;
  }

  setStartupConfig({
    backendPort: appState.backendPort,
    isFirstTimeSetup: appState.isFirstTimeSetup,
  });

  if (appState.isFirstTimeSetup) {
    setRoute("setup");
    return true;
  }

  setRoute("loading");
  startBackend();
  return true;
}
