// Round 2 of the release smoke driver: fake an app.asar update in the wheel's
// bundled archive and verify the full relaunch chain. Each small step
// (2a..2i) is a function in this file, separated by banner comments; the
// exported run(ctx) executes them in order and records every small step id for
// the diagnostics.

import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import {
  assertNoFatalOutput,
  clearDir,
  closeShellConnections,
  ensureDir,
  evaluateValue,
  findBundledAsar,
  formatError,
  pathKey,
  readStageLogs,
  runAsar,
  runSubstep,
  sha256File,
  shellAsar,
  shellExe,
  snapshotProcesses,
  stagedAsar,
  terminateStageProcesses,
  waitForUpdaterLog,
  withTimeout,
  writeSummary,
} from "../runtime.ts";
import type { ShellRun, SmokeContext } from "../runtime.ts";
import {
  assertBackendLog,
  attachToShell,
  fetchIframeDocument,
  launchShell,
  waitAppFrame,
  waitRealEntryPage,
} from "../launch.ts";

// ============================================================================
// 2a  Fake update fixture: rewrite the wheel's bundled app.asar (the update
//     source) with an archive that carries a harmless marker so its sha256
//     differs from the installed one. The installed archive stays untouched.
// ============================================================================
async function fakeUpdate(ctx: SmokeContext): Promise<void> {
  const installed = shellAsar(ctx.stage, ctx.platform);
  const bundled = findBundledAsar(ctx.stage, ctx.platform);
  const oldDigest = sha256File(installed);
  const bundledDigest = sha256File(bundled);
  if (bundledDigest !== oldDigest) {
    throw new Error(
      `2a: installed app.asar (${oldDigest}) and bundled app.asar (${bundledDigest}) differ before the fake update`,
    );
  }
  if (ctx.oldDigest && ctx.oldDigest !== oldDigest) {
    throw new Error(`2a: installed app.asar changed since 1a (${ctx.oldDigest} -> ${oldDigest})`);
  }
  ctx.oldDigest = oldDigest;

  const deploy = path.join(ctx.stage, "config", "deploy.yaml");
  ctx.snapshots.deployYamlDigest = sha256File(deploy);

  const fixtureDir = path.join(ctx.workDir, "asar-fixture");
  clearDir(fixtureDir);
  await runAsar(ctx, ["unpack", bundled, fixtureDir], "unpack bundled app.asar");
  const packageJson = JSON.parse(fs.readFileSync(path.join(fixtureDir, "package.json"), "utf8"));
  const mainRel = String(packageJson.main ?? "");
  if (!mainRel) throw new Error("2a: package.json in the bundled app.asar has no main");
  if (!fs.existsSync(path.join(fixtureDir, mainRel))) {
    throw new Error(`2a: package.json.main points to a missing file: ${mainRel}`);
  }
  const rendererIndex = path.join(fixtureDir, "dist", "renderer", "index.html");
  if (!fs.existsSync(rendererIndex)) {
    throw new Error(`2a: bundled app.asar has no renderer index.html: ${rendererIndex}`);
  }

  const nonce = randomUUID();
  const marker = path.join(fixtureDir, "dist", "renderer", "smoke-updated-marker.txt");
  ensureDir(path.dirname(marker));
  fs.writeFileSync(marker, `smoke app.asar update marker ${nonce}\n`, "utf8");

  const packed = path.join(ctx.workDir, "bundled-updated.asar");
  fs.rmSync(packed, { force: true });
  await runAsar(ctx, ["pack", fixtureDir, packed], "pack the updated app.asar");
  const temp = `${bundled}.smoke.tmp`;
  fs.copyFileSync(packed, temp);
  fs.renameSync(temp, bundled);

  const newDigest = sha256File(bundled);
  if (newDigest === oldDigest) {
    throw new Error("2a: the fake update did not change the bundled app.asar digest");
  }
  if (sha256File(installed) !== oldDigest) {
    throw new Error("2a: the installed app.asar changed during the fixture setup");
  }
  ctx.newDigest = newDigest;
  ctx.snapshots.asarFixture = { oldDigest, newDigest, markerNonce: nonce };
  ctx.log(`[2a] bundled app.asar updated: ${oldDigest.slice(0, 16)} -> ${newDigest.slice(0, 16)}`);

  // Round 2 starts with an empty log directory; deploy.yaml stays (it makes
  // the second launch skip the setup page).
  clearDir(path.join(ctx.stage, "log"));
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`2a: new-app.asar exists before the relaunch: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  ctx.snapshots.deployYamlKept = true;
  ctx.log("[2a] fake update fixture ready");
}

// ============================================================================
// 2b  Start the shell for round 2 (config/deploy.yaml now exists), register
//     the updater-log watch before spawning and attach CDP. The route must not
//     be setup or error.
// ============================================================================
async function launchSecond(ctx: SmokeContext): Promise<void> {
  if (!ctx.newDigest) throw new Error("2b requires 2a: the fake update fixture is missing");

  // Register the watch before launching so neither the file creation nor an
  // early append can be missed.
  const logDir = path.join(ctx.stage, "log");
  ctx.updaterLog = waitForUpdaterLog(logDir, 180000);
  void ctx.updaterLog.catch(() => undefined);

  const run = await launchShell(ctx, "second");
  const state = await evaluateValue<any>(
    run.browser!,
    { sessionId: run.pageSessionId! },
    "window.electronAPI.getSharedState()",
    { timeoutMs: 15000, label: "round 2 shared state" },
  );
  if (state.isFirstTimeSetup !== false) {
    throw new Error(`2b: round 2 must not be in first-time setup: ${JSON.stringify(state)}`);
  }
  if (state.route === "setup" || state.route === "error") {
    throw new Error(`2b: round 2 entered route ${JSON.stringify(state.route)}: ${JSON.stringify(state)}`);
  }
  assertNoFatalOutput(run, "round 2 shell");
  ctx.log(`[2b] second shell attached (route=${state.route}, backendStatus=${state.backendStatus})`);
}

// ============================================================================
// 2c  The second-round shell must exit with code 0 after the backend requests
//     the relaunch.
// ============================================================================
async function waitRelaunchExit(ctx: SmokeContext): Promise<void> {
  if (!ctx.second || !ctx.second.proc) throw new Error("2c requires 2b: the second shell is not running");
  const proc = ctx.second.proc;
  const info = await proc.waitExit(180000, "Electron exit after the backend relaunch request");
  if (info.code !== 0) {
    throw new Error(
      `2c: Electron exited with code ${info.code} (signal ${info.signal}) instead of 0\n` +
        `stderr:\n${proc.stderr.text().slice(-4000)}\nstdout:\n${proc.stdout.text().slice(-2000)}`,
    );
  }
  const output = `${proc.stdout.text()}\n${proc.stderr.text()}`;
  if (!output.includes("Relaunch requested by the backend, shutting the chain down")) {
    throw new Error(
      "2c: the Electron output has no relaunch request line\n" +
        `stderr:\n${proc.stderr.text().slice(-4000)}\nstdout:\n${proc.stdout.text().slice(-2000)}`,
    );
  }
  ctx.snapshots.secondExit = info;
  ctx.log("[2c] Electron exited with code 0 after the relaunch request");
}

// ============================================================================
// 2d  Wait for the updater log to reach `relaunch: started` and assert the
//     line order and the absence of errors.
// ============================================================================
async function waitUpdaterLog(ctx: SmokeContext): Promise<void> {
  if (!ctx.updaterLog) throw new Error("2d requires 2b: the updater log watch was not registered");
  const { file, content } = await ctx.updaterLog;
  ctx.snapshots.updaterLog = { file };

  const required = ["preflight: ", "wait: the old chain is gone", "replace: installed", "relaunch: started"];
  let previous = -1;
  for (const token of required) {
    const index = content.indexOf(token);
    if (index === -1) {
      throw new Error(`2d: updater log is missing ${JSON.stringify(token)} (${file})\n${content.slice(-4000)}`);
    }
    if (index < previous) {
      throw new Error(`2d: updater log order is wrong at ${JSON.stringify(token)} (${file})\n${content.slice(-4000)}`);
    }
    previous = index;
  }
  const preflightCount = content.split("preflight:").length - 1;
  if (preflightCount !== 1) {
    throw new Error(`2d: expected exactly one preflight line, found ${preflightCount}\n${content}`);
  }
  if (content.includes("| ERROR |")) {
    throw new Error(`2d: updater log contains an ERROR line\n${content}`);
  }
  if (/replace: .* failed/.test(content) || /relaunch: .* failed/.test(content)) {
    throw new Error(`2d: updater log reports a failed step\n${content}`);
  }
  ctx.log(`[2d] updater log OK (${file})`);
}

// ============================================================================
// 2e  The installed app.asar was replaced by the fake-updated archive, the
//     staging file is consumed and a new Electron process is running.
// ============================================================================
async function verifyReplace(ctx: SmokeContext): Promise<void> {
  if (!ctx.newDigest || !ctx.oldDigest) throw new Error("2e requires 2a: the fixture digests are missing");
  const installed = shellAsar(ctx.stage, ctx.platform);
  const digest = sha256File(installed);
  if (digest !== ctx.newDigest) {
    throw new Error(`2e: installed app.asar digest ${digest} != new digest ${ctx.newDigest}`);
  }
  if (digest === ctx.oldDigest) {
    throw new Error("2e: installed app.asar still carries the old digest");
  }
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`2e: new-app.asar still exists after the replace: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  const listing = await runAsar(ctx, ["list", installed], "list installed app.asar");
  if (!listing.includes("dist/renderer/smoke-updated-marker.txt")) {
    throw new Error("2e: the installed app.asar does not contain the fake update marker");
  }

  const entries = await snapshotProcesses(ctx);
  const shellKey = pathKey(shellExe(ctx.stage, ctx.platform), ctx.platform);
  const shellPids = entries
    .filter((entry) => entry.exe && pathKey(entry.exe, ctx.platform) === shellKey)
    .map((entry) => entry.pid);
  const firstPid = ctx.first?.proc?.pid;
  if (shellPids.length === 0) {
    throw new Error(`2e: no Electron process is running for the relaunched shell; snapshot=${JSON.stringify(entries)}`);
  }
  if (firstPid !== undefined && shellPids.includes(firstPid)) {
    throw new Error(`2e: the first Electron pid ${firstPid} is still running`);
  }
  if (firstPid !== undefined && !shellPids.some((pid) => pid !== firstPid)) {
    throw new Error(`2e: no new Electron process (pid != ${firstPid}) is running; pids=${JSON.stringify(shellPids)}`);
  }
  ctx.snapshots.relaunchedShellPids = shellPids;
  ctx.log(`[2e] installed app.asar replaced, new Electron pids=${JSON.stringify(shellPids)}`);
}

