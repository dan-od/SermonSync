// @vitest-environment jsdom
import { act, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const {
  applyNativeAppMenu,
  closeProjectorOutput,
  openProjectorOutput,
  platform,
  selectedDisplay,
  windowApi,
} = vi.hoisted(() => ({
  applyNativeAppMenu: vi.fn(async () => true),
  closeProjectorOutput: vi.fn(async () => undefined),
  openProjectorOutput: vi.fn(async () => undefined),
  selectedDisplay: vi.fn(() => ({ id: "display-1" })),
  platform: { mac: true },
  windowApi: {
    minimize: vi.fn(async () => undefined),
    toggleMaximize: vi.fn(async () => undefined),
    isFullscreen: vi.fn(async () => false),
    setFullscreen: vi.fn(async () => undefined),
  },
}));

vi.mock("../../lib/nativeAppMenu", () => ({ applyNativeAppMenu, canUseNativeMenu: () => true }));
vi.mock("../../lib/projectorOutput", () => ({ closeProjectorOutput, openProjectorOutput, selectedDisplay }));
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => windowApi }));
vi.mock("../../lib/platform", () => ({
  isMacOS: () => platform.mac,
  MAC_TRAFFIC_LIGHT_INSET: 76,
  USE_NATIVE_WINDOW_CONTROLS: true,
}));

import { appMenuActionIds, type AppMenuActionId } from "../../lib/appMenu";
import { useAppMenu, type AppMenuBinding, type AppMenuHandlers } from "../useAppMenu";
import { useConfigStore, useProjectorStore, useSessionStore } from "../../stores";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let binding: AppMenuBinding;
let handlers: AppMenuHandlers;
let container: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

function Probe() {
  const current = useAppMenu(handlers, true);
  useEffect(() => { binding = current; }, [current]);
  return null;
}

function mount() {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root.render(<Probe />); });
}

beforeEach(() => {
  vi.clearAllMocks();
  platform.mac = true;
  handlers = {
    openSummary: vi.fn(),
    openNotes: vi.fn(),
    openSettings: vi.fn(),
    openPresetDownloads: vi.fn(),
    setFeedOverride: vi.fn(),
  };
  useProjectorStore.setState({ overlayMode: "widescreen", feedOverride: "live", outputStatus: "closed" });
  useConfigStore.setState({ theme: "dark" });
  useSessionStore.setState({ status: "idle" });
  mount();
});

afterEach(() => {
  act(() => { root.unmount(); });
  container.remove();
});

/**
 * SS-091's rule is that every item either does something or is not in the
 * menu. This is the test that holds that line: dispatching each action the
 * built menu offers has to produce an observable effect somewhere.
 */
describe("every menu action does something", () => {
  it("leaves no action id unhandled", () => {
    const ids = appMenuActionIds(binding.sections);
    expect(ids.length).toBeGreaterThan(0);

    const unhandled: AppMenuActionId[] = [];
    for (const id of ids) {
      vi.clearAllMocks();
      // Count store writes rather than compare values: setting the overlay
      // mode that is already live is still the item doing its job.
      let storeWrites = 0;
      const count = () => { storeWrites += 1; };
      const unsubscribe = [
        useProjectorStore.subscribe(count),
        useConfigStore.subscribe(count),
        useSessionStore.subscribe(count),
      ];
      act(() => { binding.dispatch(id); });
      unsubscribe.forEach((off) => off());

      const calledSomething = [
        ...Object.values(handlers),
        ...Object.values(windowApi),
        openProjectorOutput,
        closeProjectorOutput,
      ].some((spy) => (spy as ReturnType<typeof vi.fn>).mock.calls.length > 0);

      if (!calledSomething && storeWrites === 0) unhandled.push(id);

      // Put the stores back so one action cannot mask the next.
      act(() => {
        useProjectorStore.setState({ overlayMode: "widescreen", outputStatus: "closed" });
        useConfigStore.setState({ theme: "dark" });
        useSessionStore.setState({ status: "idle" });
      });
    }

    expect(unhandled).toEqual([]);
  });
});

describe("individual actions", () => {
  it("starts a session, then ends it", () => {
    act(() => { binding.dispatch("session.toggle"); });
    expect(useSessionStore.getState().status).toBe("active");
    act(() => { binding.dispatch("session.toggle"); });
    expect(useSessionStore.getState().status).not.toBe("active");
  });

  it("opens the output window on the selected display", () => {
    act(() => { binding.dispatch("output.open"); });
    expect(openProjectorOutput).toHaveBeenCalledWith({ id: "display-1" });
  });

  it("sends the operator to the display settings when no display is selected", () => {
    selectedDisplay.mockReturnValueOnce(undefined as never);
    act(() => { binding.dispatch("output.open"); });
    expect(openProjectorOutput).not.toHaveBeenCalled();
    expect(handlers.openSettings).toHaveBeenCalledWith("display");
  });

  it("closes the output window", () => {
    act(() => { binding.dispatch("output.close"); });
    expect(closeProjectorOutput).toHaveBeenCalled();
  });

  it("opens Settings on the tab the item names", () => {
    act(() => { binding.dispatch("settings.logs"); });
    expect(handlers.openSettings).toHaveBeenCalledWith("logs");
    act(() => { binding.dispatch("settings.help"); });
    expect(handlers.openSettings).toHaveBeenCalledWith("help");
    act(() => { binding.dispatch("settings.open"); });
    expect(handlers.openSettings).toHaveBeenLastCalledWith();
  });

  it("opens the summary, the notes and the preset downloads", () => {
    act(() => { binding.dispatch("summary.open"); });
    act(() => { binding.dispatch("notes.open"); });
    act(() => { binding.dispatch("presets.open"); });
    expect(handlers.openSummary).toHaveBeenCalled();
    expect(handlers.openNotes).toHaveBeenCalled();
    expect(handlers.openPresetDownloads).toHaveBeenCalled();
  });

  it("sets the overlay mode and the feed override", () => {
    act(() => { binding.dispatch("layout.lower-third"); });
    expect(useProjectorStore.getState().overlayMode).toBe("lower-third");
    act(() => { binding.dispatch("feed.black"); });
    expect(handlers.setFeedOverride).toHaveBeenCalledWith("black");
  });

  it("toggles the theme both ways", () => {
    act(() => { binding.dispatch("view.theme.toggle"); });
    expect(useConfigStore.getState().theme).toBe("light");
    act(() => { binding.dispatch("view.theme.toggle"); });
    expect(useConfigStore.getState().theme).toBe("dark");
  });
});

describe("where the menu is drawn", () => {
  it("installs the native menu and hides the in-window strip on macOS", () => {
    expect(binding.showInWindowMenu).toBe(false);
    expect(applyNativeAppMenu).toHaveBeenCalled();
  });

  it("rebuilds the native menu when a label or a check mark changes", () => {
    const before = applyNativeAppMenu.mock.calls.length;
    act(() => { useProjectorStore.setState({ overlayMode: "split-screen" }); });
    expect(applyNativeAppMenu.mock.calls.length).toBeGreaterThan(before);
  });

  it("keeps the strip in the window and installs nothing native off macOS", () => {
    act(() => { root.unmount(); });
    container.remove();
    platform.mac = false;
    vi.clearAllMocks();
    mount();
    expect(binding.showInWindowMenu).toBe(true);
    expect(applyNativeAppMenu).not.toHaveBeenCalled();
  });
});
