/**
 * Unit tests for the deploy config loading helpers.
 *
 * All files live in an in-memory map behind a mocked fs; the tests never touch
 * the real filesystem.
 */
import * as path from "path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { virtualFiles, unreadableFiles } = vi.hoisted(() => ({
  virtualFiles: new Map<string, string>(),
  unreadableFiles: new Set<string>(),
}));

vi.mock("fs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("fs")>();
  return {
    ...actual,
    existsSync: (target: string) => virtualFiles.has(target),
    readFileSync: (target: string) => {
      if (unreadableFiles.has(target)) {
        const error = new Error(`EACCES: permission denied, open '${target}'`) as NodeJS.ErrnoException;
        error.code = "EACCES";
        throw error;
      }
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

// config.ts imports app-state (and through it backend), both of which import
// electron. The node test environment has no electron binary (the CI job skips
// the download), so importing the real module throws. The points under test are
// config loading decisions, not electron's behaviour.
vi.mock("electron", () => ({
  app: {},
  nativeTheme: {},
  session: {},
}));

import { appState } from "./app-state";
import { loadConfig, platformPythonExecutable } from "./config";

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

function seedAppState(): void {
  appState.pythonExecutable = "existing-python";
  appState.rootPath = "existing-root";
  appState.backendHost = "existing-host";
  appState.backendPort = 12345;
  appState.isFirstTimeSetup = true;
  appState.templatePath = "existing-template";
  appState.deployPath = "existing-deploy";
  appState.configError = { type: "GuiPyNotFound", currentPath: "existing-error" };
  appState.configLang = "zh-CN";
  appState.configTheme = "dark";
  appState.dpiScaling = false;
}

function expectConfigStateReset(): void {
  expect(appState.pythonExecutable).toBe("");
  expect(appState.rootPath).toBe("");
  expect(appState.backendHost).toBe("0.0.0.0");
  expect(appState.backendPort).toBe(22267);
  expect(appState.isFirstTimeSetup).toBe(false);
  expect(appState.templatePath).toBeUndefined();
  expect(appState.deployPath).toBeUndefined();
  expect(appState.configLang).toBe("system");
  expect(appState.configTheme).toBe("system");
  expect(appState.dpiScaling).toBe(true);
}

function resetAppState(): void {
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
}

beforeEach(() => {
  virtualFiles.clear();
  unreadableFiles.clear();
  resetAppState();
  process.execPath = EXEC_PATH;
});

afterEach(() => {
  virtualFiles.clear();
  unreadableFiles.clear();
  process.execPath = originalExecPath;
  Object.defineProperty(process, "platform", originalPlatform);
});

describe("TestPlatformPythonExecutable", () => {
  it("keeps the .exe suffix on windows", () => {
    expect(platformPythonExecutable("./toolkit/python.exe", "win32")).toBe("./toolkit/python.exe");
    expect(platformPythonExecutable("C:\\Alasio\\toolkit\\python.exe", "win32")).toBe(
      "C:\\Alasio\\toolkit\\python.exe",
    );
  });

  it("appends the .exe suffix on windows when missing", () => {
    expect(platformPythonExecutable("./toolkit/python", "win32")).toBe("./toolkit/python.exe");
    expect(platformPythonExecutable("C:\\Alasio\\toolkit\\python", "win32")).toBe("C:\\Alasio\\toolkit\\python.exe");
    expect(platformPythonExecutable("./toolkit/bin/python3.8", "win32")).toBe("./toolkit/bin/python3.8.exe");
  });

  it("keeps the .exe suffix on windows case-insensitively", () => {
    expect(platformPythonExecutable("./toolkit/python.EXE", "win32")).toBe("./toolkit/python.EXE");
    expect(platformPythonExecutable("./toolkit/python.Exe", "win32")).toBe("./toolkit/python.Exe");
  });

  it("strips the .exe suffix on macOS and linux", () => {
    expect(platformPythonExecutable("./toolkit/python.exe", "darwin")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/python.exe", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("/opt/Alasio/toolkit/python.exe", "linux")).toBe("/opt/Alasio/toolkit/python");
  });

  it("strips .exe case-insensitively on unix platforms", () => {
    expect(platformPythonExecutable("./toolkit/python.EXE", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/python.Exe", "darwin")).toBe("./toolkit/python");
  });

  it("leaves paths without a .exe suffix alone on unix platforms", () => {
    expect(platformPythonExecutable("./toolkit/python", "linux")).toBe("./toolkit/python");
    expect(platformPythonExecutable("./toolkit/bin/python3.8", "darwin")).toBe("./toolkit/bin/python3.8");
    expect(platformPythonExecutable("/usr/bin/python3", "linux")).toBe("/usr/bin/python3");
  });

  it("only adapts the trailing .exe suffix", () => {
    expect(platformPythonExecutable("./toolkit.exe/python", "linux")).toBe("./toolkit.exe/python");
    expect(platformPythonExecutable("./toolkit/python.exe.bak", "linux")).toBe("./toolkit/python.exe.bak");
    expect(platformPythonExecutable("./toolkit.exe/python", "win32")).toBe("./toolkit.exe/python.exe");
  });

  it("defaults to the current platform", () => {
    setPlatform("win32");
    expect(platformPythonExecutable("./toolkit/python")).toBe("./toolkit/python.exe");

    setPlatform("linux");
    expect(platformPythonExecutable("./toolkit/python.exe")).toBe("./toolkit/python");
  });
});

describe("TestLoadConfigDiscovery", () => {
  it("finds deploy.yaml several levels above the executable directory", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.rootPath).toBe(ROOT);
    expect(appState.deployPath).toBe(DEPLOY_PATH);
    expect(appState.templatePath).toBeUndefined();
    expect(appState.isFirstTimeSetup).toBe(false);
    expect(appState.pythonExecutable).toBe(path.join(ROOT, "toolkit", "python"));
  });

  it("prefers deploy.yaml over deploy.template.yaml in the same directory", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 23456\n"));
    putFile(TEMPLATE_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 34567\n"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.backendPort).toBe(23456);
    expect(appState.deployPath).toBe(DEPLOY_PATH);
    expect(appState.templatePath).toBe(TEMPLATE_PATH);
    expect(appState.isFirstTimeSetup).toBe(false);
  });

  it("uses deploy.template.yaml for first time setup", () => {
    setPlatform("linux");
    putFile(TEMPLATE_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 34567\n"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.isFirstTimeSetup).toBe(true);
    expect(appState.templatePath).toBe(TEMPLATE_PATH);
    expect(appState.deployPath).toBe(DEPLOY_PATH);
    expect(appState.backendPort).toBe(34567);
  });

  it("stops at the nearest config directory", () => {
    setPlatform("linux");
    const nearConfigDir = path.join(START_DIR, "config");
    const nearDeploy = path.join(nearConfigDir, "deploy.yaml");
    putFile(nearDeploy, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 23456\n"));
    putFile(TEMPLATE_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 34567\n"));
    putFile(path.join(START_DIR, "toolkit", "python"));
    putFile(path.join(START_DIR, "gui.py"));

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.rootPath).toBe(START_DIR);
    expect(appState.deployPath).toBe(nearDeploy);
    expect(appState.templatePath).toBeUndefined();
    expect(appState.backendPort).toBe(23456);
  });

  it("reports ConfigNotFound when neither file exists on the path", () => {
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "ConfigNotFound", currentPath: START_DIR });
    expectConfigStateReset();
  });
});

describe("TestLoadConfigErrors", () => {
  it.each([
    ["missing", "Backend:\n  Port: 23456\n"],
    ["empty", 'Python:\n  PythonExecutable: ""\n'],
    ["null", "Python:\n  PythonExecutable:\n"],
    ["missing key", "Python: {}\n"],
  ])("reports PythonNotConfigured when PythonExecutable is %s", (_label, content) => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, content);
    putFile(GUI_PATH);
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "PythonNotConfigured", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it("reports ConfigNotFound when the config file cannot be read", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    unreadableFiles.add(DEPLOY_PATH);
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "ConfigNotFound", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it.each([
    ["empty", ""],
    ["a scalar", "hello\n"],
    ["a sequence", "- a\n- b\n"],
    ["invalid YAML", "Python: [unclosed\n"],
  ])("reports PythonNotConfigured when the config document is %s", (_label, content) => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, content);
    putFile(GUI_PATH);
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "PythonNotConfigured", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it.each([
    ["a numeric PythonExecutable", "Python:\n  PythonExecutable: 123\n"],
    ["a boolean PythonExecutable", "Python:\n  PythonExecutable: true\n"],
    ["a sequence PythonExecutable", "Python:\n  PythonExecutable:\n    - ./toolkit/python.exe\n"],
    ["a mapping PythonExecutable", "Python:\n  PythonExecutable:\n    path: ./toolkit/python.exe\n"],
    ["a scalar Python section", "Python: ./toolkit/python.exe\n"],
    ["a sequence Python section", "Python:\n  - ./toolkit/python.exe\n"],
  ])("reports PythonNotConfigured for %s", (_label, content) => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, content);
    putFile(GUI_PATH);
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "PythonNotConfigured", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it("reports PythonNotFound when the adapted interpreter does not exist", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    // The raw .exe name exists, but linux resolves the stripped name.
    putProjectFile("toolkit/python.exe");
    putFile(GUI_PATH);
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "PythonNotFound", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it("reports GuiPyNotFound when gui.py is missing", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    putProjectFile("toolkit/python");
    seedAppState();

    loadConfig();

    expect(appState.configError).toEqual({ type: "GuiPyNotFound", currentPath: START_DIR });
    expectConfigStateReset();
  });
});

describe("TestLoadConfigSuccess", () => {
  it("populates the default startup config", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.pythonExecutable).toBe(path.join(ROOT, "toolkit", "python"));
    expect(appState.rootPath).toBe(ROOT);
    expect(appState.backendHost).toBe("0.0.0.0");
    expect(appState.backendPort).toBe(22267);
    expect(appState.isFirstTimeSetup).toBe(false);
    expect(appState.templatePath).toBeUndefined();
    expect(appState.deployPath).toBe(DEPLOY_PATH);
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });

  it("appends .exe on windows before checking the interpreter", () => {
    setPlatform("win32");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python"));
    putProjectFile("toolkit/python.exe");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.pythonExecutable).toBe(path.join(ROOT, "toolkit", "python.exe"));
  });

  it("keeps an absolute PythonExecutable path", () => {
    setPlatform("linux");
    const externalPython = path.join(ROOT, "external", "python");
    putFile(DEPLOY_PATH, pythonYaml(externalPython));
    putFile(externalPython);
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.pythonExecutable).toBe(externalPython);
  });

  it("clears a previous config error and template path on success", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configError = { type: "ConfigNotFound", currentPath: "old-path" };
    appState.templatePath = "old-template";

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.templatePath).toBeUndefined();
    expect(appState.deployPath).toBe(DEPLOY_PATH);
  });
});

