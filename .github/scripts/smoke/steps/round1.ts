// Round 1 of the release smoke driver: normal startup, real entry page and
// graceful close. Each small step (1a..1k) is a function in this file,
// separated by banner comments; the exported run(ctx) executes them in order
// and records every small step id for the diagnostics.

import * as fs from "node:fs";
import * as path from "node:path";
import {
  clearDir,
  findBundledAsar,
  pythonProbe,
  readStageLogs,
  runSubstep,
  shellAsar,
  shellExe,
  stagedAsar,
} from "../runtime.ts";
import type { SmokeContext } from "../runtime.ts";
import {
  assertBackendLog,
  assertDeployCreated,
  assertInstalledAsarMatchesBundled,
  assertNoStageProcesses,
  assertShellAlive,
  attachToShell,
  clickStart,
  fetchIframeDocument,
  startShell,
  waitAppFrame,
  waitRealEntryPage,
  waitSetupRoute,
} from "../launch.ts";
import { clickWindowClose, confirmCloseAndWaitExit } from "../close.ts";

// Small preflight helpers shared by 1a.

function requireFile(file: string, label: string): void {
  if (!fs.existsSync(file)) throw new Error(`1a: ${label} is missing: ${file}`);
  if (fs.statSync(file).size <= 0) throw new Error(`1a: ${label} is empty: ${file}`);
}

function requireExecutable(file: string, platform: string, label: string): void {
  if (platform === "windows") return;
  try {
    fs.accessSync(file, fs.constants.X_OK);
  } catch {
    throw new Error(`1a: ${label} has no execute bit: ${file}`);
  }
}

function requireSymlink(file: string, label: string): void {
  let link = false;
  try {
    link = fs.lstatSync(file).isSymbolicLink();
  } catch {
    link = false;
  }
  if (!link) throw new Error(`1a: ${label} is not a symlink: ${file}`);
}

