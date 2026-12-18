/**
 * Unit tests for the error page config reload.
 *
 * deploy.yaml lives in an in-memory map behind a mocked fs; the shared state,
 * appState and the routing decisions are the real modules.
 */
import * as path from "path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { virtualFiles, themeState } = vi.hoisted(() => ({
  virtualFiles: new Map<string, string>(),
  themeState: { themeSource: "system", osDark: false },
}));

vi.mock("fs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("fs")>();
  return {
    ...actual,
    existsSync: (target: string) => virtualFiles.has(target),
    readFileSync: (target: string) => {
      const content = virtualFiles.get(target);
      if (content === undefined) {
        const error = new Error(`ENOENT: no such file or directory, open '${target}'`) as NodeJS.ErrnoException;
        error.code = "ENOENT";
        throw error;
      }
      return content;
    },
  };
});

vi.mock("electron", () => ({
  app: {
    getLocale: () => "en-US",
    getPreferredSystemLanguages: () => ["en-US"],
    getPath: () => "",
    on: () => {},
    whenReady: () => Promise.resolve(),
  },
  nativeTheme: {
    get themeSource() {
      return themeState.themeSource;
    },
    set themeSource(value: string) {
      themeState.themeSource = value;
    },
    get shouldUseDarkColors() {
      return themeState.themeSource === "system" ? themeState.osDark : themeState.themeSource === "dark";
    },
    on: () => {},
  },
  session: {},
  ipcMain: { on: () => {}, handle: () => {} },
  BrowserWindow: class {},
  Menu: {},
  Tray: class {},
  nativeImage: {},
}));

import { appState } from "./app-state";
import { loadConfig } from "./config";
import { reloadConfigFromError } from "./config-reload";
import { getState, initSharedState, setRoute } from "./shared-state";

const ROOT = path.join(path.parse(process.cwd()).root, "alasio-config-test");
const START_DIR = path.join(ROOT, "webapp", "release", "bin");
const EXEC_PATH = path.join(START_DIR, "Alasio");
const CONFIG_DIR = path.join(ROOT, "config");
const DEPLOY_PATH = path.join(CONFIG_DIR, "deploy.yaml");
const TEMPLATE_PATH = path.join(CONFIG_DIR, "deploy.template.yaml");
const GUI_PATH = path.join(ROOT, "gui.py");

const originalExecPath = process.execPath;
const originalPlatform = Object.getOwnPropertyDescriptor(process, "platform")!;

function setPlatform(platform: NodeJS.Platform): void {
  Object.defineProperty(process, "platform", { value: platform, configurable: true });
}

function putFile(filePath: string, content = ""): string {
  virtualFiles.set(filePath, content);
  return filePath;
}

function putProjectFile(relativePath: string, content = ""): string {
  return putFile(path.join(ROOT, relativePath), content);
}

function pythonYaml(pythonExecutable: string, extra = ""): string {
  return `Python:\n  PythonExecutable: ${JSON.stringify(pythonExecutable)}\n${extra}`;
}

function resetState(): void {
  appState.pythonExecutable = "";
  appState.rootPath = "";
  appState.backendHost = "0.0.0.0";
  appState.backendPort = 22267;
  appState.isFirstTimeSetup = false;
  appState.templatePath = undefined;
  appState.deployPath = undefined;
  appState.configError = undefined;
  appState.configLang = "system";
  appState.configTheme = "system";
  appState.dpiScaling = true;
  appState.displayLang = "en-US";
  appState.displayTheme = "light";
  themeState.themeSource = "system";
  themeState.osDark = false;
  initSharedState({ backendPort: 22267, route: "loading", isFirstTimeSetup: false });
  // Leave the error route so a stale error payload from a previous test is
  // dropped by setRoute().
  setRoute("loading");
}

beforeEach(() => {
  virtualFiles.clear();
  resetState();
  process.execPath = EXEC_PATH;
  setPlatform("linux");
});

