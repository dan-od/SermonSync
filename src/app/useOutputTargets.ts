import { useCallback, useEffect } from "react";
import { outputTargets } from "../lib/outputTargets";
import type { ProjectorSlide } from "../types/state";

/**
 * SS-088: the operator's single way to put a verse on air.
 *
 * `sendLive` keeps the exact signature of the projector store's `sendLive`
 * action it replaced, so every call site is unchanged and the projector
 * behaves as before — the projector target writes the same store action
 * synchronously, inside the same click handler, because nothing in the
 * registry awaits before handing a target the verse. Other enabled targets
 * (the overlay page today) receive the same verse and are allowed to be slow
 * or broken without the room noticing.
 */
let configurationLoaded: Promise<void> | null = null;

/** Several hooks use this; the per-install configuration is read once. */
function loadConfigurationOnce(): Promise<void> {
  configurationLoaded ??= outputTargets.loadPersisted()
    .then(() => outputTargets.connectEnabled());
  return configurationLoaded;
}

/** Test-only: forget the memoised load so a suite can vary the stored config. */
export function resetOutputTargetConfiguration(): void {
  configurationLoaded = null;
}

export function useOutputTargets() {
  useEffect(() => { void loadConfigurationOnce(); }, []);

  const sendLive = useCallback((slide: ProjectorSlide, reveal = false): void => {
    void outputTargets.showSlide(slide, reveal);
  }, []);

  const clearOutputs = useCallback((): void => {
    void outputTargets.clear();
  }, []);

  return { sendLive, clearOutputs };
}
