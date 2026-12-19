// Entry point of the release smoke driver: run round 1 (1a..1k: normal
// startup, real entry page, graceful close) and then round 2 (2a..2i: fake
// app.asar update and relaunch) against one extracted release root. Each
// round is one TS file under steps/, the small steps live inside with banner
// comments.
//
// Usage (from the repository root):
//   node .github/scripts/smoke/main.ts --stage work/final-linux-x64/Alasio \
//     --work-dir work/smoke-linux-x64
//
// --work-dir defaults to <repo>/temp/smoke-<platform> (never the system temp
// directory); --diagnostics defaults to <work-dir>/diagnostics.

import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import {
  BACKEND_PORT,
  clearDir,
  closeShellConnections,
  detectPlatform,
  ensureDir,
  formatError,
  pickFreePort,
  runSubstep,
  terminateStageProcesses,
  writeSummary,
} from "./runtime.ts";
import type { SmokeContext } from "./runtime.ts";
import { run as runRound1 } from "./steps/round1.ts";
import { run as runRound2 } from "./steps/round2.ts";

function parseArgs(argv: string[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (!arg.startsWith("--")) continue;
    const separator = arg.indexOf("=");
    if (separator !== -1) {
      out[arg.slice(2, separator)] = arg.slice(separator + 1);
    } else {
      out[arg.slice(2)] = argv[index + 1] ?? "";
      index += 1;
    }
  }
  return out;
}

async function main(): Promise<void> {
  const args = parseArgs(process.argv.slice(2));
  const platform = detectPlatform();
  const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

  if (!args.stage) {
    console.error(
      "usage: node .github/scripts/smoke/main.ts --stage <release root> " +
        "[--work-dir <dir>] [--diagnostics <dir>] [--port <n>] [--backend-port <n>]",
    );
    process.exit(2);
  }
  const stage = path.resolve(args.stage);
  if (!fs.existsSync(stage)) {
    console.error(`stage directory is missing: ${stage}`);
    process.exit(2);
  }
  const workDir = path.resolve(args["work-dir"] ?? path.join(repoRoot, "temp", `smoke-${platform}`));
  const diagnosticsDir = path.resolve(args.diagnostics ?? path.join(workDir, "diagnostics"));
  ensureDir(workDir);
  ensureDir(diagnosticsDir);
  clearDir(diagnosticsDir);

  const logFile = path.join(diagnosticsDir, "smoke.log");
  fs.writeFileSync(logFile, "", "utf8");
  const log = (message: string): void => {
    const line = `[${new Date().toISOString()}] ${message}`;
    process.stdout.write(`${line}\n`);
    fs.appendFileSync(logFile, `${line}\n`, "utf8");
  };

  let requestedPort = 0;
  if (args.port !== undefined) {
    requestedPort = Number(args.port);
    if (!Number.isInteger(requestedPort) || requestedPort <= 0 || requestedPort > 65535) {
      console.error(`invalid --port: ${args.port}`);
      process.exit(2);
    }
  }
  const port = requestedPort || (await pickFreePort());

  let backendPort = BACKEND_PORT;
  if (args["backend-port"] !== undefined) {
    backendPort = Number(args["backend-port"]);
    if (!Number.isInteger(backendPort) || backendPort <= 0 || backendPort > 65535) {
      console.error(`invalid --backend-port: ${args["backend-port"]}`);
      process.exit(2);
    }
  }

  const ctx: SmokeContext = {
    stage,
    repoRoot,
    workDir,
    diagnosticsDir,
    platform,
    port,
    backendPort: backendPort,
    stepId: "init",
    stepTitle: "initializing",
    logFile,
    log,
    markStep: (id: string, title: string) => {
      ctx.stepId = id;
      ctx.stepTitle = title;
      log(`=== ${id} ${title}`);
    },
    snapshots: {},
  };

  log(`stage: ${stage}`);
  log(`platform: ${platform}; CDP port: ${port}; backend port: ${backendPort}; work dir: ${workDir}`);
  log(`diagnostics: ${diagnosticsDir}`);

  let failure: unknown = null;
  try {
    await runSubstep(ctx, "round1", "normal startup and graceful close", runRound1);
    await runSubstep(ctx, "round2", "fake app.asar update and relaunch", runRound2);
  } catch (error) {
    failure = error;
    log(`[${ctx.stepId}] FAILED: ${formatError(error)}`);
  }

  if (failure !== null) {
    // Write the diagnostics while the page and the processes still exist, then
    // clean up best effort so a failed run leaves nothing running.
    try {
      await writeSummary(ctx, failure);
    } catch (error) {
      log(`diagnostics note: ${formatError(error)}`);
    }
    closeShellConnections(ctx);
    for (const run of [ctx.first, ctx.second]) {
      try {
        run?.proc?.child.kill();
      } catch {
        // already gone
      }
    }
    try {
      await terminateStageProcesses(ctx);
    } catch (error) {
      log(`cleanup note: ${formatError(error)}`);
    }
    if (ctx.xvfb) {
      try {
        ctx.xvfb.kill();
      } catch {
        // already gone
      }
    }
    log(`SMOKE FAILED at ${ctx.stepId}; diagnostics: ${diagnosticsDir}`);
    process.exit(1);
  }

  log(`SMOKE OK; diagnostics: ${diagnosticsDir}`);
  process.exit(0);
}

main().catch((error) => {
  console.error(formatError(error));
  process.exit(1);
});
