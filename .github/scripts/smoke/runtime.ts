// Shared infrastructure of the release smoke driver: the CDP client, DOM wait
// helpers, event-driven file waits, toolkit/psutil process snapshots, the asar
// CLI wrapper, log reading and the context shared by the steps.
//
// Event-driven only: no step sleeps or polls. Every wait hangs on a child
// process event, a CDP event, a DOM MutationObserver, a filesystem watch
// (fs.watch) or a single query; setTimeout is only the failure guard.

import { spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";

export type Platform = "windows" | "linux" | "macos";

export const BACKEND_PORT = 22267;

// Output that means the shell never reached a usable state.
export const FATAL_OUTPUT_TOKENS = [
  "ConfigNotFound",
  "PythonNotFound",
  "GuiPyNotFound",
  "Backend startup timed out",
  "Failed to spawn",
  "Failed to start backend",
  "Backend exited before ready",
];

export interface ExitInfo {
  code: number | null;
  signal: NodeJS.Signals | null;
}

export interface OutputStream {
  text: () => string;
  lines: () => string[];
  waitForLine: (predicate: (line: string) => boolean, timeoutMs: number, label: string) => Promise<string>;
}

export interface CapturedProcess {
  child: ChildProcess;
  pid: number;
  stdout: OutputStream;
  stderr: OutputStream;
  exit: Promise<ExitInfo>;
  isExited: () => boolean;
  exitInfo: () => ExitInfo | null;
  waitExit: (timeoutMs: number, label: string) => Promise<ExitInfo>;
}

export interface ShellRun {
  tag: string;
  proc?: CapturedProcess;
  exe: string;
  argv: string[];
  wsUrl?: string;
  browser?: CdpConnection;
  pageTargetId?: string;
  pageSessionId?: string;
  iframeSessionId?: string;
  iframeContextId?: number;
}

export interface SmokeContext {
  stage: string;
  repoRoot: string;
  workDir: string;
  diagnosticsDir: string;
  platform: Platform;
  port: number;
  backendPort: number;
  stepId: string;
  stepTitle: string;
  logFile: string;
  log: (message: string) => void;
  markStep: (id: string, title: string) => void;
  first?: ShellRun;
  second?: ShellRun;
  relaunched?: ShellRun;
  updaterLog?: Promise<{ file: string; content: string }>;
  oldDigest?: string;
  newDigest?: string;
  firstTargetId?: string;
  xvfb?: ChildProcess;
  display?: string;
  snapshots: Record<string, unknown>;
}

export interface StageLogs {
  backend: string;
  updater: string;
  updaterFile: string | null;
  files: string[];
}

export interface EvalTarget {
  sessionId: string;
  contextId?: number;
}

export function detectPlatform(): Platform {
  if (process.platform === "win32") return "windows";
  if (process.platform === "darwin") return "macos";
  if (process.platform === "linux") return "linux";
  throw new Error(`unsupported platform: ${process.platform}`);
}

export function withTimeout<T>(promise: Promise<T>, ms: number, label: string): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(`TIMEOUT after ${ms}ms: ${label}`)), ms);
  });
  return Promise.race([promise, timeout]).finally(() => {
    if (timer !== undefined) clearTimeout(timer);
  });
}

export function createOutputStream(): { stream: OutputStream; write: (chunk: string) => void } {
  let text = "";
  let partial = "";
  const lines: string[] = [];
  const waiters = new Set<{
    predicate: (line: string) => boolean;
    resolve: (line: string) => void;
    timer: NodeJS.Timeout;
  }>();

  const emitLine = (line: string) => {
    lines.push(line);
    for (const waiter of [...waiters]) {
      if (waiter.predicate(line)) {
        clearTimeout(waiter.timer);
        waiters.delete(waiter);
        waiter.resolve(line);
      }
    }
  };

  const write = (chunk: string) => {
    text += chunk;
    partial += chunk.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    let index = partial.indexOf("\n");
    while (index !== -1) {
      const line = partial.slice(0, index);
      partial = partial.slice(index + 1);
      emitLine(line);
      index = partial.indexOf("\n");
    }
  };

  const stream: OutputStream = {
    text: () => text,
    lines: () => [...lines],
    waitForLine(predicate, timeoutMs, label) {
      const existing = lines.find((line) => predicate(line));
      if (existing !== undefined) return Promise.resolve(existing);
      return new Promise<string>((resolve, reject) => {
        const waiter = {
          predicate,
          resolve,
          timer: setTimeout(() => {
            waiters.delete(waiter);
            reject(new Error(`TIMEOUT after ${timeoutMs}ms waiting for ${label}`));
          }, timeoutMs),
        };
        waiters.add(waiter);
      });
    },
  };
  return { stream, write };
}