describe("TestLoadConfigPreferences", () => {
  it("applies explicit backend and webapp values", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Backend:
  Host: 127.0.0.1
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

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.backendHost).toBe("127.0.0.1");
    expect(appState.backendPort).toBe(23456);
    expect(appState.configLang).toBe("zh-CN");
    expect(appState.configTheme).toBe("dark");
    expect(appState.dpiScaling).toBe(false);
  });

  it("applies system language, light theme and true dpi scaling", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Webapp:
  Lang: system
  Theme: light
  DpiScaling: true
`,
      ),
    );
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configLang = "zh-CN";
    appState.configTheme = "dark";
    appState.dpiScaling = false;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("light");
    expect(appState.dpiScaling).toBe(true);
  });

  it.each([1, 65535])("accepts backend port boundary %i", (port) => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", `Backend:\n  Port: ${port}\n`));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.backendPort).toBe(port);
  });

  it.each([
    ["port is zero", "Backend:\n  Port: 0\n"],
    ["port is negative", "Backend:\n  Port: -1\n"],
    ["port is out of range", "Backend:\n  Port: 65536\n"],
    ["port is fractional", "Backend:\n  Port: 1.5\n"],
    ["port is a string", 'Backend:\n  Port: "23456"\n'],
    ["host is empty", 'Backend:\n  Host: ""\n'],
    ["host is not a string", "Backend:\n  Host: 127\n"],
    ["backend is null", "Backend:\n"],
    ["backend is a sequence", "Backend:\n  - 127.0.0.1\n"],
  ])("falls back to default backend values when %s", (_label, backendYaml) => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", backendYaml));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.backendHost = "previous-host";
    appState.backendPort = 12345;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.backendHost).toBe("0.0.0.0");
    expect(appState.backendPort).toBe(22267);
  });

  it("leaves the webapp defaults when values have the wrong type", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Webapp:
  Lang: 123
  Theme:
    - dark
  DpiScaling: 1
`,
      ),
    );
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configLang = "en-US";
    appState.configTheme = "light";
    appState.dpiScaling = false;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });

  it("leaves the webapp defaults when the section is not a mapping", () => {
    setPlatform("linux");
    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", "Webapp: dark\n"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configLang = "zh-CN";
    appState.configTheme = "dark";
    appState.dpiScaling = false;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });

  it("leaves the webapp defaults when values are invalid", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Webapp:
  Lang: fr-FR
  Theme: sepia
  DpiScaling: "false"
`,
      ),
    );
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configLang = "en-US";
    appState.configTheme = "light";
    appState.dpiScaling = false;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });

  it("leaves the webapp defaults when values are empty", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Webapp:
  Lang: ""
  Theme: ""
`,
      ),
    );
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);
    appState.configLang = "ja-JP";
    appState.configTheme = "dark";
    appState.dpiScaling = false;

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });
});

