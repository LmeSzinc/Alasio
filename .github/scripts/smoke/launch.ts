// Reusable launch path of the smoke driver: start the shell and wait for CDP,
// attach the page, wait for the setup page and click Start, wait for the app
// iframe and its real entry page, and the startup assertions shared by both
// rounds.

import * as fs from "node:fs";
import * as path from "node:path";
import {
  CdpConnection,
  assertNoFatalOutput,
  backendOrigin,
  evaluateValue,
  formatError,
  readStageLogs,
  sha256File,
  shellAsar,
  shellExe,
  snapshotProcesses,
  spawnCaptured,
  stagedAsar,
  waitForDom,
} from "./runtime.ts";
import type { EvalTarget, ShellRun, SmokeContext } from "./runtime.ts";

const DEBUG_LINE = /DevTools listening on (ws:\/\/127\.0\.0\.1:(\d+)\/devtools\/browser\/\S+)/;

// Wait until a filesystem path appears, driven by fs.watch on its parent
// directory (no polling loop).
function waitForPath(target: string, timeoutMs: number, label: string): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    const exists = () => fs.existsSync(target);
    if (exists()) {
      resolve();
      return;
    }
    const watchers: fs.FSWatcher[] = [];
    let finished = false;
    let timer: NodeJS.Timeout | undefined;
    const finish = (error?: Error) => {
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
      else resolve();
    };
    const parent = path.dirname(target);
    const attachParentWatcher = () => {
      try {
        watchers.push(
          fs.watch(parent, () => {
            if (exists()) finish();
          }),
        );
      } catch {
        // parent not there yet; the grandparent watcher will attach it
      }
    };
    timer = setTimeout(() => finish(new Error(`TIMEOUT after ${timeoutMs}ms waiting for ${label}`)), timeoutMs);
    if (fs.existsSync(parent)) {
      attachParentWatcher();
    } else {
      let attached = false;
      try {
        watchers.push(
          fs.watch(path.dirname(parent), () => {
            if (!attached && fs.existsSync(parent)) {
              attached = true;
              attachParentWatcher();
            }
            if (exists()) finish();
          }),
        );
      } catch {
        // the parent appears with the socket; the failure guard covers a miss
      }
    }
    if (exists()) finish();
  });
}

