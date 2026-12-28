import { beforeEach, describe, expect, it, vi } from "vitest";

import { useProjectorStore } from "../../../stores/projectorStore";
import type { ProjectorSlide } from "../../../types/state";
import { OutputTargetRegistry, enabledSettingKey, settingAsBool } from "../registry";
import { OverlayTarget } from "../overlayTarget";
import { ProjectorTarget } from "../projectorTarget";
import type { OutputTarget, OutputTargetState, OutputVerse } from "../types";
import { referenceLabel, slideFromVerse, verseFromSlide } from "../types";

const showOverlayLive = vi.fn();
const clearOverlayLive = vi.fn();
const getOverlayUrls = vi.fn();
const putSidecarSetting = vi.fn();
const getSidecarSettings = vi.fn();

vi.mock("../../sidecarClient", () => ({
  showOverlayLive: (...args: unknown[]) => showOverlayLive(...args),
  clearOverlayLive: (...args: unknown[]) => clearOverlayLive(...args),
  getOverlayUrls: (...args: unknown[]) => getOverlayUrls(...args),
  putSidecarSetting: (...args: unknown[]) => putSidecarSetting(...args),
  getSidecarSettings: (...args: unknown[]) => getSidecarSettings(...args),
}));

const SLIDE: ProjectorSlide = {
  reference: { book: "John", chapter: 3, verse: 16 },
  text: "For God so loved the world",
  version: "New King James Version",
};

const RANGE_SLIDE: ProjectorSlide = {
  reference: { book: "Luke", chapter: 6, verse: 13, verseEnd: 16 },
  text: "And when it was day",
  version: "NKJV",
};

/** A target that records what it was given, for fan-out assertions. */
class RecordingTarget implements OutputTarget {
  readonly name = "Recording";
  enabled = true;
  shown: OutputVerse[] = [];
  cleared = 0;
  readonly id: string;
  constructor(id: string) { this.id = id; }
  async connect() {}
  async disconnect() {}
  status(): OutputTargetState {
    return { id: this.id, name: this.name, enabled: this.enabled, status: this.enabled ? "connected" : "disabled", lastError: null, lastSentAt: null };
  }
  async show(verse: OutputVerse) { this.shown.push(verse); }
  async clear() { this.cleared += 1; }
}

class BrokenTarget implements OutputTarget {
  readonly id = "broken";
  readonly name = "Broken";
  enabled = true;
  async connect() { throw new Error("connect refused"); }
  async disconnect() {}
  status(): OutputTargetState {
    return { id: this.id, name: this.name, enabled: this.enabled, status: "unreachable", lastError: "connect refused", lastSentAt: null };
  }
  async show(): Promise<void> { throw new Error("target is unreachable"); }
  async clear(): Promise<void> { throw new Error("target is unreachable"); }
}

beforeEach(() => {
  vi.clearAllMocks();
  showOverlayLive.mockResolvedValue({ type: "output_state", live: null, revision: 1 });
  clearOverlayLive.mockResolvedValue({ type: "output_state", live: null, revision: 2 });
  getOverlayUrls.mockResolvedValue({ port: 8000, path: "/overlay", local_url: "http://127.0.0.1:8000/overlay", lan_address: null, lan_url: null, test_url: "http://127.0.0.1:8000/overlay?test=1" });
  putSidecarSetting.mockResolvedValue({ key: "", value: true });
  getSidecarSettings.mockResolvedValue({ settings: {} });
  useProjectorStore.getState().reset();
  vi.spyOn(console, "warn").mockImplementation(() => undefined);
});

describe("verse <-> slide", () => {
  it("labels a single verse and a range", () => {
    expect(referenceLabel(SLIDE)).toBe("John 3:16");
    expect(referenceLabel(RANGE_SLIDE)).toBe("Luke 6:13-16");
  });

  it("round-trips a slide through the four-field verse", () => {
    const verse = verseFromSlide(RANGE_SLIDE, true);
    expect(verse).toMatchObject({ reference: "Luke 6:13-16", text: "And when it was day", version: "NKJV", verseEnd: 16, reveal: true });
    expect(slideFromVerse(verse)).toBe(RANGE_SLIDE);
  });

  it("rebuilds a slide from a reference string when no slide travelled", () => {
    const slide = slideFromVerse({ reference: "Romans 8:28", text: "And we know", version: "NKJV" });
    expect(slide.reference).toEqual({ book: "Romans", chapter: 8, verse: 28, verseEnd: null });
    const ranged = slideFromVerse({ reference: "Luke 6:13-16", text: "x", version: "NKJV" });
    expect(ranged.reference).toMatchObject({ book: "Luke", chapter: 6, verse: 13, verseEnd: 16 });
    // An unparseable reference keeps its whole text rather than losing it.
    expect(slideFromVerse({ reference: "Amazing Grace", text: "x", version: "SONG" }).reference.book).toBe("Amazing Grace");
  });
});