describe("TestLoadConfigReload", () => {
  it("loads a fixed config after a failed load", () => {
    setPlatform("linux");
    loadConfig();
    expect(appState.configError).toEqual({ type: "ConfigNotFound", currentPath: START_DIR });

    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe", "Backend:\n  Port: 23456\n"));
    putProjectFile("toolkit/python");
    putFile(GUI_PATH);

    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.pythonExecutable).toBe(path.join(ROOT, "toolkit", "python"));
    expect(appState.rootPath).toBe(ROOT);
    expect(appState.backendPort).toBe(23456);
    expect(appState.deployPath).toBe(DEPLOY_PATH);
  });

  it("clears a previously loaded config when the reload fails", () => {
    setPlatform("linux");
    putFile(
      DEPLOY_PATH,
      pythonYaml(
        "./toolkit/python.exe",
        `Backend:
  Host: 127.0.0.1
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
    loadConfig();
    expect(appState.configError).toBeUndefined();

    virtualFiles.delete(DEPLOY_PATH);
    virtualFiles.delete(GUI_PATH);
    loadConfig();

    expect(appState.configError).toEqual({ type: "ConfigNotFound", currentPath: START_DIR });
    expectConfigStateReset();
  });

  it("drops values the new config no longer defines", () => {
    setPlatform("linux");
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
    loadConfig();

    putFile(DEPLOY_PATH, pythonYaml("./toolkit/python.exe"));
    loadConfig();

    expect(appState.configError).toBeUndefined();
    expect(appState.backendPort).toBe(22267);
    expect(appState.configLang).toBe("system");
    expect(appState.configTheme).toBe("system");
    expect(appState.dpiScaling).toBe(true);
  });
});