async function startXvfb(ctx: SmokeContext): Promise<void> {
  if (ctx.platform !== "linux") return;
  let display = 99;
  while (fs.existsSync(`/tmp/.X11-unix/X${display}`) || fs.existsSync(`/tmp/.X${display}-lock`)) display += 1;
  const proc = spawnCaptured(
    "Xvfb",
    [`:${display}`, "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
    { label: "Xvfb" },
  );
  ctx.xvfb = proc.child;
  ctx.display = `:${display}`;
  ctx.log(`started Xvfb on :${display} (pid ${proc.pid})`);
  await waitForPath(`/tmp/.X11-unix/X${display}`, 15000, `Xvfb display :${display}`);
}

// 1b: spawn the shell and read its CDP browser websocket from stderr.
export async function startShell(ctx: SmokeContext, tag: string): Promise<ShellRun> {
  await startXvfb(ctx);
  const exe = shellExe(ctx.stage, ctx.platform);
  if (!fs.existsSync(exe)) throw new Error(`shell executable is missing: ${exe}`);
  const argv = ["--window=tray", `--remote-debugging-port=${ctx.port}`];
  const env: NodeJS.ProcessEnv = { ...process.env };
  if (ctx.platform === "linux" && ctx.display) env.DISPLAY = ctx.display;
  const proc = spawnCaptured(exe, argv, { cwd: ctx.stage, env, label: `shell ${tag}` });
  const run: ShellRun = { tag, proc, exe, argv };
  ctx.log(`[${tag}] spawned ${exe} (pid ${proc.pid}) ${argv.join(" ")}`);

  const debugLine = proc.stderr.waitForLine((line) => DEBUG_LINE.test(line), 60000, "DevTools listening line");
  const earlyExit = proc.exit.then((info) => {
    throw new Error(
      `shell exited before the DevTools line (code=${info.code}, signal=${info.signal})\n` +
        `stderr:\n${proc.stderr.text().slice(-4000)}\nstdout:\n${proc.stdout.text().slice(-2000)}`,
    );
  });
  void earlyExit.catch(() => undefined);
  const line = await Promise.race([debugLine, earlyExit]);
  const match = DEBUG_LINE.exec(line);
  if (!match) throw new Error(`unexpected DevTools line: ${line}`);
  const port = Number(match[2]);
  if (port !== ctx.port) {
    ctx.log(`note: DevTools reported port ${port}, requested ${ctx.port}`);
  }
  (run as ShellRun).wsUrl = match[1];
  ctx.log(`[${tag}] CDP browser websocket: ${match[1]}`);
  if (tag === "first") {
    ctx.first = run;
  } else if (tag === "second") {
    ctx.second = run;
  }
  return run;
}

interface PageTargetInfo {
  targetId: string;
  type: string;
  url: string;
  title?: string;
}

async function findPageTarget(conn: CdpConnection): Promise<PageTargetInfo | null> {
  const response = await conn.send<{ targetInfos: PageTargetInfo[] }>("Target.getTargets");
  const pages = response.targetInfos.filter((target) => target.type === "page");
  const bundle = pages.find((target) => (target.url || "").startsWith("app://bundle"));
  return bundle ?? pages[0] ?? null;
}

// 1c / 2b: connect browser CDP, attach the main page, enable Runtime/Page and
// turn on iframe target auto-attach for the OOPIF case.
export async function attachToShell(ctx: SmokeContext, run: ShellRun): Promise<void> {
  const wsUrl = run.wsUrl;
  if (!wsUrl) throw new Error("attachToShell called before startShell produced the DevTools websocket");
  const conn = await CdpConnection.connect(wsUrl, 15000);
  run.browser = conn;
  await conn.send("Target.setDiscoverTargets", { discover: true });
  let page = await findPageTarget(conn);
  if (!page) {
    const params = await conn.waitForEvent<any>(
      "Target.targetCreated",
      (p) => p.targetInfo && p.targetInfo.type === "page",
      { timeoutMs: 30000, label: "page target" },
    );
    page = params.targetInfo as PageTargetInfo;
  }
  const attached = await conn.send<{ sessionId: string }>("Target.attachToTarget", {
    targetId: page.targetId,
    flatten: true,
  });
  const sessionId = attached.sessionId;
  run.pageTargetId = page.targetId;
  run.pageSessionId = sessionId;
  ctx.log(`[${run.tag}] attached page target ${page.targetId} (${page.url}) session ${sessionId}`);
  await conn.send("Runtime.enable", {}, sessionId);
  await conn.send("Page.enable", {}, sessionId);
  if (run.tag === "first") ctx.firstTargetId = page.targetId;

  const ready = await evaluateValue<string>(conn, { sessionId }, "document.readyState", {
    awaitPromise: false,
    timeoutMs: 15000,
    label: "document.readyState",
  });
  if (ready !== "complete") {
    await conn.waitForEvent("Page.loadEventFired", undefined, {
      sessionId,
      timeoutMs: 30000,
      label: "document load",
    });
  }
  try {
    await conn.send(
      "Target.setAutoAttach",
      { autoAttach: true, waitForDebuggerOnStart: false, flatten: true },
      sessionId,
    );
  } catch (error) {
    ctx.log(`note: Target.setAutoAttach failed on the page session: ${formatError(error)}`);
  }
}

export async function launchShell(ctx: SmokeContext, tag: string): Promise<ShellRun> {
  const run = await startShell(ctx, tag);
  await attachToShell(ctx, run);
  return run;
}

function pageTarget(run: ShellRun): EvalTarget {
  if (!run.browser) throw new Error("shell is not attached to CDP");
  if (!run.pageSessionId) throw new Error("shell page session is missing");
  return { sessionId: run.pageSessionId };
}

// 1d: wait for the first-run setup page and its Start button.
export async function waitSetupRoute(
  ctx: SmokeContext,
  run: ShellRun,
): Promise<{ path: string; label: string; allButtons: string[]; state: any }> {
  const checkBody = `
    const path = location.pathname;
    if (path === "/error" || path.indexOf("/error") === 0) {
      throw new Error("renderer entered the error route: " + document.body.innerText.slice(0, 500));
    }
    if (path !== "/setup") return null;
    const buttons = Array.from(document.querySelectorAll("button"));
    const labels = buttons.map(function (b) { return (b.textContent || "").trim(); });
    let target = buttons.find(function (b) {
      return /^(Start|开始使用|開始使用|スタート|Iniciar)$/i.test((b.textContent || "").trim());
    });
    if (!target) target = buttons.find(function (b) { return b.classList.contains("h-14"); });
    if (!target && buttons.length > 0) target = buttons[buttons.length - 1];
    if (!target) return null;
    return { path: path, label: (target.textContent || "").trim(), allButtons: labels };
  `;
  const snapshot = await waitForDom<any>(run.browser!, pageTarget(run), checkBody, {
    timeoutMs: 60000,
    label: "first-run setup page with Start button",
  });
  const state = await evaluateValue<any>(run.browser!, pageTarget(run), "window.electronAPI.getSharedState()", {
    timeoutMs: 10000,
    label: "getSharedState on the setup page",
  });
  if (state.route !== "setup") {
    throw new Error(`setup page loaded but shared state route is ${JSON.stringify(state.route)}`);
  }
  if (state.isFirstTimeSetup !== true) {
    throw new Error(`setup page requires isFirstTimeSetup === true, got ${JSON.stringify(state.isFirstTimeSetup)}`);
  }
  ctx.log(`[${run.tag}] setup page ready, Start button label=${JSON.stringify(snapshot.label)}`);
  return { ...snapshot, state };
}

// 1e: click the real Start button on the setup page.
export async function clickStart(ctx: SmokeContext, run: ShellRun, label: string): Promise<{ clicked: string }> {
  const expression = `(() => {
    const wanted = ${JSON.stringify(label)};
    const buttons = Array.from(document.querySelectorAll("button"));
    let target = buttons.find(function (b) { return (b.textContent || "").trim() === wanted; });
    if (!target) target = buttons.find(function (b) { return b.classList.contains("h-14"); });
    if (!target) throw new Error("Start button not found; buttons=" + JSON.stringify(buttons.map(function (b) { return (b.textContent || "").trim(); })));
    target.click();
    return { clicked: (target.textContent || "").trim() };
  })()`;
  const result = await evaluateValue<{ clicked: string }>(run.browser!, pageTarget(run), expression, {
    timeoutMs: 10000,
    label: "click Start button",
  });
  ctx.log(`[${run.tag}] clicked Start button ${JSON.stringify(result.clicked)}`);
  return result;
}

// 1f: wait for the /app route and the iframe to become visible.
export async function waitAppFrame(
  ctx: SmokeContext,
  run: ShellRun,
  options: { rejectSetup?: boolean } = {},
): Promise<{ path: string; src: string; className: string }> {
  const origin = backendOrigin(ctx.backendPort);
  const rejectSetup = options.rejectSetup ? "true" : "false";
  const checkBody = `
    const path = location.pathname;
    if (path === "/error" || path.indexOf("/error") === 0) {
      throw new Error("renderer entered the error route " + path + ": " + document.body.innerText.slice(0, 500));
    }
    const state = window.electronAPI && window.electronAPI.getSharedStateSync ? window.electronAPI.getSharedStateSync() : null;
    if (state && state.backendStatus === "failed") {
      throw new Error("backendStatus is failed: " + JSON.stringify(state));
    }
    if (${rejectSetup} && path === "/setup") {
      throw new Error("renderer stayed on the setup route when a config already exists");
    }
    if (path !== "/app") return null;
    const frame = document.querySelector("iframe");
    if (!frame) return null;
    const src = frame.getAttribute("src") || frame.src || "";
    if (src.indexOf(${JSON.stringify(origin)}) !== 0) return null;
    if (!frame.classList.contains("opacity-100")) return null;
    return { path: path, src: src, className: frame.className };
  `;
  const snapshot = await waitForDom<any>(run.browser!, pageTarget(run), checkBody, {
    timeoutMs: 60000,
    label: "app route with visible backend iframe",
  });
  ctx.log(`[${run.tag}] /app route up, iframe src=${snapshot.src}`);
  return snapshot;
}

interface FrameNode {
  frame: { id: string; url: string; parentId?: string };
  childFrames?: FrameNode[];
}

function findFrame(node: FrameNode, origin: string): FrameNode | null {
  if (node.frame && typeof node.frame.url === "string" && node.frame.url.startsWith(origin)) return node;
  for (const child of node.childFrames ?? []) {
    const found = findFrame(child, origin);
    if (found) return found;
  }
  return null;
}

// Resolve the document that serves the backend UI: either an OOPIF CDP session
// (attached by Target.setAutoAttach) or an execution context of the main
// page's session for a same-process iframe.
export async function resolveIframe(ctx: SmokeContext, run: ShellRun): Promise<EvalTarget> {
  if (run.iframeSessionId) return { sessionId: run.iframeSessionId };
  if (run.iframeContextId !== undefined && run.pageSessionId) {
    return { sessionId: run.pageSessionId, contextId: run.iframeContextId };
  }
  const conn = run.browser!;
  const origin = backendOrigin(ctx.backendPort);

  // 1. OOPIF: Target.setAutoAttach already attached the iframe target.
  const attached = conn.findEvent(
    "Target.attachedToTarget",
    (params) =>
      params.targetInfo &&
      params.targetInfo.type === "iframe" &&
      String(params.targetInfo.url ?? "").startsWith(origin),
    run.pageSessionId,
  );
  if (attached && attached.params.sessionId) {
    const childSessionId = String(attached.params.sessionId);
    run.iframeSessionId = childSessionId;
    try {
      await conn.send("Runtime.enable", {}, childSessionId);
    } catch (error) {
      ctx.log(`note: Runtime.enable on the iframe session failed: ${formatError(error)}`);
    }
    ctx.log(`[${run.tag}] iframe is an OOPIF target, session ${childSessionId}`);
    return { sessionId: childSessionId };
  }

  // 2. OOPIF listed by the browser: Electron 22 exposes the cross-origin
  // iframe as a target of type "iframe" without an auto-attach event, so
  // query the target list and attach it directly.
  const targetList = await conn.send<{
    targetInfos: Array<{ targetId: string; type: string; url: string }>;
  }>("Target.getTargets");
  const iframeTarget = targetList.targetInfos.find(
    (target) => target.type === "iframe" && String(target.url ?? "").startsWith(origin),
  );
  if (iframeTarget) {
    const attachedTarget = await conn.send<{ sessionId: string }>("Target.attachToTarget", {
      targetId: iframeTarget.targetId,
      flatten: true,
    });
    run.iframeSessionId = attachedTarget.sessionId;
    try {
      await conn.send("Runtime.enable", {}, attachedTarget.sessionId);
    } catch (error) {
      ctx.log(`note: Runtime.enable on the iframe session failed: ${formatError(error)}`);
    }
    ctx.log(
      `[${run.tag}] iframe is an OOPIF target ${iframeTarget.targetId}, session ${attachedTarget.sessionId}`,
    );
    return { sessionId: attachedTarget.sessionId };
  }

  // 3. Same-process iframe: find the child frame in the page frame tree.
  const tree = await conn.send<{ frameTree: FrameNode }>("Page.getFrameTree", {}, run.pageSessionId);
  const frame = findFrame(tree.frameTree, origin);
  if (frame) {
    const frameId = frame.frame.id;
    const context = conn.findEvent(
      "Runtime.executionContextCreated",
      (params) =>
        params.context &&
        params.context.auxData &&
        params.context.auxData.frameId === frameId &&
        params.context.auxData.isDefault === true,
      run.pageSessionId,
    );
    if (context && context.params.context) {
      run.iframeContextId = context.params.context.id as number;
      ctx.log(`[${run.tag}] iframe is a same-process frame, context ${run.iframeContextId}`);
      return { sessionId: run.pageSessionId!, contextId: run.iframeContextId };
    }
    const created = await conn.send<{ executionContextId: number }>(
      "Page.createIsolatedWorld",
      { frameId, worldName: "alasio-smoke" },
      run.pageSessionId,
    );
    run.iframeContextId = created.executionContextId;
    ctx.log(`[${run.tag}] iframe is a same-process frame, isolated context ${run.iframeContextId}`);
    return { sessionId: run.pageSessionId!, contextId: run.iframeContextId };
  }

  // 4. The target has not appeared yet: wait for it (event driven).
  const params = await conn.waitForEvent<any>(
    "Target.attachedToTarget",
    (p) =>
      p.targetInfo &&
      p.targetInfo.type === "iframe" &&
      String(p.targetInfo.url ?? "").startsWith(origin),
    { sessionId: run.pageSessionId, timeoutMs: 30000, label: "iframe target" },
  );
  const childSessionId = String(params.sessionId);
  run.iframeSessionId = childSessionId;
  try {
    await conn.send("Runtime.enable", {}, childSessionId);
  } catch (error) {
    ctx.log(`note: Runtime.enable on the iframe session failed: ${formatError(error)}`);
  }
  ctx.log(`[${run.tag}] iframe attached late as OOPIF session ${childSessionId}`);
  return { sessionId: childSessionId };
}

export function iframeTarget(run: ShellRun): EvalTarget {
  if (run.iframeSessionId) return { sessionId: run.iframeSessionId };
  if (run.pageSessionId && run.iframeContextId !== undefined) {
    return { sessionId: run.pageSessionId, contextId: run.iframeContextId };
  }
  throw new Error("iframe target has not been resolved yet");
}

// 1g / 2g: wait for the real page inside the backend iframe. With the
// release tree carrying no mod the frontend Entry page stays on `/` and draws
// the header title "Alasio", the header action icons and the configuration
// sidebar. After the updater's 10 second START_WINDOW the relaunched process
// has usually been up long enough for the Entry fallback to land on
// /dev/config (the Config Manager page); allowFallback accepts that real page
// too, with the same header icons, sidebar and content checks.
export async function waitRealEntryPage(
  ctx: SmokeContext,
  run: ShellRun,
  options: { allowFallback?: boolean } = {},
): Promise<any> {
  const target = await resolveIframe(ctx, run);
  const allowFallback = options.allowFallback ? "true" : "false";
  const checkBody = `
    const path = location.pathname;
    if (path === "/error" || path.indexOf("/error") === 0) {
      throw new Error("frontend entered the error route " + path + ": " + document.body.innerText.slice(0, 500));
    }
    const header = document.querySelector("header.app-header h1");
    const title = header ? (header.textContent || "").trim() : null;
    const actions = document.querySelector("[data-slot='header-actions']");
    const actionButtons = actions ? Array.from(actions.querySelectorAll("button")) : [];
    const withSvg = actionButtons.filter(function (b) { return !!b.querySelector("svg"); }).length;
    const sidebar = document.querySelector("aside[aria-label='Configuration sidebar']");
    const settings = sidebar ? sidebar.querySelector("button[aria-label='Open configuration settings']") : null;
    const main = document.querySelector("main.app-content");
    const contentHeader = document.querySelector("main.app-content h1");
    const contentTitle = contentHeader ? (contentHeader.textContent || "").trim() : null;
    const nodes = document.querySelectorAll("body *").length;
    const snapshot = {
      path: path,
      href: location.href,
      title: title,
      contentTitle: contentTitle,
      actionButtons: actionButtons.length,
      withSvg: withSvg,
      sidebar: !!sidebar,
      settingsButton: !!settings,
      mainContent: !!main,
      nodes: nodes,
    };
    const commonOk = !!title && !!actions && actionButtons.length === 2 && withSvg === 2 &&
      !!sidebar && !!settings && !!main && nodes > 20;
    if (!commonOk) return null;
    if (path === "/" && title === "Alasio") { snapshot.kind = "entry"; return snapshot; }
    if (${allowFallback} && path === "/dev/config" && contentTitle) { snapshot.kind = "config-manager"; return snapshot; }
    return null;
  `;
  const snapshot = await waitForDom<any>(run.browser!, target, checkBody, {
    timeoutMs: 60000,
    label: "real page inside the backend iframe",
  });
  ctx.log(`[${run.tag}] real page ready: ${JSON.stringify(snapshot)}`);
  return snapshot;
}

// 1h / 2h: fetch the iframe page through the Electron webRequest token
// injection and require HTTP 200 with an HTML body.
export async function fetchIframeDocument(ctx: SmokeContext, run: ShellRun): Promise<any> {
  const target = iframeTarget(run);
  const expression = `fetch(location.href).then(async function (response) {
    const text = await response.text();
    return { status: response.status, hasBody: text.indexOf("<body") !== -1, length: text.length };
  })`;
  const result = await evaluateValue<any>(run.browser!, target, expression, {
    timeoutMs: 30000,
    label: "fetch iframe document",
  });
  if (result.status !== 200 || !result.hasBody) {
    throw new Error(`iframe fetch did not return a real page: ${JSON.stringify(result)}`);
  }
  ctx.log(`[${run.tag}] iframe document fetched: status=${result.status} length=${result.length}`);
  return result;
}

export function assertDeployCreated(ctx: SmokeContext): void {
  const file = path.join(ctx.stage, "config", "deploy.yaml");
  if (!fs.existsSync(file)) {
    throw new Error(`config/deploy.yaml was not created by the backend startup: ${file}`);
  }
  const content = fs.readFileSync(file, "utf8");
  const expected: Array<[RegExp, string]> = [
    [/^\s*PythonExecutable:\s*['"]?\.\/toolkit\/python\.exe['"]?\s*$/m, "Python.PythonExecutable: ./toolkit/python.exe"],
    [new RegExp(`^\\s*Port:\\s*${ctx.backendPort}\\s*$`, "m"), `Backend.Port: ${ctx.backendPort}`],
    [/^\s*AutoUpdate:\s*true\s*$/m, "Update.AutoUpdate: true"],
  ];
  for (const [pattern, description] of expected) {
    if (!pattern.test(content)) {
      throw new Error(`config/deploy.yaml is missing ${description}\ncontent:\n${content.slice(0, 2000)}`);
    }
  }
  ctx.log("config/deploy.yaml was created with the model defaults");
}

export function assertBackendLog(
  ctx: SmokeContext,
  options: { minStarts?: number; requireEnd?: boolean },
): void {
  const logs = readStageLogs(ctx);
  const starts = (logs.backend.match(/Lifespan start/g) ?? []).length;
  if (options.minStarts !== undefined && starts < options.minStarts) {
    throw new Error(
      `backend log has ${starts} "Lifespan start" entries, expected at least ${options.minStarts}; files=${logs.files.join(", ")}`,
    );
  }
  if (options.requireEnd && !logs.backend.includes("Lifespan end")) {
    throw new Error(`backend log has no "Lifespan end"; files=${logs.files.join(", ")}`);
  }
  const lines = logs.backend.split(/\r?\n/);
  const errorLines = lines.filter((line) => line.includes("| ERROR |"));
  if (errorLines.length > 0) {
    throw new Error(`backend log contains ERROR lines:\n${errorLines.slice(0, 5).join("\n")}`);
  }
  if (logs.backend.includes("Traceback (most recent call last)")) {
    throw new Error("backend log contains a Traceback");
  }
  ctx.log(`backend logs clean (Lifespan start x${starts}${options.requireEnd ? ", Lifespan end" : ""})`);
}

export function assertShellAlive(ctx: SmokeContext, run: ShellRun, options: { forbidRelaunch?: boolean } = {}): void {
  if (!run.proc) throw new Error(`shell ${run.tag}: no process handle was captured`);
  assertNoFatalOutput(run, `shell ${run.tag}`);
  if (run.proc.isExited()) {
    throw new Error(
      `shell ${run.tag} exited early: ${JSON.stringify(run.proc.exitInfo())}\n` +
        `stderr:\n${run.proc.stderr.text().slice(-4000)}`,
    );
  }
  const combined = `${run.proc.stdout.text()}\n${run.proc.stderr.text()}`;
  if (options.forbidRelaunch !== false && combined.includes("Relaunch requested")) {
    throw new Error(`shell ${run.tag}: unexpected "Relaunch requested" in the output`);
  }
}

export function assertInstalledAsarMatchesBundled(ctx: SmokeContext, bundledAsar: string): string {
  const installed = shellAsar(ctx.stage, ctx.platform);
  const installedDigest = sha256File(installed);
  const bundledDigest = sha256File(bundledAsar);
  if (installedDigest !== bundledDigest) {
    throw new Error(
      `installed app.asar (${installedDigest}) differs from the bundled app.asar (${bundledDigest}); ` +
        "the release assembly did not align them",
    );
  }
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`new-app.asar exists unexpectedly: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  const logs = readStageLogs(ctx);
  if (logs.updaterFile) {
    throw new Error(`unexpected updater log before the fake update: ${logs.updaterFile}`);
  }
  ctx.log(`installed app.asar == bundled app.asar (${installedDigest.slice(0, 16)})`);
  return installedDigest;
}

export async function assertNoStageProcesses(ctx: SmokeContext, label: string): Promise<void> {
  const entries = await snapshotProcesses(ctx);
  if (entries.length > 0) {
    throw new Error(`${label}: processes of the stage are still running: ${JSON.stringify(entries)}`);
  }
  ctx.log(`${label}: no process of the stage is running`);
}

export function assertDigestEqual(actual: string, expected: string, label: string): void {
  if (actual !== expected) throw new Error(`${label}: digest ${actual} != expected ${expected}`);
}
