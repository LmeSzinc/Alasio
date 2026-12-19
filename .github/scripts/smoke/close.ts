// Reusable graceful-close path of the smoke driver: click the title-bar close
// button on the webapp renderer (not the iframe), wait for the confirmation
// dialog, click Confirm and wait for the Electron process to exit.

import { evaluateValue, waitForDom } from "./runtime.ts";
import type { ShellRun, SmokeContext } from "./runtime.ts";

const CLOSE_TITLE_PATTERN = /^(Close|关闭|閉じる|關閉|Cerrar)$/i;

// 1i: click the close button on the title bar and wait for the dialog.
export async function clickWindowClose(
  ctx: SmokeContext,
  run: ShellRun,
): Promise<{ clickedTitle: string; titles: string[]; dialog: any }> {
  const conn = run.browser!;
  const target = { sessionId: run.pageSessionId! };
  const expression = `(() => {
    const pattern = ${CLOSE_TITLE_PATTERN};
    const buttons = Array.from(document.querySelectorAll("button[title]"));
    const titles = buttons.map(function (b) { return (b.getAttribute("title") || "").trim(); });
    const close = buttons.find(function (b) { return pattern.test((b.getAttribute("title") || "").trim()); });
    if (!close) throw new Error("window close button not found; titles=" + JSON.stringify(titles));
    close.click();
    return { clickedTitle: (close.getAttribute("title") || "").trim(), titles: titles };
  })()`;
  const clicked = await evaluateValue<{ clickedTitle: string; titles: string[] }>(conn, target, expression, {
    timeoutMs: 15000,
    label: "click the title-bar close button",
  });
  ctx.log(`[${run.tag}] clicked title-bar close button title=${JSON.stringify(clicked.clickedTitle)}`);

  const dialogCheck = `
    const content = document.querySelector("[data-slot='dialog-content']");
    if (!content) return null;
    const titleEl = content.querySelector("[data-slot='dialog-title']");
    const buttons = Array.from(content.querySelectorAll("button"));
    const labels = buttons.map(function (b) { return (b.textContent || "").trim(); });
    const title = titleEl ? (titleEl.textContent || "").trim() : "";
    const confirm = buttons.find(function (b) { return (b.getAttribute("class") || "").indexOf("bg-destructive") !== -1; }) ||
      buttons.find(function (b) { return /^(Confirm|确认|確認|Confirmar)$/i.test((b.textContent || "").trim()); });
    if (!title && !confirm) return null;
    return {
      title: title,
      buttons: labels,
      hasConfirm: !!confirm,
      confirmLabel: confirm ? (confirm.textContent || "").trim() : "",
    };
  `;
  const dialog = await waitForDom<any>(conn, target, dialogCheck, {
    timeoutMs: 30000,
    label: "close confirmation dialog",
  });
  ctx.log(`[${run.tag}] close dialog shown: ${JSON.stringify(dialog)}`);
  return { ...clicked, dialog };
}

// 1j: click Confirm in the close dialog and wait for the Electron process to
// exit with code 0. quitApp() waits for the backend supervisor to exit before
// app.quit(), so the exit event is the cause-and-effect guarantee that the
// whole chain is gone.
export async function confirmCloseAndWaitExit(ctx: SmokeContext, run: ShellRun): Promise<{ code: number | null }> {
  const conn = run.browser!;
  const target = { sessionId: run.pageSessionId! };
  const expression = `(() => {
    const content = document.querySelector("[data-slot='dialog-content']");
    if (!content) throw new Error("close confirmation dialog is not open");
    const buttons = Array.from(content.querySelectorAll("button"));
    const confirm = buttons.find(function (b) { return (b.getAttribute("class") || "").indexOf("bg-destructive") !== -1; }) ||
      buttons.find(function (b) { return /^(Confirm|确认|確認|Confirmar)$/i.test((b.textContent || "").trim()); });
    if (!confirm) throw new Error("confirm button not found; buttons=" + JSON.stringify(buttons.map(function (b) { return (b.textContent || "").trim(); })));
    confirm.click();
    return { clicked: (confirm.textContent || "").trim() };
  })()`;
  const clicked = await evaluateValue<{ clicked: string }>(conn, target, expression, {
    timeoutMs: 15000,
    label: "click the close confirmation button",
  });
  ctx.log(`[${run.tag}] clicked close dialog button ${JSON.stringify(clicked.clicked)}`);
  const info = await run.proc.waitExit(30000, "Electron exit after the graceful close");
  if (info.code !== 0) {
    throw new Error(
      `Electron exited with code ${info.code} (signal ${info.signal}) after the graceful close\n` +
        `stderr:\n${run.proc.stderr.text().slice(-4000)}`,
    );
  }
  ctx.log(`[${run.tag}] Electron exited with code 0 (pid ${run.proc.pid})`);
  return { code: info.code };
}
