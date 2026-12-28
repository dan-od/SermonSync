// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { getOverlayUrlsMock, putSidecarSettingMock, copyMock } = vi.hoisted(() => ({
  getOverlayUrlsMock: vi.fn(),
  putSidecarSettingMock: vi.fn(),
  copyMock: vi.fn(),
}));

vi.mock("../../lib/sidecarClient", () => ({
  getOverlayUrls: getOverlayUrlsMock,
  putSidecarSetting: putSidecarSettingMock,
  getSidecarSettings: vi.fn(async () => ({ settings: {} })),
  showOverlayLive: vi.fn(async () => ({})),
  clearOverlayLive: vi.fn(async () => ({})),
}));

vi.mock("../../lib/clipboard", () => ({ copyToClipboard: copyMock }));

const { OverlayOutputCard } = await import("../Settings/tabs/OverlayOutputCard");
const { OVERLAY_TARGET_ID, outputTargets } = await import("../../lib/outputTargets");

const URLS = {
  port: 8000,
  path: "/overlay",
  local_url: "http://127.0.0.1:8000/overlay",
  lan_address: "192.168.1.24",
  lan_url: "http://192.168.1.24:8000/overlay",
  lan_reachable: false,
  test_url: "http://127.0.0.1:8000/overlay?test=1",
};

let container: HTMLDivElement;
let root: Root;

async function render() {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root.render(<OverlayOutputCard />); });
  await act(async () => { await Promise.resolve(); });
}

function button(label: string): HTMLButtonElement {
  const match = [...container.querySelectorAll("button")]
    .find((element) => element.textContent?.trim() === label);
  if (!match) throw new Error(`no "${label}" button`);
  return match as HTMLButtonElement;
}

beforeEach(() => {
  vi.clearAllMocks();
  getOverlayUrlsMock.mockResolvedValue(URLS);
  putSidecarSettingMock.mockResolvedValue({ key: "", value: true });
  copyMock.mockResolvedValue(true);
  const overlay = outputTargets.get(OVERLAY_TARGET_ID);
  if (overlay) overlay.enabled = false;
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  container.remove();
});

describe("the overlay card in Settings", () => {
  it("shows the loopback URL, the LAN URL and the test pattern", async () => {
    await render();
    const text = container.textContent ?? "";
    expect(text).toContain("http://127.0.0.1:8000/overlay");
    expect(text).toContain("http://192.168.1.24:8000/overlay");
    expect(text).toContain("http://127.0.0.1:8000/overlay?test=1");
    // Every documented query-string option is on screen, since there is no
    // settings UI for them.
    expect(text).toContain("?size=44");
    expect(text).toContain("?align=bottom|centre|top");
    expect(text).toContain("?maxwidth=80");
    expect(text).toContain("?theme=light|dark");
    expect(text).toContain("?ref=on|off");
    expect(text).toContain("?version=on|off");
  });

  it("warns that the network URL cannot answer while the sidecar is loopback-only", async () => {
    await render();
    expect(container.textContent).toContain("listens on this computer only");
  });

  it("drops the warning once the sidecar is reachable off the machine", async () => {
    getOverlayUrlsMock.mockResolvedValue({ ...URLS, lan_reachable: true });
    await render();
    expect(container.textContent).not.toContain("listens on this computer only");
  });

  it("says so when the machine has no LAN address, rather than showing nothing", async () => {
    getOverlayUrlsMock.mockResolvedValue({ ...URLS, lan_address: null, lan_url: null });
    await render();
    expect(container.textContent).toContain("no address on the local network");
  });

  it("copies a URL and confirms it", async () => {
    await render();
    await act(async () => { button("Copy").click(); });
    expect(copyMock).toHaveBeenCalledWith("http://127.0.0.1:8000/overlay");
    expect(container.textContent).toContain("Copied");
  });

  it("tells the operator when the copy failed instead of pretending it worked", async () => {
    copyMock.mockResolvedValue(false);
    await render();
    await act(async () => { button("Copy").click(); });
    expect(container.textContent).toContain("copy it by hand");
  });

  it("enables the target and persists the flag", async () => {
    await render();
    await act(async () => { button("Copy").click(); });   // unrelated click
    const toggle = container.querySelector("input[type=checkbox], button[role=switch]");
    expect(toggle).not.toBeNull();
    await act(async () => { (toggle as HTMLElement).click(); });
    expect(outputTargets.get(OVERLAY_TARGET_ID)?.enabled).toBe(true);
    expect(putSidecarSettingMock).toHaveBeenCalledWith("output.targets.overlay.enabled", true);
  });

  it("surfaces a sidecar that is not answering", async () => {
    getOverlayUrlsMock.mockRejectedValue(new Error("Sidecar request failed (500)"));
    await render();
    expect(container.textContent).toContain("Sidecar request failed (500)");
  });
});