// ============================================================================
// 1a  Static preflight: shell layout, source guards, toolkit probe, asar
//     digest invariant and a clean log directory (no waiting).
// ============================================================================
async function preflight(ctx: SmokeContext): Promise<void> {
  const exe = shellExe(ctx.stage, ctx.platform);
  const asar = shellAsar(ctx.stage, ctx.platform);
  requireFile(exe, "shell executable");
  requireExecutable(exe, ctx.platform, "shell executable");
  requireFile(asar, "installed app.asar");

  const resources = path.dirname(asar);
  if (fs.existsSync(path.join(resources, "default_app.asar"))) {
    throw new Error(`1a: electron-cleanup leftover is present: ${path.join(resources, "default_app.asar")}`);
  }
  if (ctx.platform === "macos") {
    if (fs.existsSync(path.join(resources, "version"))) {
      throw new Error(`1a: electron-cleanup leftover is present: ${path.join(resources, "version")}`);
    }
    const bundle = path.join(ctx.stage, "Alasio.app");
    requireFile(path.join(bundle, "Contents", "Info.plist"), "macOS Info.plist");
    const framework = path.join(bundle, "Contents", "Frameworks", "Electron Framework.framework");
    requireSymlink(path.join(framework, "Versions", "Current"), "macOS framework Versions/Current");
    requireSymlink(path.join(framework, "Electron Framework"), "macOS framework Electron Framework link");
  } else if (fs.existsSync(path.join(ctx.stage, "version"))) {
    throw new Error(`1a: electron-cleanup leftover is present: ${path.join(ctx.stage, "version")}`);
  }

  requireFile(path.join(ctx.stage, "gui.py"), "gui.py");
  requireFile(path.join(ctx.stage, "config", "deploy.template.yaml"), "config/deploy.template.yaml");
  if (fs.existsSync(path.join(ctx.stage, "alasio"))) {
    throw new Error(`1a: the release root contains the repository alasio/ package: ${path.join(ctx.stage, "alasio")}`);
  }
  if (fs.existsSync(path.join(ctx.stage, "ExampleMod"))) {
    throw new Error(`1a: the release root contains ExampleMod: ${path.join(ctx.stage, "ExampleMod")}`);
  }
  if (fs.existsSync(path.join(ctx.stage, "config", "deploy.yaml"))) {
    throw new Error(`1a: the release root contains config/deploy.yaml: ${path.join(ctx.stage, "config", "deploy.yaml")}`);
  }

  const probe = await pythonProbe(ctx.stage, ctx.platform);
  ctx.log(`[1a] toolkit probe: python=${probe.version} prefix=${probe.prefix}`);
  ctx.log(`[1a] bundled app.asar: ${probe.bundled_asar}`);
  ctx.snapshots.toolkit = probe;

  // The clean state comes before the digest invariant: the log directory is
  // emptied so a stale updater log from a previous run cannot be mistaken for
  // an update of this run.
  clearDir(path.join(ctx.stage, "log"));
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`1a: new-app.asar exists before the test: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  const bundled = findBundledAsar(ctx.stage, ctx.platform);
  const digest = assertInstalledAsarMatchesBundled(ctx, bundled);
  ctx.oldDigest = digest;
  ctx.log(`[1a] preflight OK (installed asar ${digest.slice(0, 16)})`);
}

// ============================================================================
// 1b  Start the shell and wait for its CDP browser websocket on stderr.
// ============================================================================
async function startShellStep(ctx: SmokeContext): Promise<void> {
  await startShell(ctx, "first");
}

// ============================================================================
// 1c  Connect browser-level CDP and attach the main page target.
// ============================================================================
async function attachPage(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1c requires 1b: the first shell has not been started");
  await attachToShell(ctx, ctx.first);
}

// ============================================================================
// 1d  Wait for the first-run setup page and its Start button.
// ============================================================================
async function waitSetup(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1d requires 1b: the first shell has not been started");
  const snapshot = await waitSetupRoute(ctx, ctx.first);
  ctx.snapshots.setupPage = snapshot;
}

// ============================================================================
// 1e  Click the Start button on the setup page (the real UI path).
// ============================================================================
async function clickStartStep(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1e requires 1b: the first shell has not been started");
  const snapshot = ctx.snapshots.setupPage as { label?: string } | undefined;
  if (!snapshot || !snapshot.label) throw new Error("1e requires 1d: the setup page snapshot is missing");
  const result = await clickStart(ctx, ctx.first, snapshot.label);
  ctx.snapshots.clickStart = result;
}

// ============================================================================
// 1f  Wait for the /app route and the visible backend iframe.
// ============================================================================
async function waitAppFrameStep(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1f requires 1b: the first shell has not been started");
  const snapshot = await waitAppFrame(ctx, ctx.first);
  ctx.snapshots.appFrame = snapshot;
}

// ============================================================================
// 1g  Wait for the real entry page inside the backend iframe.
// ============================================================================
async function waitEntryPage(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1g requires 1b: the first shell has not been started");
  const snapshot = await waitRealEntryPage(ctx, ctx.first);
  ctx.snapshots.entryPage = snapshot;
}

// ============================================================================
// 1h  Startup assertions after the entry page is up: the deploy.yaml was
//     generated with the model defaults, the backend log is clean, the iframe
//     document is served through the token injection, the shell is still
//     alive and no update happened.
// ============================================================================
async function startupAssertions(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1h requires 1b: the first shell has not been started");
  const run = ctx.first;
  assertShellAlive(ctx, run, { forbidRelaunch: true });
  assertDeployCreated(ctx);
  assertBackendLog(ctx, { minStarts: 1 });
  const fetched = await fetchIframeDocument(ctx, run);
  ctx.snapshots.iframeFetch = fetched;
  const bundled = findBundledAsar(ctx.stage, ctx.platform);
  assertInstalledAsarMatchesBundled(ctx, bundled);
  ctx.log("[1h] startup assertions OK");
}

// ============================================================================
// 1i  Click the title-bar close button on the webapp renderer and wait for
//     the confirmation dialog.
// ============================================================================
async function clickClose(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1i requires 1b: the first shell has not been started");
  const result = await clickWindowClose(ctx, ctx.first);
  ctx.snapshots.closeDialog = result;
}

// ============================================================================
// 1j  Confirm the close dialog and wait for the Electron exit event.
// ============================================================================
async function confirmClose(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1j requires 1b: the first shell has not been started");
  const result = await confirmCloseAndWaitExit(ctx, ctx.first);
  ctx.snapshots.closeExit = result;
}

// ============================================================================
// 1k  Closed-state assertions: the backend logged Lifespan end, no process of
//     the stage is left, deploy.yaml is kept, the digests did not move and the
//     first round triggered no update.
// ============================================================================
async function closedAssertions(ctx: SmokeContext): Promise<void> {
  if (!ctx.first) throw new Error("1k requires 1b: the first shell has not been started");
  if (!ctx.first.proc) throw new Error("1k: the first shell has no process handle");
  if (!ctx.first.proc.isExited()) throw new Error("1k: Electron has not exited");

  assertBackendLog(ctx, { minStarts: 1, requireEnd: true });
  await assertNoStageProcesses(ctx, "1k");

  const deploy = path.join(ctx.stage, "config", "deploy.yaml");
  if (!fs.existsSync(deploy)) throw new Error(`1k: config/deploy.yaml disappeared after the close: ${deploy}`);
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`1k: new-app.asar exists after the first round: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  if (readStageLogs(ctx).updaterFile) {
    throw new Error("1k: an updater log was written in the first round");
  }
  const bundled = findBundledAsar(ctx.stage, ctx.platform);
  assertInstalledAsarMatchesBundled(ctx, bundled);
  const combined = `${ctx.first.proc.stdout.text()}\n${ctx.first.proc.stderr.text()}`;
  if (combined.includes("Relaunch requested")) {
    throw new Error("1k: the first round requested a relaunch");
  }

  // The first round ends with the same state as 1a: only deploy.yaml and
  // logs were added. The logs stay for the diagnostic report; round 2 clears
  // them in 2a.
  ctx.log("[1k] graceful close assertions OK; first round complete");
}

// ============================================================================
// Round 1 runner: 1a -> 1b -> ... -> 1k.
// ============================================================================
export async function run(ctx: SmokeContext): Promise<void> {
  await runSubstep(ctx, "1a", "static preflight", preflight);
  await runSubstep(ctx, "1b", "start shell and wait for the CDP line", startShellStep);
  await runSubstep(ctx, "1c", "attach the page target", attachPage);
  await runSubstep(ctx, "1d", "wait for the first-run setup page", waitSetup);
  await runSubstep(ctx, "1e", "click Start", clickStartStep);
  await runSubstep(ctx, "1f", "wait for /app and the visible iframe", waitAppFrameStep);
  await runSubstep(ctx, "1g", "wait for the real entry page", waitEntryPage);
  await runSubstep(ctx, "1h", "startup assertions", startupAssertions);
  await runSubstep(ctx, "1i", "click the title-bar close button", clickClose);
  await runSubstep(ctx, "1j", "confirm close and wait for exit", confirmClose);
  await runSubstep(ctx, "1k", "closed-state assertions", closedAssertions);
}
