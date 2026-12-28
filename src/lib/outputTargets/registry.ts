import { getSidecarSettings, putSidecarSetting } from "../sidecarClient";
import type { ProjectorSlide } from "../../types/state";
import { OverlayTarget } from "./overlayTarget";
import { ProjectorTarget } from "./projectorTarget";
import type { OutputTarget, OutputTargetState, OutputVerse } from "./types";
import { verseFromSlide } from "./types";

/** Mirrors the sidecar's `setting_as_bool`, so both halves read a flag alike. */
export function settingAsBool(value: unknown): boolean {
  if (typeof value === "string") {
    return !["", "0", "false", "off", "no"].includes(value.trim().toLowerCase());
  }
  return Boolean(value);
}

/** Where a target's enabled flag is persisted (same store as `matching.*`). */
export function enabledSettingKey(id: string): string {
  return `output.targets.${id}.enabled`;
}

export interface ShowOptions {
  /**
   * Restrict this send to named targets. Unused today — the shipped model is
   * one global live state mirrored to every enabled target — but it is the
   * seam per-target live state would come through, so it exists from the
   * start rather than being retrofitted.
   */
  targets?: string[];
}

/**
 * SS-088: the fan-out. Several targets can be enabled at once and all receive
 * the same show/clear.
 *
 * The central promise here is isolation: one target that is unreachable must
 * never block another and must never block the operator UI. Every call is
 * caught per target, so `show` resolves even when every target failed, and
 * nothing it does can reject. That follows the codebase's standing posture —
 * a component degrades rather than raises, because a broken link to a
 * streaming PC must not stop a verse reaching the room.
 */
export class OutputTargetRegistry {
  private targets = new Map<string, OutputTarget>();
  private listeners = new Set<() => void>();

  register(target: OutputTarget): void {
    this.targets.set(target.id, target);
    this.notify();
  }

  get(id: string): OutputTarget | undefined {
    return this.targets.get(id);
  }

  list(): OutputTarget[] {
    return [...this.targets.values()];
  }

  states(): OutputTargetState[] {
    return this.list().map((target) => {
      try {
        return target.status();
      } catch (error) {
        return {
          id: target.id,
          name: target.name,
          enabled: target.enabled,
          status: "unreachable" as const,
          lastError: error instanceof Error ? error.message : String(error),
          lastSentAt: null,
        };
      }
    });
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }

  private notify(): void {
    this.listeners.forEach((listener) => {
      try {
        listener();
      } catch {
        // A status subscriber must not be able to break a send.
      }
    });
  }

  async setEnabled(id: string, enabled: boolean): Promise<void> {
    const target = this.targets.get(id);
    if (!target) return;
    target.enabled = enabled;
    await this.guard(target, enabled ? "connect" : "disconnect", () => (
      enabled ? target.connect() : target.disconnect()
    ));
    await this.guard(target, "persist", async () => {
      await putSidecarSetting(enabledSettingKey(id), enabled);
    });
    this.notify();
  }

  /**
   * Restore the per-install target configuration. A store that cannot be read
   * leaves the built-in defaults in place (projector on, overlay off), which
   * is the safe direction: the room keeps its verse.
   */
  async loadPersisted(): Promise<void> {
    let settings: Record<string, unknown>;
    try {
      settings = (await getSidecarSettings()).settings ?? {};
    } catch (error) {
      console.warn("[output] could not read target settings", error);
      return;
    }
    for (const target of this.list()) {
      const stored = settings[enabledSettingKey(target.id)];
      if (stored !== undefined) target.enabled = settingAsBool(stored);
    }
    this.notify();
  }

  /** Connect every enabled target. Called once when the operator shell mounts. */
  async connectEnabled(): Promise<void> {
    await Promise.allSettled(this.list()
      .filter((target) => target.enabled)
      .map((target) => this.guard(target, "connect", () => target.connect())));
    this.notify();
  }

  async show(verse: OutputVerse, options: ShowOptions = {}): Promise<void> {
    await this.fanOut(options, (target) => target.show(verse), "show");
  }

  async clear(options: ShowOptions = {}): Promise<void> {
    await this.fanOut(options, (target) => target.clear(), "clear");
  }

  /** Convenience for the operator UI, whose unit of work is a slide. */
  async showSlide(slide: ProjectorSlide, reveal = false, options: ShowOptions = {}): Promise<void> {
    await this.show(verseFromSlide(slide, reveal), options);
  }

  private async fanOut(
    options: ShowOptions,
    call: (target: OutputTarget) => Promise<void>,
    action: string,
  ): Promise<void> {
    const selected = this.list().filter((target) => (
      target.enabled && (!options.targets || options.targets.includes(target.id))
    ));
    await Promise.allSettled(selected.map((target) => this.guard(target, action, () => call(target))));
    this.notify();
  }

  private async guard(
    target: OutputTarget,
    action: string,
    call: () => Promise<void>,
  ): Promise<void> {
    try {
      await call();
    } catch (error) {
      // Logged, not thrown: the operator learns about it from the target's
      // status, and the other targets have already had their turn.
      console.warn(`[output] ${target.id} ${action} failed`, error);
    }
  }
}

export const outputTargets = new OutputTargetRegistry();

let registered = false;

/** Install the shipped targets once. Idempotent — tests call it per suite. */
export function registerDefaultTargets(registry: OutputTargetRegistry = outputTargets): void {
  if (registry === outputTargets && registered) return;
  registry.register(new ProjectorTarget());
  registry.register(new OverlayTarget());
  if (registry === outputTargets) registered = true;
}

registerDefaultTargets();
