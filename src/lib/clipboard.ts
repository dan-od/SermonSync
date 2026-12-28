/**
 * SS-088: copying the overlay URL is the first copy button that has to work —
 * a church types it into OBS on another machine, and a silent failure there
 * looks like the overlay is broken. Resolves false rather than throwing so a
 * caller can show "copy failed" instead of nothing.
 */
export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through: a webview can refuse the async API without a user gesture.
  }
  try {
    const field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.appendChild(field);
    field.select();
    const copied = document.execCommand("copy");
    document.body.removeChild(field);
    return copied;
  } catch {
    return false;
  }
}
