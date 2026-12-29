/**
 * SS-091: Tauri accelerator syntax as a Windows or Linux operator reads it.
 * macOS never needs this — the system menu bar renders accelerators itself.
 */
export function formatAccelerator(accelerator: string): string {
  return accelerator.replace(/CmdOrCtrl/g, "Ctrl");
}

export function formatElapsed(seconds: number) {
  const safeSeconds = Math.max(0, Math.floor(seconds));
  const hh = String(Math.floor(safeSeconds / 3600)).padStart(2, "0");
  const mm = String(Math.floor((safeSeconds % 3600) / 60)).padStart(2, "0");
  const ss = String(safeSeconds % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}
