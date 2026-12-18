import * as fs from "fs";
import * as path from "path";
import * as yaml from "js-yaml";
import { appState, isConfigLang, isConfigTheme } from "./app-state";

interface DeployConfig {
  Python?: {
    PythonExecutable?: string;
  };
  Backend?: {
    Host?: string;
    Port?: number;
  };
  Webapp?: {
    Lang?: string;
    Theme?: string;
    DpiScaling?: boolean;
  };
}

// `type` doubles as the i18n key consumed by the renderer error page (it
// matches the key names in renderer/i18n/Error.json 1:1); the localized
// texts live in the renderer, so no raw message is carried here.
export interface ConfigError {
  type: "ConfigNotFound" | "PythonNotConfigured" | "PythonNotFound" | "GuiPyNotFound";
  currentPath: string;
}

// Search for deploy.yaml or deploy.template.yaml.
// Walks upward from startPath until a directory containing
// config/deploy.yaml or config/deploy.template.yaml is found (the project
// root), or the filesystem root is reached.
function findConfigFile(startPath: string): {
  deployPath: string | null;
  templatePath: string | null;
  configDir: string | null;
} {
  let currentPath = startPath;

  for (;;) {
    const configDir = path.join(currentPath, "config");
    const deployPath = path.join(configDir, "deploy.yaml");
    const templatePath = path.join(configDir, "deploy.template.yaml");

    const hasDeploy = fs.existsSync(deployPath);
    const hasTemplate = fs.existsSync(templatePath);

    if (hasDeploy || hasTemplate) {
      return {
        deployPath: hasDeploy ? deployPath : null,
        templatePath: hasTemplate ? templatePath : null,
        configDir,
      };
    }

    const parentPath = path.dirname(currentPath);
    if (parentPath === currentPath) break;
    currentPath = parentPath;
  }

  return { deployPath: null, templatePath: null, configDir: null };
}

/**
 * Adapt the configured Python executable name to the current platform.
 *
 * The deploy config defaults to the Windows name `./toolkit/python.exe` on
 * every platform. One toolkit layout is shared across platforms, so the
 * configured value may omit or include the `.exe` suffix:
 *
 * - Windows: the interpreter is `python.exe`, a trailing `.exe` is kept and
 *   appended when the configured name has none;
 * - macOS / Linux: the interpreter has no suffix, a trailing `.exe` is
 *   dropped.
 *
 * @param value Configured PythonExecutable value
 * @param platform Current platform, defaults to `process.platform`
 * @returns Path of the Python executable for the platform
 */