export function spawnCaptured(
  command: string,
  args: string[],
  options: { cwd?: string; env?: NodeJS.ProcessEnv; label?: string } = {},
): CapturedProcess {
  const child = spawn(command, args, {
    cwd: options.cwd,
    env: options.env ?? process.env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const out = createOutputStream();
  const err = createOutputStream();
  child.stdout?.setEncoding("utf8");
  child.stderr?.setEncoding("utf8");
  child.stdout?.on("data", (chunk: string) => out.write(chunk));
  child.stderr?.on("data", (chunk: string) => err.write(chunk));

  let exitInfo: ExitInfo | null = null;
  const exit = new Promise<ExitInfo>((resolve, reject) => {
    child.once("error", (error) => reject(error));
    child.once("exit", (code, signal) => {
      exitInfo = { code, signal };
      resolve(exitInfo);
    });
  });
  // A spawn failure is also observed through the `exit` promise by callers;
  // keep an early catch so a failure nobody awaited yet is not unhandled.
  void exit.catch(() => undefined);

  const pid = child.pid ?? -1;
  return {
    child,
    pid,
    stdout: out.stream,
    stderr: err.stream,
    exit,
    isExited: () => exitInfo !== null,
    exitInfo: () => exitInfo,
    waitExit: (timeoutMs, label) => withTimeout(exit, timeoutMs, label),
  };
}

export async function runCommand(
  command: string,
  args: string[],
  options: { cwd?: string; env?: NodeJS.ProcessEnv; input?: string; timeoutMs?: number; label?: string } = {},
): Promise<{ code: number | null; stdout: string; stderr: string }> {
  const timeoutMs = options.timeoutMs ?? 120000;
  const label = options.label ?? command;
  if (options.input === undefined) {
    const proc = spawnCaptured(command, args, { cwd: options.cwd, env: options.env, label });
    const info = await withTimeout(proc.exit, timeoutMs, label);
    return { code: info.code, stdout: proc.stdout.text(), stderr: proc.stderr.text() };
  }
  // A command that reads stdin is used for small Python snippets only.
  const child = spawn(command, args, {
    cwd: options.cwd,
    env: options.env ?? process.env,
    stdio: ["pipe", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout?.setEncoding("utf8");
  child.stderr?.setEncoding("utf8");
  child.stdout?.on("data", (chunk: string) => (stdout += chunk));
  child.stderr?.on("data", (chunk: string) => (stderr += chunk));
  child.stdin?.end(options.input);
  const code = await withTimeout(
    new Promise<number | null>((resolve, reject) => {
      child.once("error", reject);
      child.once("exit", (exitCode) => resolve(exitCode));
    }),
    timeoutMs,
    label,
  );
  return { code, stdout, stderr };
}

export async function runChecked(
  command: string,
  args: string[],
  options: { cwd?: string; env?: NodeJS.ProcessEnv; input?: string; timeoutMs?: number; label?: string } = {},
): Promise<string> {
  const label = options.label ?? command;
  const result = await runCommand(command, args, options);
  if (result.code !== 0) {
    throw new Error(
      `${label} failed with exit code ${result.code}\n` +
        `stdout:\n${result.stdout.slice(-4000)}\n` +
        `stderr:\n${result.stderr.slice(-4000)}`,
    );
  }
  return result.stdout;
}

export function sha256File(file: string): string {
  return createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

export function shellExe(stage: string, platform: Platform): string {
  switch (platform) {
    case "windows":
      return path.join(stage, "Alasio.exe");
    case "linux":
      return path.join(stage, "Alasio");
    case "macos":
      return path.join(stage, "Alasio.app", "Contents", "MacOS", "Alasio");
  }
}

export function shellArgs(platform: Platform, port: number): string[] {
  const argv = ["--window=tray", `--remote-debugging-port=${port}`];
  if (platform === "linux") {
    // app.commandLine.appendSwitch("no-sandbox") in the main script runs after
    // the browser process already started its zygote sandbox lane on Linux;
    // the sandboxed renderer then cannot create shared memory (ESRCH). The
    // launch command line is read before the zygote starts, so the switches go
    // there. --disable-dev-shm-usage keeps the shared memory files in the
    // temp directory instead of /dev/shm.
    argv.push("--no-sandbox", "--disable-dev-shm-usage");
  }
  return argv;
}

export function shellAsar(stage: string, platform: Platform): string {
  if (platform === "macos") {
    return path.join(stage, "Alasio.app", "Contents", "Resources", "app.asar");
  }
  return path.join(stage, "resources", "app.asar");
}

export function stagedAsar(stage: string, platform: Platform): string {
  return path.join(path.dirname(shellAsar(stage, platform)), "new-app.asar");
}

export function toolkitPython(stage: string, platform: Platform): string {
  return platform === "windows" ? path.join(stage, "toolkit", "python.exe") : path.join(stage, "toolkit", "python");
}

export function backendOrigin(port: number = BACKEND_PORT): string {
  return `http://127.0.0.1:${port}`;
}

export function findBundledAsar(stage: string, platform: Platform): string {
  if (platform === "windows") {
    const expected = path.join(stage, "toolkit", "Lib", "site-packages", "alasio", "deploy_data", "webapp", "app.asar");
    if (fs.existsSync(expected)) return expected;
  } else {
    const lib = path.join(stage, "toolkit", "lib");
    if (fs.existsSync(lib)) {
      for (const entry of fs.readdirSync(lib)) {
        if (!entry.startsWith("python")) continue;
        const candidate = path.join(lib, entry, "site-packages", "alasio", "deploy_data", "webapp", "app.asar");
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  }
  throw new Error(`bundled app.asar not found under ${path.join(stage, "toolkit")}`);
}

export function pickFreePort(): Promise<number> {
  return new Promise<number>((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close((error) => {
        if (error) reject(error);
        else resolve(port);
      });
    });
  });
}

export function ensureDir(dir: string): void {
  fs.mkdirSync(dir, { recursive: true });
}

export function clearDir(dir: string): void {
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
}

export function readStageLogs(ctx: Pick<SmokeContext, "stage">): StageLogs {
  const dir = path.join(ctx.stage, "log");
  let names: string[] = [];
  try {
    names = fs.readdirSync(dir).filter((name) => name.endsWith(".txt"));
  } catch {
    names = [];
  }
  let backend = "";
  let updater = "";
  let updaterFile: string | null = null;
  for (const name of names) {
    const file = path.join(dir, name);
    let content = "";
    try {
      content = fs.readFileSync(file, "utf8");
    } catch {
      continue;
    }
    if (name.endsWith("_ElectronUpdater.txt")) {
      updater += content + "\n";
      if (updaterFile === null) updaterFile = file;
    } else {
      backend += content + "\n";
    }
  }
  return { backend, updater, updaterFile, files: names };
}

export function assertNoFatalOutput(run: Pick<ShellRun, "proc">, label: string): void {
  if (!run.proc) return;
  const combined = `${run.proc.stdout.text()}\n${run.proc.stderr.text()}`;
  for (const token of FATAL_OUTPUT_TOKENS) {
    if (combined.includes(token)) {
      throw new Error(`${label}: fatal output contains "${token}"`);
    }
  }
}

// Wait for the updater log to appear and reach `relaunch: started`. The
// directory watch catches the file creation (Linux inotify on a directory
// does not report content changes), the file watch catches the appended lines.
export function waitForUpdaterLog(
  logDir: string,
  timeoutMs: number,
): Promise<{ file: string; content: string }> {
  return new Promise((resolve, reject) => {
    const watchers: fs.FSWatcher[] = [];
    const watchedFiles = new Set<string>();
    let finished = false;
    let timer: NodeJS.Timeout | undefined;

    const finish = (error: Error | null, result?: { file: string; content: string }) => {
      if (finished) return;
      finished = true;
      if (timer !== undefined) clearTimeout(timer);
      for (const watcher of watchers) {
        try {
          watcher.close();
        } catch {
          // already closed
        }
      }
      if (error) reject(error);
      else resolve(result!);
    };

    const updaterFiles = (): string[] => {
      try {
        return fs
          .readdirSync(logDir)
          .filter((name) => name.endsWith("_ElectronUpdater.txt"))
          .map((name) => path.join(logDir, name));
      } catch {
        return [];
      }
    };

    const attachFileWatcher = (file: string) => {
      if (watchedFiles.has(file) || finished) return;
      watchedFiles.add(file);
      try {
        watchers.push(fs.watch(file, () => check()));
      } catch {
        // the file disappeared between listing and watching
      }
    };

    const check = () => {
      if (finished) return;
      for (const file of updaterFiles()) {
        attachFileWatcher(file);
        let content = "";
        try {
          content = fs.readFileSync(file, "utf8");
        } catch {
          continue;
        }
        if (content.includes("relaunch: started")) {
          finish(null, { file, content });
          return;
        }
      }
    };

    timer = setTimeout(() => {
      finish(new Error(`TIMEOUT after ${timeoutMs}ms waiting for the updater log (relaunch: started)`));
    }, timeoutMs);
    try {
      watchers.push(fs.watch(logDir, () => check()));
    } catch (error) {
      finish(new Error(`cannot watch the log directory ${logDir}: ${String(error)}`));
      return;
    }
    check();
  });
}

export async function pythonProbe(
  stage: string,
  platform: Platform,
): Promise<{
  executable: string;
  version: string;
  prefix: string;
  purelib: string;
  alasio: string;
  bundled_asar: string;
}> {
  const toolkit = path.join(stage, "toolkit");
  const python = toolkitPython(stage, platform);
  const code = [
    "import json, os, sys, sysconfig",
    "expected = os.path.realpath(sys.argv[1])",
    "version = '.'.join(str(v) for v in sys.version_info[:3])",
    "assert os.path.realpath(sys.prefix) == expected, 'toolkit prefix %r != %r' % (sys.prefix, expected)",
    "purelib = os.path.realpath(sysconfig.get_paths()['purelib'])",
    "assert purelib == expected or purelib.startswith(expected + os.sep), 'purelib outside toolkit: ' + purelib",
    "import alasio, hypercorn, jwt, starlette, trio",
    "alasio_file = os.path.realpath(alasio.__file__)",
    "assert alasio_file.startswith(purelib + os.sep), 'alasio outside site-packages: ' + alasio_file",
    "bundled = os.path.join(os.path.dirname(alasio.__file__), 'deploy_data', 'webapp', 'app.asar')",
    "assert os.path.isfile(bundled), 'wheel carries no bundled app.asar: ' + bundled",
    "print(json.dumps({'executable': sys.executable, 'version': version, 'prefix': sys.prefix, 'purelib': purelib, 'alasio': alasio_file, 'bundled_asar': bundled}))",
  ].join("\n");
  const output = await runChecked(python, ["-c", code, toolkit], {
    cwd: toolkit,
    timeoutMs: 60000,
    label: "toolkit probe",
  });
  return JSON.parse(output.trim());
}

export async function runAsar(
  ctx: Pick<SmokeContext, "stage" | "platform">,
  args: string[],
  label: string,
): Promise<string> {
  const python = toolkitPython(ctx.stage, ctx.platform);
  // cwd=stage: the release root has no alasio/ package, so the module is
  // imported from the toolkit site-packages (the checkout must never win).
  return runChecked(python, ["-m", "alasio.codegen.asar", ...args], {
    cwd: ctx.stage,
    timeoutMs: 120000,
    label,
  });
}

const PY_PROCESS_SNAPSHOT = [
  "import json, os, sys, psutil",
  "stage, shell, toolkit = [os.path.realpath(p) for p in sys.argv[1:4]]",
  "def norm(p):",
  "    return os.path.normcase(os.path.realpath(p)) if p else ''",
  "def under(child, parent):",
  "    return child == parent or child.startswith(parent + os.sep)",
  "stage_n, shell_n, toolkit_n = norm(stage), norm(shell), norm(toolkit)",
  "me = os.getpid()",
  "out = []",
  "for proc in psutil.process_iter(['pid', 'name', 'exe', 'cwd', 'cmdline']):",
  "    try:",
  "        info = proc.info",
  "        pid = info.get('pid')",
  "        if pid == me:",
  "            continue",
  "        exe = info.get('exe') or ''",
  "        cwd = info.get('cwd') or ''",
  "        exe_n = norm(exe) if exe else ''",
  "        cwd_n = norm(cwd) if cwd else ''",
  "        if exe_n in (shell_n, toolkit_n) or (cwd_n and under(cwd_n, stage_n)):",
  "            out.append({'pid': pid, 'name': info.get('name') or '', 'exe': exe, 'cwd': cwd, 'cmdline': ' '.join(info.get('cmdline') or [])[:400]})",
  "    except (psutil.Error, OSError):",
  "        pass",
  "print(json.dumps(out))",
].join("\n");

export interface ProcessEntry {
  pid: number;
  name: string;
  exe: string;
  cwd: string;
  cmdline: string;
}

export async function snapshotProcesses(
  ctx: Pick<SmokeContext, "stage" | "platform" | "workDir">,
): Promise<ProcessEntry[]> {
  const python = toolkitPython(ctx.stage, ctx.platform);
  const output = await runChecked(
    python,
    ["-c", PY_PROCESS_SNAPSHOT, ctx.stage, shellExe(ctx.stage, ctx.platform), python],
    { cwd: ctx.workDir, timeoutMs: 30000, label: "process snapshot" },
  );
  return JSON.parse(output.trim());
}

const PY_TERMINATE_PROCESSES = [
  "import json, os, sys, psutil",
  "stage, shell, toolkit = [os.path.realpath(p) for p in sys.argv[1:4]]",
  "def norm(p):",
  "    return os.path.normcase(os.path.realpath(p)) if p else ''",
  "def under(child, parent):",
  "    return child == parent or child.startswith(parent + os.sep)",
  "stage_n, shell_n, toolkit_n = norm(stage), norm(shell), norm(toolkit)",
  "me = os.getpid()",
  "targets = []",
  "for proc in psutil.process_iter(['pid', 'exe', 'cwd']):",
  "    try:",
  "        info = proc.info",
  "        if info.get('pid') == me:",
  "            continue",
  "        exe = info.get('exe') or ''",
  "        cwd = info.get('cwd') or ''",
  "        exe_n = norm(exe) if exe else ''",
  "        cwd_n = norm(cwd) if cwd else ''",
  "        if exe_n in (shell_n, toolkit_n) or (cwd_n and under(cwd_n, stage_n)):",
  "            targets.append(proc)",
  "    except (psutil.Error, OSError):",
  "        pass",
  "for proc in targets:",
  "    try:",
  "        proc.terminate()",
  "    except (psutil.Error, OSError):",
  "        pass",
  "gone, alive = psutil.wait_procs(targets, timeout=3)",
  "for proc in alive:",
  "    try:",
  "        proc.kill()",
  "    except (psutil.Error, OSError):",
  "        pass",
  "print(json.dumps({'matched': [p.pid for p in targets], 'alive': [p.pid for p in alive]}))",
].join("\n");

export async function terminateStageProcesses(
  ctx: Pick<SmokeContext, "stage" | "platform" | "workDir">,
): Promise<{ matched: number[]; alive: number[] }> {
  const python = toolkitPython(ctx.stage, ctx.platform);
  const output = await runChecked(
    python,
    ["-c", PY_TERMINATE_PROCESSES, ctx.stage, shellExe(ctx.stage, ctx.platform), python],
    { cwd: ctx.workDir, timeoutMs: 30000, label: "terminate stage processes" },
  );
  return JSON.parse(output.trim());
}

// ---------------------------------------------------------------------------
// CDP client

interface BufferedEvent {
  method: string;
  params: any;
  sessionId?: string;
}

interface CdpWaiter {
  match: (event: BufferedEvent) => boolean;
  resolve: (params: any) => void;
  reject: (error: Error) => void;
  timer: NodeJS.Timeout;
}

const BUFFERED_EVENT_METHODS = new Set([
  "Target.attachedToTarget",
  "Target.targetCreated",
  "Target.targetInfoChanged",
  "Runtime.executionContextCreated",
  "Page.loadEventFired",
  "Page.frameNavigated",
]);

const MAX_BUFFERED_EVENTS = 2000;

export class CdpConnection {
  private socket: WebSocket;
  private nextId = 1;
  private pending = new Map<
    number,
    { method: string; resolve: (value: any) => void; reject: (error: Error) => void }
  >();
  private buffered: BufferedEvent[] = [];
  private waiters: CdpWaiter[] = [];
  private closedError: Error | null = null;
  private listeners = new Set<(event: BufferedEvent) => void>();

  private constructor(socket: WebSocket) {
    this.socket = socket;
    socket.addEventListener("message", (event: MessageEvent) => {
      const raw =
        typeof event.data === "string" ? event.data : Buffer.from(event.data as ArrayBuffer).toString("utf8");
      let message: any;
      try {
        message = JSON.parse(raw);
      } catch {
        return;
      }
      if (typeof message.id === "number") {
        const entry = this.pending.get(message.id);
        if (!entry) return;
        this.pending.delete(message.id);
        if (message.error) {
          const details = message.error.data ? ` (${message.error.data})` : "";
          entry.reject(new Error(`${entry.method}: ${message.error.message}${details}`));
        } else {
          entry.resolve(message.result ?? {});
        }
        return;
      }
      if (typeof message.method === "string") {
        const cdpEvent: BufferedEvent = {
          method: message.method,
          params: message.params ?? {},
          sessionId: message.sessionId,
        };
        for (const listener of [...this.listeners]) listener(cdpEvent);
        const index = this.waiters.findIndex((waiter) => waiter.match(cdpEvent));
        if (index !== -1) {
          const [waiter] = this.waiters.splice(index, 1);
          clearTimeout(waiter.timer);
          waiter.resolve(cdpEvent.params);
          return;
        }
        if (BUFFERED_EVENT_METHODS.has(cdpEvent.method)) {
          this.buffered.push(cdpEvent);
          if (this.buffered.length > MAX_BUFFERED_EVENTS) this.buffered.shift();
        }
      }
    });
    socket.addEventListener("close", () => {
      this.closedError = new Error("CDP connection closed");
      for (const entry of this.pending.values()) {
        entry.reject(new Error(`CDP connection closed while waiting for ${entry.method}`));
      }
      this.pending.clear();
      for (const waiter of this.waiters.splice(0)) {
        clearTimeout(waiter.timer);
        waiter.reject(new Error("CDP connection closed"));
      }
    });
  }

  static connect(url: string, timeoutMs = 15000): Promise<CdpConnection> {
    return new Promise<CdpConnection>((resolve, reject) => {
      const socket = new WebSocket(url);
      const timer = setTimeout(() => {
        try {
          socket.close();
        } catch {
          // ignore
        }
        reject(new Error(`TIMEOUT after ${timeoutMs}ms connecting to CDP ${url}`));
      }, timeoutMs);
      socket.addEventListener(
        "open",
        () => {
          clearTimeout(timer);
          resolve(new CdpConnection(socket));
        },
        { once: true },
      );
      socket.addEventListener(
        "error",
        () => {
          clearTimeout(timer);
          reject(new Error(`CDP websocket error: ${url}`));
        },
        { once: true },
      );
    });
  }

  send<T = any>(
    method: string,
    params: Record<string, unknown> = {},
    sessionId?: string,
    timeoutMs = 30000,
  ): Promise<T> {
    if (this.closedError) return Promise.reject(this.closedError);
    const id = this.nextId++;
    const payload: Record<string, unknown> = { id, method, params };
    if (sessionId !== undefined) payload.sessionId = sessionId;
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`TIMEOUT after ${timeoutMs}ms: CDP ${method}${sessionId ? ` [${sessionId}]` : ""}`));
      }, timeoutMs);
      this.pending.set(id, {
        method,
        resolve: (value) => {
          clearTimeout(timer);
          resolve(value);
        },
        reject: (error) => {
          clearTimeout(timer);
          reject(error);
        },
      });
      try {
        this.socket.send(JSON.stringify(payload));
      } catch (error) {
        this.pending.delete(id);
        clearTimeout(timer);
        reject(error instanceof Error ? error : new Error(String(error)));
      }
    });
  }

  waitForEvent<T = any>(
    method: string,
    predicate?: (params: any, event: BufferedEvent) => boolean,
    options: { sessionId?: string; timeoutMs?: number; label?: string } = {},
  ): Promise<T> {
    const { sessionId, timeoutMs = 30000, label = method } = options;
    const match = (event: BufferedEvent): boolean =>
      event.method === method &&
      (sessionId === undefined || event.sessionId === sessionId) &&
      (!predicate || predicate(event.params, event));
    const bufferedIndex = this.buffered.findIndex(match);
    if (bufferedIndex !== -1) {
      const [event] = this.buffered.splice(bufferedIndex, 1);
      return Promise.resolve(event.params as T);
    }
    if (this.closedError) return Promise.reject(this.closedError);
    return new Promise<T>((resolve, reject) => {
      const waiter: CdpWaiter = {
        match,
        resolve: (params) => resolve(params as T),
        reject,
        timer: setTimeout(() => {
          const index = this.waiters.indexOf(waiter);
          if (index !== -1) this.waiters.splice(index, 1);
          reject(new Error(`TIMEOUT after ${timeoutMs}ms waiting for CDP event ${label}`));
        }, timeoutMs),
      };
      this.waiters.push(waiter);
    });
  }

  findEvent(
    method: string,
    predicate?: (params: any, event: BufferedEvent) => boolean,
    sessionId?: string,
  ): { params: any; sessionId?: string } | undefined {
    const event = this.buffered.find(
      (item) =>
        item.method === method &&
        (sessionId === undefined || item.sessionId === sessionId) &&
        (!predicate || predicate(item.params, item)),
    );
    return event ? { params: event.params, sessionId: event.sessionId } : undefined;
  }

  removeEvent(method: string, predicate?: (params: any, event: BufferedEvent) => boolean): void {
    const index = this.buffered.findIndex(
      (item) => item.method === method && (!predicate || predicate(item.params, item)),
    );
    if (index !== -1) this.buffered.splice(index, 1);
  }

  onEvent(listener: (event: BufferedEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  close(): void {
    try {
      this.socket.close();
    } catch {
      // ignore
    }
  }
}

export async function evaluateValue<T = any>(
  conn: CdpConnection,
  target: EvalTarget,
  expression: string,
  options: { timeoutMs?: number; label?: string; awaitPromise?: boolean } = {},
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? 30000;
  const params: Record<string, unknown> = {
    expression,
    awaitPromise: options.awaitPromise ?? true,
    returnByValue: true,
  };
  if (target.contextId !== undefined) params.contextId = target.contextId;
  const response = await conn.send<any>(
    "Runtime.evaluate",
    params,
    target.sessionId,
    timeoutMs + 15000,
  );
  if (response.exceptionDetails) {
    const description =
      response.exceptionDetails.exception?.description ??
      response.exceptionDetails.text ??
      "unknown page exception";
    throw new Error(`${options.label ?? "page evaluation"} failed: ${description}`);
  }
  return response.result?.value as T;
}

// Wait for a DOM condition inside a document by observing the document with a
// MutationObserver. checkBody is JavaScript evaluated in the page: it returns
// a truthy snapshot when the condition holds, null while it has not been
// reached yet, and throws to abort immediately (e.g. an error route appeared).
export function waitForDom<T = any>(
  conn: CdpConnection,
  target: EvalTarget,
  checkBody: string,
  options: { timeoutMs?: number; label: string },
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? 60000;
  const label = JSON.stringify(options.label);
  const expression = `(() => new Promise((resolve, reject) => {
  const label = ${label};
  let finished = false;
  let observer = null;
  let timer = null;
  const finish = (isError, value) => {
    if (finished) return;
    finished = true;
    if (observer) { try { observer.disconnect(); } catch (e) {} }
    if (timer !== null) clearTimeout(timer);
    if (isError) reject(value); else resolve(value);
  };
  const check = () => {
${checkBody}
  };
  const tick = () => {
    let value;
    try { value = check(); } catch (error) {
      finish(true, error instanceof Error ? error : new Error(String(error)));
      return;
    }
    if (value) finish(false, value);
  };
  timer = setTimeout(() => {
    let state = null;
    try { state = check(); } catch (error) {
      finish(true, error instanceof Error ? error : new Error(String(error)));
      return;
    }
    finish(true, new Error("TIMEOUT waiting for " + label + ": " + JSON.stringify(state)));
  }, ${timeoutMs});
  observer = new MutationObserver(tick);
  const root = document.documentElement || document;
  observer.observe(root, { childList: true, subtree: true, attributes: true, characterData: true });
  tick();
}))()`;
  return evaluateValue<T>(conn, target, expression, {
    timeoutMs: timeoutMs + 10000,
    label: `wait ${options.label}`,
  });
}

export function pathKey(file: string, platform: Platform): string {
  const resolved = path.resolve(file);
  return platform === "windows" ? resolved.toLowerCase() : resolved;
}

export function formatError(error: unknown): string {
  if (error instanceof Error) return error.stack ?? error.message;
  return String(error);
}

export function writeFileSafe(file: string, content: string): void {
  ensureDir(path.dirname(file));
  fs.writeFileSync(file, content, "utf8");
}

// Run one small smoke step: record its id/title for the diagnostics (the
// failure report reads ctx.stepId), run it and log its duration.
export async function runSubstep(
  ctx: SmokeContext,
  id: string,
  title: string,
  fn: (ctx: SmokeContext) => Promise<void>,
): Promise<void> {
  ctx.markStep(id, title);
  const started = Date.now();
  await fn(ctx);
  ctx.log(`[${id}] OK (${Date.now() - started} ms)`);
}

export function closeShellConnections(ctx: SmokeContext): void {
  for (const run of [ctx.first, ctx.second, ctx.relaunched]) {
    if (!run?.browser) continue;
    try {
      run.browser.close();
    } catch {
      // already closed
    }
  }
}

const PAGE_SNAPSHOT_JS = `(() => {
  const frame = document.querySelector("iframe");
  const actions = document.querySelector("[data-slot='header-actions']");
  const header = document.querySelector("header.app-header h1");
  const sidebar = document.querySelector("aside[aria-label='Configuration sidebar']");
  return {
    href: location.href,
    pathname: location.pathname,
    title: document.title,
    bodyTail: document.body ? document.body.innerText.slice(-1500) : "",
    buttons: Array.from(document.querySelectorAll("button")).map(function (b) {
      return (b.getAttribute("title") || (b.textContent || "").trim()).slice(0, 80);
    }),
    iframeSrc: frame ? (frame.getAttribute("src") || frame.src) : null,
    iframeClass: frame ? frame.className : null,
    headerTitle: header ? (header.textContent || "").trim() : null,
    headerActionButtons: actions ? actions.querySelectorAll("button").length : null,
    sidebar: !!sidebar,
  };
})()`;

const IFRAME_SNAPSHOT_JS = `(() => {
  const header = document.querySelector("header.app-header h1");
  const actions = document.querySelector("[data-slot='header-actions']");
  const sidebar = document.querySelector("aside[aria-label='Configuration sidebar']");
  return {
    href: location.href,
    pathname: location.pathname,
    title: document.title,
    bodyTail: document.body ? document.body.innerText.slice(-1200) : "",
    headerTitle: header ? (header.textContent || "").trim() : null,
    headerActionButtons: actions ? actions.querySelectorAll("button").length : null,
    sidebar: !!sidebar,
    nodes: document.querySelectorAll("body *").length,
  };
})()`;

export async function capturePageSnapshot(ctx: SmokeContext): Promise<unknown> {
  const run = ctx.relaunched ?? ctx.second ?? ctx.first;
  if (!run || !run.browser || !run.pageSessionId) return null;
  const conn = run.browser;
  const snapshot: Record<string, unknown> = {};
  try {
    snapshot.page = await evaluateValue(conn, { sessionId: run.pageSessionId }, PAGE_SNAPSHOT_JS, {
      timeoutMs: 2000,
      awaitPromise: false,
      label: "page snapshot",
    });
  } catch (error) {
    snapshot.pageError = formatError(error);
  }
  let iframeTarget: EvalTarget | null = null;
  if (run.iframeSessionId) iframeTarget = { sessionId: run.iframeSessionId };
  else if (run.pageSessionId && run.iframeContextId !== undefined) {
    iframeTarget = { sessionId: run.pageSessionId, contextId: run.iframeContextId };
  }
  if (iframeTarget) {
    try {
      snapshot.iframe = await evaluateValue(conn, iframeTarget, IFRAME_SNAPSHOT_JS, {
        timeoutMs: 2000,
        awaitPromise: false,
        label: "iframe snapshot",
      });
    } catch (error) {
      snapshot.iframeError = formatError(error);
    }
  }
  return snapshot;
}

// Write summary.json (always) and the failure diagnostics (on failure): copies
// of stage/log and the captured stdout/stderr of the spawned shells. smoke.log
// is written live by the logger of main.ts.
export async function writeSummary(ctx: SmokeContext, failure: unknown | null): Promise<void> {
  ensureDir(ctx.diagnosticsDir);
  let installedDigest: string | null = null;
  try {
    installedDigest = sha256File(shellAsar(ctx.stage, ctx.platform));
  } catch {
    installedDigest = null;
  }
  let bundledDigest: string | null = null;
  try {
    bundledDigest = sha256File(findBundledAsar(ctx.stage, ctx.platform));
  } catch {
    bundledDigest = null;
  }
  let processes: unknown = null;
  try {
    processes = await snapshotProcesses(ctx);
  } catch (error) {
    processes = { error: formatError(error) };
  }
  const pageSnapshot = failure ? await capturePageSnapshot(ctx) : null;
  const stageLogs = readStageLogs(ctx);
  const summary = {
    completed: failure === null,
    failedStep: failure ? ctx.stepId : null,
    error: failure ? formatError(failure) : null,
    stage: ctx.stage,
    platform: ctx.platform,
    port: ctx.port,
    oldDigest: ctx.oldDigest ?? null,
    newDigest: ctx.newDigest ?? null,
    installedDigest,
    bundledDigest,
    newAppExists: fs.existsSync(stagedAsar(ctx.stage, ctx.platform)),
    stageLogFiles: stageLogs.files,
    snapshots: ctx.snapshots,
    pageSnapshot,
    processes,
  };
  writeFileSafe(
    path.join(ctx.diagnosticsDir, "summary.json"),
    `${JSON.stringify(summary, null, 2)}\n`,
  );

  if (!failure) return;
  const logDir = path.join(ctx.stage, "log");
  const destLogs = path.join(ctx.diagnosticsDir, "stage-log");
  ensureDir(destLogs);
  try {
    for (const name of fs.readdirSync(logDir)) {
      const src = path.join(logDir, name);
      try {
        if (fs.statSync(src).isFile()) fs.copyFileSync(src, path.join(destLogs, name));
      } catch {
        // a log being rotated or removed
      }
    }
  } catch {
    // no log directory yet
  }
  const shells: Array<[string, ShellRun | undefined]> = [
    ["first", ctx.first],
    ["second", ctx.second],
  ];
  for (const [tag, run] of shells) {
    if (!run?.proc) continue;
    writeFileSafe(path.join(ctx.diagnosticsDir, `electron-${tag}.stdout.log`), run.proc.stdout.text());
    writeFileSafe(path.join(ctx.diagnosticsDir, `electron-${tag}.stderr.log`), run.proc.stderr.text());
  }
}