// ============================================================================
// 2f  Attach the Electron process the updater relaunched. It reuses the same
//     debugging port; a single GET to /json/version gives its websocket.
// ============================================================================
async function attachNewShell(ctx: SmokeContext): Promise<void> {
  const url = `http://127.0.0.1:${ctx.port}/json/version`;
  const response = await withTimeout(fetch(url), 30000, `single GET ${url}`);
  if (!response.ok) {
    throw new Error(`2f: ${url} returned HTTP ${response.status}`);
  }
  const body = (await response.json()) as { webSocketDebuggerUrl?: string };
  if (!body.webSocketDebuggerUrl) {
    throw new Error(`2f: ${url} has no webSocketDebuggerUrl: ${JSON.stringify(body)}`);
  }
  const relaunched: ShellRun = {
    tag: "relaunched",
    exe: shellExe(ctx.stage, ctx.platform),
    argv: ["--window=tray", `--remote-debugging-port=${ctx.port}`],
    wsUrl: body.webSocketDebuggerUrl,
  };
  await attachToShell(ctx, relaunched);
  if (!relaunched.pageTargetId) throw new Error("2f: the relaunched shell has no page target");
  if (ctx.firstTargetId && relaunched.pageTargetId === ctx.firstTargetId) {
    throw new Error(`2f: the new page target id equals the first process target id: ${relaunched.pageTargetId}`);
  }
  ctx.relaunched = relaunched;
  ctx.log(`[2f] attached the relaunched Electron page target ${relaunched.pageTargetId}`);
}