export function platformPythonExecutable(value: string, platform: NodeJS.Platform = process.platform): string {
  const hasExeSuffix = value.toLowerCase().endsWith(".exe");
  if (platform === "win32") {
    return hasExeSuffix ? value : `${value}.exe`;
  }
  return hasExeSuffix ? value.slice(0, -4) : value;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isValidPort(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 65535;
}

/**
 * Parse a deploy config document into its validated shape.
 *
 * An invalid YAML document or a non-mapping root yields an empty config.
 * Values of unexpected types are dropped, so the loader sees the same shape
 * it always expected while malformed files can no longer throw or inject
 * invalid values.
 *
 * Args:
 *     content (str): Raw YAML file content
 *
 * Returns:
 *     DeployConfig: Validated sections, empty when nothing usable exists
 */
function parseDeployConfig(content: string): DeployConfig {
  let document: unknown;
  try {
    document = yaml.load(content);
  } catch {
    return {};
  }
  if (!isRecord(document)) return {};

  const python = isRecord(document.Python) ? document.Python : {};
  const backend = isRecord(document.Backend) ? document.Backend : {};
  const webapp = isRecord(document.Webapp) ? document.Webapp : {};

  return {
    Python: {
      PythonExecutable: typeof python.PythonExecutable === "string" ? python.PythonExecutable : undefined,
    },
    Backend: {
      Host: typeof backend.Host === "string" ? backend.Host : undefined,
      Port: isValidPort(backend.Port) ? backend.Port : undefined,
    },
    Webapp: {
      Lang: typeof webapp.Lang === "string" ? webapp.Lang : undefined,
      Theme: typeof webapp.Theme === "string" ? webapp.Theme : undefined,
      DpiScaling: typeof webapp.DpiScaling === "boolean" ? webapp.DpiScaling : undefined,
    },
  };
}

/**
 * Reset every field loadConfig() derives from deploy.yaml.
 *
 * loadConfig() can be called again from the error page retry, so a failed or
 * moved config must never keep values from a previous load.
 */
function resetConfigState(): void {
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

/**
 * Load the deploy config into the AppState singleton.
 *
 * On success the startup config and the persistent Webapp.Lang/Theme
 * values are written into appState and appState.configError is cleared.
 * On failure the config fields keep their defaults (previous values are
 * cleared first) and only appState.configError is set; the caller routes to
 * the error page. The function is safe to call again to reload deploy.yaml.
 */
export function loadConfig(): void {
  resetConfigState();

  // Start from the directory of the electron binary and walk upward to locate
  // the project root. process.cwd() must not be used: the app may be started
  // by a scheduled task with an unrelated working directory, which would make
  // the config file unfindable.
  const startPath = path.dirname(process.execPath);
  const { deployPath, templatePath, configDir } = findConfigFile(startPath);

  // No config files found
  if (!deployPath && !templatePath) {
    appState.configError = {
      type: "ConfigNotFound",
      currentPath: startPath,
    };
    return;
  }

  // First time setup: only template exists
  const isFirstTimeSetup = !deployPath && !!templatePath;

  // Use deploy if exists, otherwise template
  const configFilePath = deployPath || templatePath!;
  const rootPath = path.dirname(path.dirname(configFilePath));

  let configContent: string;
  try {
    configContent = fs.readFileSync(configFilePath, "utf-8");
  } catch {
    appState.configError = {
      type: "ConfigNotFound",
      currentPath: startPath,
    };
    return;
  }

  // An empty, malformed or non-mapping document has no usable sections.
  const config = parseDeployConfig(configContent);

  // Get Python executable.
  // No default fallback (e.g. 'python' from PATH): mixing in the system
  // python is not allowed, so a missing config or a missing file is a hard
  // error.
  const pythonExecutableRaw = config.Python?.PythonExecutable;
  if (!pythonExecutableRaw) {
    appState.configError = {
      type: "PythonNotConfigured",
      currentPath: startPath,
    };
    return;
  }

  // Resolve relative paths against the project root, never against the
  // process working directory. The Python executable is adapted to the
  // platform first: `./toolkit/python.exe` in the default config resolves to
  // `./toolkit/python` on macOS and Linux.
  const pythonExecutablePath = platformPythonExecutable(pythonExecutableRaw);
  const pythonExecutable = path.isAbsolute(pythonExecutablePath)
    ? pythonExecutablePath
    : path.join(rootPath, pythonExecutablePath);

  // Verify Python executable exists
  if (!fs.existsSync(pythonExecutable)) {
    appState.configError = {
      type: "PythonNotFound",
      currentPath: startPath,
    };
    return;
  }

  // Verify gui.py exists
  const guiPath = path.join(rootPath, "gui.py");
  if (!fs.existsSync(guiPath)) {
    appState.configError = {
      type: "GuiPyNotFound",
      currentPath: startPath,
    };
    return;
  }

  // Success: populate the AppState singleton.
  // The webapp main process (AppState) is the single source of truth for
  // language/theme; deploy.yaml (Webapp.Lang / Webapp.Theme) is only the
  // persistence layer. Defaults stay 'system' when the fields are absent.
  appState.pythonExecutable = pythonExecutable;
  appState.rootPath = rootPath;
  // Command-line args given to gui.py take priority over the Backend
  // section, so the webapp explicitly passes these on startup.
  appState.backendHost = config.Backend?.Host || "0.0.0.0";
  appState.backendPort = config.Backend?.Port || 22267;
  appState.isFirstTimeSetup = isFirstTimeSetup;
  appState.templatePath = templatePath || undefined;
  appState.deployPath = deployPath || path.join(configDir!, "deploy.yaml");
  const lang = config.Webapp?.Lang;
  if (lang && isConfigLang(lang)) {
    appState.configLang = lang;
  }
  const theme = config.Webapp?.Theme;
  if (theme && isConfigTheme(theme)) {
    appState.configTheme = theme;
  }
  const dpiScaling = config.Webapp?.DpiScaling;
  if (typeof dpiScaling === "boolean") {
    appState.dpiScaling = dpiScaling;
  }
  appState.configError = undefined;
}
