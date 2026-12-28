import { useProjectorStore } from "../../stores/projectorStore";
import type { OutputTarget, OutputTargetState, OutputTargetStatus, OutputVerse } from "./types";
import { slideFromVerse } from "./types";

export const PROJECTOR_TARGET_ID = "projector";

/**
 * SS-088: the projector window as an output target.
 *
 * Deliberately thin. `show`/`clear` write the same two store actions the
 * operator's buttons wrote before this refactor, and the snapshot → channel →
 * output-webview machinery in `projectorOutput.ts` is untouched — it already
 * watches the store (`useProjectorOutputBridge`) and carries its own ready/ack
 * and retry contract. Moving any of that in here would have changed delivery
 * timing, and this target is the one place in the ticket where a visible
 * change is a bug rather than a feature.
 */
export class ProjectorTarget implements OutputTarget {
  readonly id = PROJECTOR_TARGET_ID;
  readonly name = "Projector window";
  enabled = true;
  private lastSentAt: number | null = null;

  async connect(): Promise<void> {
    // The projector window is opened from Display & Middleware, not from here:
    // choosing a display is an operator decision with its own UI, and a target
    // that opened a window as a side effect of being enabled would move a
    // service's output onto a screen nobody asked for.
  }

  async disconnect(): Promise<void> {
    // Same reasoning: closing the output window stays an explicit action.
  }

  status(): OutputTargetState {
    const outputStatus = useProjectorStore.getState().outputStatus;
    let status: OutputTargetStatus = "disabled";
    if (this.enabled) {
      if (outputStatus === "connected" || outputStatus === "ready") status = "connected";
      else if (outputStatus === "error" || outputStatus === "disconnected") status = "unreachable";
      // "closed" is not a fault: the operator simply has not opened the output.
      else status = "connected";
    }
    return {
      id: this.id,
      name: this.name,
      enabled: this.enabled,
      status,
      lastError: outputStatus === "error" ? "Projector output window could not be placed" : null,
      lastSentAt: this.lastSentAt,
    };
  }

  async show(verse: OutputVerse): Promise<void> {
    useProjectorStore.getState().sendLive(slideFromVerse(verse), verse.reveal ?? false);
    this.lastSentAt = Date.now();
  }

  async clear(): Promise<void> {
    useProjectorStore.getState().clearScreen();
    this.lastSentAt = Date.now();
  }
}