describe("the projector target behaves exactly as the direct store call did", () => {
  it("writes the same live state a direct sendLive wrote", async () => {
    const direct = useProjectorStore.getState();
    direct.sendLive(SLIDE, true);
    const expected = {
      liveSlide: useProjectorStore.getState().liveSlide,
      currentSlide: useProjectorStore.getState().currentSlide,
      isLive: useProjectorStore.getState().isLive,
      feedOverride: useProjectorStore.getState().feedOverride,
      livePlayback: useProjectorStore.getState().livePlayback,
    };

    useProjectorStore.getState().reset();
    await new ProjectorTarget().show(verseFromSlide(SLIDE, true));

    const after = useProjectorStore.getState();
    expect(after.liveSlide).toEqual(expected.liveSlide);
    expect(after.currentSlide).toEqual(expected.currentSlide);
    expect(after.isLive).toBe(expected.isLive);
    expect(after.feedOverride).toBe(expected.feedOverride);
    expect(after.livePlayback).toEqual(expected.livePlayback);
  });

  it("passes the operator's exact slide through, edits included", async () => {
    const edited: ProjectorSlide = { ...SLIDE, text: "an operator's corrected wording" };
    await new ProjectorTarget().show(verseFromSlide(edited, true));
    expect(useProjectorStore.getState().liveSlide).toBe(edited);
  });

  it("honours reveal exactly as sendLive does", async () => {
    useProjectorStore.getState().setFeedOverride("black");
    await new ProjectorTarget().show(verseFromSlide(SLIDE, false));
    expect(useProjectorStore.getState().feedOverride).toBe("black");

    await new ProjectorTarget().show(verseFromSlide(SLIDE, true));
    expect(useProjectorStore.getState().feedOverride).toBe("live");
  });

  it("writes the store synchronously, inside the caller's click handler", () => {
    // The whole no-behaviour-change claim rests on this: the registry must not
    // await before a target is handed the verse, or an operator's click would
    // apply a microtask later than it used to.
    const registry = new OutputTargetRegistry();
    registry.register(new ProjectorTarget());
    void registry.showSlide(SLIDE, true);
    expect(useProjectorStore.getState().liveSlide).toEqual(SLIDE);
  });

  it("clears the screen", async () => {
    useProjectorStore.getState().sendLive(SLIDE, true);
    await new ProjectorTarget().clear();
    const state = useProjectorStore.getState();
    expect(state.liveSlide).toBeNull();
    expect(state.isLive).toBe(false);
  });

  it("reports unreachable only when the output window itself failed", () => {
    const target = new ProjectorTarget();
    useProjectorStore.getState().setOutputStatus("closed");
    expect(target.status().status).toBe("connected");
    useProjectorStore.getState().setOutputStatus("error");
    expect(target.status()).toMatchObject({ status: "unreachable" });
    expect(target.status().lastError).toBeTruthy();
    target.enabled = false;
    expect(target.status().status).toBe("disabled");
  });
});

describe("the overlay target", () => {
  it("sends the four fields the page needs", async () => {
    const target = new OverlayTarget();
    await target.show(verseFromSlide(RANGE_SLIDE, true));
    expect(showOverlayLive).toHaveBeenCalledWith({
      reference: "Luke 6:13-16", text: "And when it was day", version: "NKJV", verse_end: 16,
    });
  });

  it("clears", async () => {
    await new OverlayTarget().clear();
    expect(clearOverlayLive).toHaveBeenCalledOnce();
  });

  it("goes unreachable with the reason when the sidecar refuses", async () => {
    showOverlayLive.mockRejectedValue(new Error("Sidecar request failed (500)"));
    const target = new OverlayTarget();
    target.enabled = true;
    await expect(target.show(verseFromSlide(SLIDE))).rejects.toThrow("500");
    expect(target.status()).toMatchObject({ status: "unreachable", lastError: "Sidecar request failed (500)" });
  });
});

