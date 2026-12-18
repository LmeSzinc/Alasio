import { contextBridge, ipcRenderer } from "electron";
import {
  IPC_BACKEND_LOG,
  IPC_BACKEND_LOG_SUBSCRIBE,
  IPC_BACKEND_READY,
  IPC_BACKEND_START,
  IPC_CONFIG_RELOAD,
  IPC_CONFIRM_CLOSE,
  IPC_EMBEDDED_ROUTE_GET_SYNC,
  IPC_EMBEDDED_ROUTE_SET,
  IPC_SHARED_STATE_GET,
  IPC_SHARED_STATE_GET_SYNC,
  IPC_SHARED_STATE_SET_DPI_SCALING,
  IPC_SHARED_STATE_SET_LANGUAGE,
  IPC_SHARED_STATE_SET_THEME,
  IPC_SHARED_STATE_UPDATE,
  IPC_SHUTDOWN_STAGE,
  IPC_WINDOW_CONFIRM_CLOSE,
  IPC_WINDOW_HIDE,
  IPC_WINDOW_IS_MAXIMIZED,
  IPC_WINDOW_MAXIMIZE,
  IPC_WINDOW_MAXIMIZED_CHANGE,
  IPC_WINDOW_MINIMIZE,
} from "../shared/ipc";

const api = {
  // Window controls
  minimizeWindow: () => ipcRenderer.send(IPC_WINDOW_MINIMIZE),
  maximizeWindow: () => ipcRenderer.send(IPC_WINDOW_MAXIMIZE),
  hideWindow: () => ipcRenderer.send(IPC_WINDOW_HIDE),
  confirmClose: () => ipcRenderer.invoke(IPC_WINDOW_CONFIRM_CLOSE),
  // Current maximize state, read once by the title bar on mount (the window
  // can already be maximized before the renderer subscribes to the push).
  isWindowMaximized: () => ipcRenderer.invoke(IPC_WINDOW_IS_MAXIMIZED) as Promise<boolean>,
  // Fires on every maximize/unmaximize, whatever triggered it.
  onWindowMaximizedChange: (callback: (maximized: boolean) => void) => {
    const handler = (_: any, maximized: boolean) => callback(maximized);
    ipcRenderer.on(IPC_WINDOW_MAXIMIZED_CHANGE, handler);
    return () => ipcRenderer.removeListener(IPC_WINDOW_MAXIMIZED_CHANGE, handler);
  },

  // Backend events
  onBackendLog: (callback: (log: string) => void) => {
    const handler = (_: any, log: string) => callback(log);
    ipcRenderer.on(IPC_BACKEND_LOG, handler);
    return () => ipcRenderer.removeListener(IPC_BACKEND_LOG, handler);
  },
  onBackendReady: (callback: () => void) => {
    const handler = () => callback();
    ipcRenderer.on(IPC_BACKEND_READY, handler);
    return () => ipcRenderer.removeListener(IPC_BACKEND_READY, handler);
  },

  // Close flow
  onConfirmClose: (callback: () => void) => {
    const handler = () => callback();
    ipcRenderer.on(IPC_CONFIRM_CLOSE, handler);
    return () => ipcRenderer.removeListener(IPC_CONFIRM_CLOSE, handler);
  },
  onShutdownStage: (callback: (stage: string) => void) => {
    const handler = (_: any, stage: string) => callback(stage);
    ipcRenderer.on(IPC_SHUTDOWN_STAGE, handler);
    return () => ipcRenderer.removeListener(IPC_SHUTDOWN_STAGE, handler);
  },

  // Shared state
  getSharedState: () => ipcRenderer.invoke(IPC_SHARED_STATE_GET),
  // Synchronous variant: read once at renderer startup so the first paint
  // already renders with the host's display theme.
  getSharedStateSync: () => ipcRenderer.sendSync(IPC_SHARED_STATE_GET_SYNC),
  onSharedStateUpdate: (callback: (state: any) => void) => {
    const handler = (_: any, state: any) => callback(state);
    ipcRenderer.on(IPC_SHARED_STATE_UPDATE, handler);
    return () => ipcRenderer.removeListener(IPC_SHARED_STATE_UPDATE, handler);
  },
  setLanguage: (lang: string) => ipcRenderer.send(IPC_SHARED_STATE_SET_LANGUAGE, lang),
  setTheme: (theme: string) => ipcRenderer.send(IPC_SHARED_STATE_SET_THEME, theme),
  setDpiScaling: (dpiScaling: boolean) => ipcRenderer.send(IPC_SHARED_STATE_SET_DPI_SCALING, dpiScaling),

  // Route of the embedded web app. The main process keeps it in memory, so a
  // window reload reopens the page the user was on instead of the app root.
  setEmbeddedRoute: (route: string) => ipcRenderer.send(IPC_EMBEDDED_ROUTE_SET, route),
  // Synchronous variant: the iframe has to be mounted at the remembered route
  // on the first paint, before any async round trip could resolve.
  getEmbeddedRouteSync: () => ipcRenderer.sendSync(IPC_EMBEDDED_ROUTE_GET_SYNC) as string | null,

  // Backend lifecycle
  startBackend: () => ipcRenderer.invoke(IPC_BACKEND_START),
  // Config reload from the error page retry: resolves true when deploy.yaml
  // loaded and the app left the error route, false when the request was
  // ignored or the config is still invalid.
  reloadConfig: () => ipcRenderer.invoke(IPC_CONFIG_RELOAD) as Promise<boolean>,
  // Subscribe to the startup log stream: resolves with the full buffered
  // snapshot (chronological order, oldest first); lines recorded after
  // the subscription arrive through onBackendLog pushes.
  subscribeBackendLogs: () => ipcRenderer.invoke(IPC_BACKEND_LOG_SUBSCRIBE) as Promise<string[]>,
};

// Single source of truth for the API surface exposed to the renderer.
// The renderer imports this type instead of redeclaring the interface.
export type ElectronAPI = typeof api;

contextBridge.exposeInMainWorld("electronAPI", api);
