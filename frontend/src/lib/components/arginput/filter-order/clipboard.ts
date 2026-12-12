/**
 * Clipboard access of the import / export page
 *
 * The async clipboard API is the primary path, but it is not always available:
 * a plain http origin (a backend reached over the lan) is not a secure context,
 * and an iframe needs the `clipboard-read` / `clipboard-write` permission policy
 * to use it at all. Writing therefore falls back to the deprecated but still
 * supported `document.execCommand("copy")`, and reading has no fallback at all:
 * a browser never lets a script read the clipboard without the async API, so the
 * caller asks the user to press Ctrl+V instead.
 */

/**
 * Copy a text to the clipboard, with a fallback for insecure contexts.
 *
 * @param text The text to copy
 * @returns True when the text was copied
 */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // No async clipboard (insecure context, no permission): use the legacy path
  }
  let area: HTMLTextAreaElement | null = null;
  try {
    area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    // Off screen instead of display: none, a hidden element can not be selected
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    area?.remove();
  }
}

/**
 * Read the clipboard text.
 *
 * The async clipboard API is the only way to read: it is absent in an insecure
 * context and may be refused by the permission policy of the frame, so a null
 * result means "ask the user to paste by hand".
 *
 * @returns The text, or null when the clipboard can not be read
 */
export async function readText(): Promise<string | null> {
  try {
    return await navigator.clipboard.readText();
  } catch {
    return null;
  }
}