// ============================================================================
// 2g  The relaunched Electron goes straight to /app (deploy.yaml exists) and
//     loads the real page again.
// ============================================================================
async function waitPageAfterUpdate(ctx: SmokeContext): Promise<void> {
  const run = ctx.relaunched;
  if (!run) throw new Error("2g requires 2f: the relaunched shell is not attached");
  const frame = await waitAppFrame(ctx, run, { rejectSetup: true });
  ctx.snapshots.appFrameAfterUpdate = frame;
  const entry = await waitRealEntryPage(ctx, run, { allowFallback: true });
  ctx.snapshots.entryPageAfterUpdate = entry;
}

// ============================================================================
// 2h  After the relaunch the chain serves the new build, deploy.yaml is
//     unchanged, the backend started twice in this round, the installed
//     archive is the new digest and there is no second update loop.
// ============================================================================
async function postRelaunchAssertions(ctx: SmokeContext): Promise<void> {
  const run = ctx.relaunched;
  if (!run) throw new Error("2h requires 2f: the relaunched shell is not attached");
  if (!ctx.newDigest) throw new Error("2h requires 2a: the new digest is missing");

  const deploy = path.join(ctx.stage, "config", "deploy.yaml");
  if (!fs.existsSync(deploy)) throw new Error(`2h: config/deploy.yaml disappeared: ${deploy}`);
  if (ctx.snapshots.deployYamlDigest && sha256File(deploy) !== ctx.snapshots.deployYamlDigest) {
    throw new Error("2h: config/deploy.yaml changed during the relaunch");
  }

  // Round 2 logs: the first process started the backend once, the relaunched
  // process started it a second time.
  assertBackendLog(ctx, { minStarts: 2 });
  await fetchIframeDocument(ctx, run);

  const installed = shellAsar(ctx.stage, ctx.platform);
  const digest = sha256File(installed);
  if (digest !== ctx.newDigest) {
    throw new Error(`2h: installed app.asar digest ${digest} != new digest ${ctx.newDigest}`);
  }
  if (fs.existsSync(stagedAsar(ctx.stage, ctx.platform))) {
    throw new Error(`2h: new-app.asar exists after the relaunch: ${stagedAsar(ctx.stage, ctx.platform)}`);
  }
  const logs = readStageLogs(ctx);
  if (!logs.updaterFile) throw new Error("2h: the updater log is missing");
  const preflights = logs.updater.split("preflight:").length - 1;
  if (preflights !== 1) {
    throw new Error(`2h: updater log has ${preflights} preflight lines (a second update loop?)\n${logs.updater}`);
  }
  if (logs.updater.includes("| ERROR |")) {
    throw new Error(`2h: updater log contains an ERROR line\n${logs.updater}`);
  }
  const bundled = findBundledAsar(ctx.stage, ctx.platform);
  if (sha256File(bundled) !== ctx.newDigest) {
    throw new Error("2h: bundled app.asar changed unexpectedly");
  }

  const entries = await snapshotProcesses(ctx);
  const shellKey = pathKey(shellExe(ctx.stage, ctx.platform), ctx.platform);
  const pids = entries
    .filter((entry) => entry.exe && pathKey(entry.exe, ctx.platform) === shellKey)
    .map((entry) => entry.pid);
  const firstPid = ctx.first?.proc?.pid;
  if (pids.length === 0) throw new Error("2h: the relaunched Electron process is not running");
  if (firstPid !== undefined && pids.includes(firstPid)) {
    throw new Error(`2h: the first Electron pid ${firstPid} is running again`);
  }
  ctx.snapshots.postRelaunchShellPids = pids;
  ctx.log(`[2h] post-relaunch assertions OK (Electron pids=${JSON.stringify(pids)})`);
}