describe("the registry fans out", () => {
  it("gives several enabled targets the same verse", async () => {
    const registry = new OutputTargetRegistry();
    const a = new RecordingTarget("a");
    const b = new RecordingTarget("b");
    registry.register(a);
    registry.register(b);

    await registry.showSlide(SLIDE, true);

    expect(a.shown).toHaveLength(1);
    expect(b.shown).toHaveLength(1);
    expect(a.shown[0]).toBe(b.shown[0]);
    expect(a.shown[0].reference).toBe("John 3:16");

    await registry.clear();
    expect(a.cleared).toBe(1);
    expect(b.cleared).toBe(1);
  });

  it("skips a disabled target", async () => {
    const registry = new OutputTargetRegistry();
    const enabled = new RecordingTarget("on");
    const disabled = new RecordingTarget("off");
    disabled.enabled = false;
    registry.register(enabled);
    registry.register(disabled);

    await registry.showSlide(SLIDE);
    expect(enabled.shown).toHaveLength(1);
    expect(disabled.shown).toHaveLength(0);
  });

  it("lets one unreachable target fail without touching the others", async () => {
    const registry = new OutputTargetRegistry();
    const broken = new BrokenTarget();
    const projector = new ProjectorTarget();
    const other = new RecordingTarget("other");
    registry.register(broken);
    registry.register(projector);
    registry.register(other);

    // Resolves rather than rejecting: a failing target must never block the UI.
    await expect(registry.showSlide(SLIDE, true)).resolves.toBeUndefined();

    expect(useProjectorStore.getState().liveSlide).toEqual(SLIDE);
    expect(other.shown).toHaveLength(1);
    expect(registry.states().find((state) => state.id === "broken")).toMatchObject({
      status: "unreachable", lastError: "connect refused",
    });
    expect(registry.states().find((state) => state.id === "projector")?.status).toBe("connected");

    await expect(registry.clear()).resolves.toBeUndefined();
    expect(other.cleared).toBe(1);
  });

  it("survives a target whose status() throws", () => {
    const registry = new OutputTargetRegistry();
    const rogue = new RecordingTarget("rogue");
    rogue.status = () => { throw new Error("status blew up"); };
    registry.register(rogue);
    expect(registry.states()[0]).toMatchObject({ status: "unreachable", lastError: "status blew up" });
  });

  it("can address a subset, the seam per-target live state would use", async () => {
    const registry = new OutputTargetRegistry();
    const a = new RecordingTarget("a");
    const b = new RecordingTarget("b");
    registry.register(a);
    registry.register(b);

    await registry.showSlide(SLIDE, false, { targets: ["b"] });
    expect(a.shown).toHaveLength(0);
    expect(b.shown).toHaveLength(1);
  });

  it("notifies status subscribers and tolerates a broken one", async () => {
    const registry = new OutputTargetRegistry();
    registry.register(new RecordingTarget("a"));
    const seen = vi.fn();
    registry.subscribe(() => { throw new Error("subscriber blew up"); });
    const unsubscribe = registry.subscribe(seen);

    await registry.showSlide(SLIDE);
    expect(seen).toHaveBeenCalled();

    unsubscribe();
    seen.mockClear();
    await registry.clear();
    expect(seen).not.toHaveBeenCalled();
  });
});

describe("per-install configuration", () => {
  it("persists an enabled flag under the output namespace", async () => {
    const registry = new OutputTargetRegistry();
    registry.register(new OverlayTarget());

    await registry.setEnabled("overlay", true);
    expect(putSidecarSetting).toHaveBeenCalledWith("output.targets.overlay.enabled", true);
    expect(registry.get("overlay")?.enabled).toBe(true);
    expect(getOverlayUrls).toHaveBeenCalled();

    await registry.setEnabled("overlay", false);
    expect(putSidecarSetting).toHaveBeenLastCalledWith("output.targets.overlay.enabled", false);
  });

  it("stays enabled in memory when the store write fails", async () => {
    putSidecarSetting.mockRejectedValue(new Error("db is locked"));
    const registry = new OutputTargetRegistry();
    registry.register(new RecordingTarget("a"));
    await expect(registry.setEnabled("a", false)).resolves.toBeUndefined();
    expect(registry.get("a")?.enabled).toBe(false);
  });

  it("restores the stored flags, coercing them the way the sidecar does", async () => {
    getSidecarSettings.mockResolvedValue({
      settings: { [enabledSettingKey("projector")]: "off", [enabledSettingKey("overlay")]: 1 },
    });
    const registry = new OutputTargetRegistry();
    registry.register(new ProjectorTarget());
    registry.register(new OverlayTarget());

    await registry.loadPersisted();
    expect(registry.get("projector")?.enabled).toBe(false);
    expect(registry.get("overlay")?.enabled).toBe(true);
  });

  it("keeps the safe defaults when the store cannot be read", async () => {
    getSidecarSettings.mockRejectedValue(new Error("sidecar not up"));
    const registry = new OutputTargetRegistry();
    registry.register(new ProjectorTarget());
    registry.register(new OverlayTarget());

    await expect(registry.loadPersisted()).resolves.toBeUndefined();
    expect(registry.get("projector")?.enabled).toBe(true);
    expect(registry.get("overlay")?.enabled).toBe(false);
  });

  it("reads a flag the way the sidecar's setting_as_bool does", () => {
    expect(["", "0", "false", "off", "no"].map(settingAsBool)).toEqual([false, false, false, false, false]);
    expect(["true", "1", "on"].map(settingAsBool)).toEqual([true, true, true]);
    expect(settingAsBool(undefined)).toBe(false);
  });

  it("only connects targets that are enabled", async () => {
    const registry = new OutputTargetRegistry();
    const overlay = new OverlayTarget();
    registry.register(overlay);
    await registry.connectEnabled();
    expect(getOverlayUrls).not.toHaveBeenCalled();

    overlay.enabled = true;
    await registry.connectEnabled();
    expect(getOverlayUrls).toHaveBeenCalledOnce();
  });
});
