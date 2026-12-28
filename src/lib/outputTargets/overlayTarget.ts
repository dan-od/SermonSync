import { clearOverlayLive, getOverlayUrls, showOverlayLive } from "../sidecarClient";
import type { OutputTarget, OutputTargetState, OutputVerse } from "./types";

export const OVERLAY_TARGET_ID = "overlay";

/**
 * SS-088: the sidecar's transparent overlay page (`GET /overlay`), for use as
 * a browser source in OBS, vMix, Resolume or anything that takes a URL.
 *
 * The page itself is driven by the sidecar over /ws/audio; this adapter only
 * pushes the live verse into the sidecar's state, which fans it out. The
 * browser source therefore keeps working when the operator window is busy or
 * reloading, and recovers its own state on reconnect.
 */
export class OverlayTarget implements OutputTarget {
  readonly id = OVERLAY_TARGET_ID;
  readonly name = "Browser source overlay";
  enabled = false;
  private connected = false;
  private lastError: string | null = null;
  private lastSentAt: number | null = null;

  async connect(): Promise<void> {
    try {
      await getOverlayUrls();
      this.connected = true;
      this.lastError = null;
    } catch (error) {
      this.connected = false;
      this.lastError = error instanceof Error ? error.message : String(error);
    }
  }

  async disconnect(): Promise<void> {
    this.connected = false;
  }

  status(): OutputTargetState {
    return {
      id: this.id,
      name: this.name,
      enabled: this.enabled,
      status: !this.enabled ? "disabled" : this.connected ? "connected" : "unreachable",
      lastError: this.lastError,
      lastSentAt: this.lastSentAt,
    };
  }

  async show(verse: OutputVerse): Promise<void> {
    await this.record(() => showOverlayLive({
      reference: verse.reference,
      text: verse.text,
      version: verse.version,
      verse_end: verse.verseEnd ?? null,
    }));
  }

  async clear(): Promise<void> {
    await this.record(() => clearOverlayLive());
  }

  /** Keep this target's own status honest, then let the registry log. */
  private async record(call: () => Promise<unknown>): Promise<void> {
    try {
      await call();
      this.connected = true;
      this.lastError = null;
      this.lastSentAt = Date.now();
    } catch (error) {
      this.connected = false;
      this.lastError = error instanceof Error ? error.message : String(error);
      throw error;
    }
  }
}
