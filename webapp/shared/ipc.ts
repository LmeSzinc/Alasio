// IPC channel names, shared by the main process, preload and renderer types.
// Channels are declared once here so that a typo can never silently break a
// channel across the process boundary.

// Renderer -> Main, fire-and-forget (ipcRenderer.send / ipcMain.on)
export const IPC_WINDOW_MINIMIZE = "window:minimize";
export const IPC_WINDOW_MAXIMIZE = "window:maximize";
export const IPC_WINDOW_HIDE = "window:hide";
export const IPC_SHARED_STATE_SET_LANGUAGE = "shared-state:set-language";
export const IPC_SHARED_STATE_SET_THEME = "shared-state:set-theme";
export const IPC_SHARED_STATE_SET_DPI_SCALING = "shared-state:set-dpi-scaling";
// Route of the embedded web app, reported on every navigation so the main
// process can reopen it when the window is reloaded (see shared/embeddedRoute).
export const IPC_EMBEDDED_ROUTE_SET = "embedded-route:set";

// Renderer -> Main, request/response (ipcRenderer.invoke / ipcMain.handle)
export const IPC_WINDOW_CONFIRM_CLOSE = "window:confirm-close";
// Current maximize state of the main window. The renderer reads it once on
// startup because the window can already be maximized before it subscribes
// (--window=maximize).
export const IPC_WINDOW_IS_MAXIMIZED = "window:is-maximized";
export const IPC_SHARED_STATE_GET = "shared-state:get";
export const IPC_BACKEND_START = "backend:start";
// Error page retry: reload deploy.yaml. Only handled while the app is in the
// config error state; once the backend is running the request is ignored.
export const IPC_CONFIG_RELOAD = "config:reload";
// Subscribe to the startup log stream: the invoke reply replays the full
// buffered startup log (chronological), lines recorded after the
// subscription arrive through the IPC_BACKEND_LOG push channel.
export const IPC_BACKEND_LOG_SUBSCRIBE = "backend:log-subscribe";

// Renderer -> Main, synchronous request/response (ipcRenderer.sendSync /
// ipcMain.on + event.returnValue). Read once at renderer startup so the
// first paint already renders with the host's display theme (no light
// flash before the async IPC round trip resolves).
export const IPC_SHARED_STATE_GET_SYNC = "shared-state:get-sync";
// Remembered route of the embedded web app, read once at renderer startup (the
// iframe has to be mounted at it on the first paint). Null when the frontend
// never reported one in this app run.
export const IPC_EMBEDDED_ROUTE_GET_SYNC = "embedded-route:get-sync";

// Main -> Renderer, events (webContents.send / ipcRenderer.on)
// Maximize state change of the main window, pushed on every maximize /
// unmaximize so the title bar buttons never drift from the real window.
export const IPC_WINDOW_MAXIMIZED_CHANGE = "window:maximized-change";
export const IPC_BACKEND_LOG = "backend:log";
export const IPC_BACKEND_READY = "backend:ready";
export const IPC_CONFIRM_CLOSE = "confirm-close";
export const IPC_SHUTDOWN_STAGE = "shutdown:stage";
export const IPC_SHARED_STATE_UPDATE = "shared-state:update";
