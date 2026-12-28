// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { getSidecarSettingsMock, showOverlayLiveMock, getOverlayUrlsMock } = vi.hoisted(() => ({
  getSidecarSettingsMock: vi.fn(),
  showOverlayLiveMock: vi.fn(),
  getOverlayUrlsMock: vi.fn(),
}));

vi.mock("../../lib/sidecarClient", () => ({
  getSidecarSettings: getSidecarSettingsMock,
  getOverlayUrls: getOverlayUrlsMock,
  showOverlayLive: showOverlayLiveMock,
  clearOverlayLive: vi.fn(async () => ({})),
  putSidecarSetting: vi.fn(async () => ({})),
}));

const { resetOutputTargetConfiguration, useOutputTargets } = await import("../useOutputTargets");
const { OVERLAY_TARGET_ID, PROJECTOR_TARGET_ID, outputTargets } = await import("../../lib/outputTargets");
const { useProjectorStore } = await import("../../stores/projectorStore");

const SLIDE = {
  reference: { book: "John", chapter: 3, verse: 16 },
  text: "For God so loved the world",
  version: "NKJV",
};

const captured: { api: ReturnType<typeof useOutputTargets> | null } = { api: null };
const api = () => captured.api;
let root: Root;
let container: HTMLDivElement;

function Harness({ onApi }: { onApi: (value: ReturnType<typeof useOutputTargets>) => void }) {
  onApi(useOutputTargets());
  return null;
}

function keep(value: ReturnType<typeof useOutputTargets>) {
  captured.api = value;
}

async function mount() {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root.render(<Harness onApi={keep} />); });
  await act(async () => { await Promise.resolve(); });
}

beforeEach(() => {
  vi.clearAllMocks();
  resetOutputTargetConfiguration();
  getSidecarSettingsMock.mockResolvedValue({ settings: {} });
  getOverlayUrlsMock.mockResolvedValue({});
  showOverlayLiveMock.mockResolvedValue({});
  useProjectorStore.getState().reset();
  const projector = outputTargets.get(PROJECTOR_TARGET_ID);
  if (projector) projector.enabled = true;
  const overlay = outputTargets.get(OVERLAY_TARGET_ID);
  if (overlay) overlay.enabled = false;
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  container.remove();
  captured.api = null;
});

describe("the operator's send-live", () => {
  it("still puts the slide on the projector, unchanged", async () => {
    await mount();
    act(() => { api()?.sendLive(SLIDE, true); });
    const state = useProjectorStore.getState();
    expect(state.liveSlide).toEqual(SLIDE);
    expect(state.isLive).toBe(true);
    expect(state.feedOverride).toBe("live");
  });

  it("clears every target", async () => {
    await mount();
    act(() => { api()?.sendLive(SLIDE, true); });
    await act(async () => { api()?.clearOutputs(); });
    expect(useProjectorStore.getState().liveSlide).toBeNull();
  });

  it("also sends to a second enabled target", async () => {
    getSidecarSettingsMock.mockResolvedValue({
      settings: { "output.targets.overlay.enabled": true },
    });
    await mount();
    await act(async () => { api()?.sendLive(SLIDE, true); });
    expect(useProjectorStore.getState().liveSlide).toEqual(SLIDE);
    expect(showOverlayLiveMock).toHaveBeenCalledWith({
      reference: "John 3:16", text: "For God so loved the world", version: "NKJV", verse_end: null,
    });
  });

  it("keeps the projector working when the sidecar config cannot be read", async () => {
    getSidecarSettingsMock.mockRejectedValue(new Error("sidecar not up"));
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    await mount();
    act(() => { api()?.sendLive(SLIDE, true); });
    expect(useProjectorStore.getState().liveSlide).toEqual(SLIDE);
  });
});
