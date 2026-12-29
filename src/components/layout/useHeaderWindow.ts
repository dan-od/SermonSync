import { useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

/**
 * SS-091: drag and double-click-to-zoom for the app's own header strip.
 *
 * The OS draws minimize / maximize / close now, so this no longer offers them.
 * What it still has to do is make the strip behave like a title bar: on macOS
 * the Overlay title-bar style puts the webview under the traffic lights, so the
 * area beside them is ours to drag, and nothing drags it unless the app asks.
 */
export function useHeaderWindow() {
  const [isTauriWindow] = useState(() => typeof window !== "undefined" && "__TAURI_INTERNALS__" in window);

  const isDragSurface = (target: EventTarget | null) =>
    target instanceof HTMLElement && !target.closest("button, [data-no-drag='true']");

  const handleHeaderMouseDown = async (event: React.MouseEvent<HTMLElement>) => {
    if (!isTauriWindow || event.button !== 0 || !isDragSurface(event.target)) return;
    try {
      await getCurrentWindow().startDragging();
    } catch {
      // Ignore drag failures outside desktop runtime.
    }
  };

  const handleHeaderDoubleClick = async (event: React.MouseEvent<HTMLElement>) => {
    if (!isTauriWindow || !isDragSurface(event.target)) return;
    try {
      await getCurrentWindow().toggleMaximize();
    } catch {
      // Ignore window API failures outside desktop runtime.
    }
  };

  return { isTauriWindow, handleHeaderMouseDown, handleHeaderDoubleClick };
}