// ============================================================================
// 2i  Terminate the relaunched Electron chain, stop Xvfb on Linux, verify no
//     process of the stage is left and write the success summary checkpoint.
// ============================================================================
async function cleanup(ctx: SmokeContext): Promise<void> {
  closeShellConnections(ctx);

  let terminated: { matched: number[]; alive: number[] } | null = null;
  try {
    terminated = await terminateStageProcesses(ctx);
    ctx.log(`[2i] terminated stage processes: matched=${JSON.stringify(terminated.matched)}`);
  } catch (error) {
    ctx.log(`[2i] terminate note: ${formatError(error)}`);
  }
  ctx.snapshots.cleanup = terminated;

  const remaining = await snapshotProcesses(ctx);
  if (remaining.length > 0) {
    throw new Error(`2i: stage processes are still running after cleanup: ${JSON.stringify(remaining)}`);
  }

  if (ctx.xvfb) {
    const xvfb = ctx.xvfb;
    ctx.xvfb = undefined;
    const exited = new Promise<void>((resolve) => {
      if (xvfb.exitCode !== null || xvfb.signalCode !== null) resolve();
      else xvfb.once("exit", () => resolve());
    });
    xvfb.kill();
    try {
      await withTimeout(exited, 10000, "Xvfb exit");
    } catch (error) {
      ctx.log(`[2i] Xvfb stop note: ${formatError(error)}`);
    }
  }

  await writeSummary(ctx, null);
  ctx.log("[2i] cleanup OK, summary written");
}

// ============================================================================
// Round 2 runner: 2a -> 2b -> ... -> 2i.
// ============================================================================
export async function run(ctx: SmokeContext): Promise<void> {
  await runSubstep(ctx, "2a", "fake app.asar update fixture", fakeUpdate);
  await runSubstep(ctx, "2b", "launch the second shell", launchSecond);
  await runSubstep(ctx, "2c", "wait for the relaunch exit", waitRelaunchExit);
  await runSubstep(ctx, "2d", "wait for the updater log", waitUpdaterLog);
  await runSubstep(ctx, "2e", "verify the replaced archive and new process", verifyReplace);
  await runSubstep(ctx, "2f", "attach the relaunched shell", attachNewShell);
  await runSubstep(ctx, "2g", "wait for the entry page after the update", waitPageAfterUpdate);
  await runSubstep(ctx, "2h", "post-relaunch assertions", postRelaunchAssertions);
  await runSubstep(ctx, "2i", "cleanup", cleanup);
}
