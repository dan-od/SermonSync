/**
 * Lightweight OS detection in the webview (no Tauri plugin required).
 *
 * The app now uses NATIVE window decorations per-OS (tauri.conf
 * `decorations: true` + macOS `titleBarStyle: "Overlay"`), so the operating
 * system draws the min/max/close controls — the app must not draw its own.
 */
function agentString(): string {
  if (typeof navigator === "undefined") return "";
  const nav = navigator as Navigator & { platform?: string; userAgentData?: { platform?: string } };
  return `${nav.userAgent ?? ""} ${nav.platform ?? ""} ${nav.userAgentData?.platform ?? ""}`;
}

export function isMacOS(): boolean {
  return /Mac|iPhone|iPad/i.test(agentString());
}

/**
 * SS-091: every platform now uses native decorations, so the OS draws
 * minimize / maximize / close and the app draws none of its own.
 *
 * On macOS that means the real traffic lights, in the standard top-left
 * position, with the system's own spacing, hover and disabled states — and a
 * green button that enters full screen rather than the custom button's
 * `toggleMaximize`. On Windows it means the real caption buttons, which is
 * what makes Snap Layouts work: a DOM button cannot answer `WM_NCHITTEST`
 * with `HTMAXBUTTON`, so a custom maximize button can never show the Windows 11
 * layout flyout. On Linux it means not fighting the desktop environment.
 */
export const USE_NATIVE_WINDOW_CONTROLS = true;

/**
 * On macOS the traffic lights are overlaid at the top-left (Overlay title-bar
 * style). Inset the custom bar's left content so it clears them.
 */
export const MAC_TRAFFIC_LIGHT_INSET = 76;