afterEach(() => {
  virtualFiles.clear();
  process.execPath = originalExecPath;
  Object.defineProperty(process, "platform", originalPlatform);
});

describe("TestReloadConfigFromError", () => {
  it("reloads a fixed config and starts the backend", () => {
    const startBackend = vi.fn();
    loadConfig();
    expect(appState.configError).toEqual({ type: "ConfigNotFound", currentPath: START_DIR });
    setRoute("error", "ConfigNotFound", START_DIR);

    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Backend:
  Port: 23456
Webapp:
  Lang: zh-CN
  Theme: dark
  DpiScaling: false
`,
      ),
    );
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    const ok = reloadConfigFromError(startBackend);

    expect(ok).toBe(true);
    expect(startBackend).toHaveBeenCalledTimes(1);
    expect(appState.configError).toBeUndefined();
    expect(appState.pythonExecutable).toBe(path.join(ROOT, "toolkit", "python"));
    expect(appState.rootPath).toBe(ROOT);
    expect(appState.backendPort).toBe(23456);
    expect(appState.configLang).toBe("zh-CN");
    expect(appState.configTheme).toBe("dark");
    expect(appState.displayLang).toBe("zh-CN");
    expect(appState.displayTheme).toBe("dark");
    expect(themeState.themeSource).toBe("dark");
    const state = getState();
    expect(state.route).toBe("loading");
    expect(state.backendPort).toBe(23456);
    expect(state.isFirstTimeSetup).toBe(false);
    expect(state.language).toBe("zh-CN");
    expect(state.theme).toBe("dark");
    expect(state.configLang).toBe("zh-CN");
    expect(state.configTheme).toBe("dark");
    expect(state.dpiScaling).toBe(false);
    expect(state.errorKey).toBeUndefined();
    expect(state.errorPath).toBeUndefined();
  });

  it("routes to setup without starting the backend when only the template exists", () => {
    const startBackend = vi.fn();
    loadConfig();
    setRoute("error", "ConfigNotFound", START_DIR);

    putFile(TEMPLATE_PATH, pythonYaml("./toolkit/python.exe"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    const ok = reloadConfigFromError(startBackend);

    expect(ok).toBe(true);
    expect(startBackend).not.toHaveBeenCalled();
    expect(appState.isFirstTimeSetup).toBe(true);
    expect(appState.deployPath).toBe(DEPLOY_PATH);
    expect(getState().route).toBe("setup");
    expect(getState().isFirstTimeSetup).toBe(true);
  });

  it("stays on the error route with the new error when the config is still broken", () => {
    const startBackend = vi.fn();
    loadConfig();
    setRoute("error", "ConfigNotFound", START_DIR);

    putFile(DEPLOY_PATH, "Python: {}\n");
    putFile(GUI_PATH);

    const ok = reloadConfigFromError(startBackend);

    expect(ok).toBe(false);
    expect(startBackend).not.toHaveBeenCalled();
    expect(appState.configError).toEqual({ type: "PythonNotConfigured", currentPath: START_DIR });
    expect(appState.backendPort).toBe(22267);
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
    const state = getState();
    expect(state.route).toBe("error");
    expect(state.errorKey).toBe("PythonNotConfigured");
    expect(state.errorPath).toBe(START_DIR);
  });

  it("ignores the reload once the config is loaded", () => {
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 23456\n"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    loadConfig();
    expect(appState.configError).toBeUndefined();
    setRoute("app");

    // Removing the file proves the request was ignored before reading it.
    virtualFiles.delete(DEPLOY_PATH);
    const startBackend = vi.fn();

    const ok = reloadConfigFromError(startBackend);

    expect(ok).toBe(false);
    expect(startBackend).not.toHaveBeenCalled();
    expect(appState.configError).toBeUndefined();
    expect(appState.backendPort).toBe(23456);
    expect(getState().route).toBe("app");
  });
});
