/**
 * SS-091: turns the shared menu definition into live behaviour.
 *
 * Every action id maps onto something the operator console already does. The
 * menu invents no behaviour of its own: where there was no existing action the
 * item is simply not in `appMenu.ts`.
 *
 * On macOS this installs the real system menu bar and the in-window strip is
 * hidden; on Windows and Linux nothing native is installed and `sections` feeds
 * the in-window strip instead. Both come from `buildAppMenu`, so there is one
 * definition, not two.
 */
import { useCallback, useEffect, useMemo, useRef } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

import {
  buildAppMenu,
  type AppMenuActionId,
  type AppMenuSection,
  type AppMenuState,
} from "../lib/appMenu";
import { applyNativeAppMenu } from "../lib/nativeAppMenu";
import { closeProjectorOutput, openProjectorOutput, selectedDisplay } from "../lib/projectorOutput";
import { isMacOS } from "../lib/platform";
import type { SettingsTabId } from "../components/Settings/SettingsPanel";
import { useConfigStore, useProjectorStore, useSessionStore } from "../stores";

export interface AppMenuHandlers {
  openSummary: () => void;
  openNotes: () => void;
  openSettings: (tab?: SettingsTabId) => void;
  openPresetDownloads: () => void;
  setFeedOverride: (mode: AppMenuState["feedOverride"]) => void;
}

async function toggleWindowFullscreen() {
  const appWindow = getCurrentWindow();
  await appWindow.setFullscreen(!(await appWindow.isFullscreen()));
}

export interface AppMenuBinding {
  /** The menu model, for the in-window strip on Windows and Linux. */
  sections: AppMenuSection[];
  /** Runs an item's action. The native menu calls this too. */
  dispatch: (id: AppMenuActionId) => void;
  /** macOS draws the menu in the system menu bar, so no strip in the window. */
  showInWindowMenu: boolean;
}

export function useAppMenu(handlers: AppMenuHandlers, signedIn: boolean): AppMenuBinding {
  const platform = isMacOS() ? "macos" : "other";

  const theme = useConfigStore((s) => s.theme);
  const overlayMode = useProjectorStore((s) => s.overlayMode);
  const setOverlayMode = useProjectorStore((s) => s.setOverlayMode);
  const feedOverride = useProjectorStore((s) => s.feedOverride);
  const outputStatus = useProjectorStore((s) => s.outputStatus);
  const sessionStatus = useSessionStore((s) => s.status);

  // Handlers change identity on every render of App; the menu only needs the
  // latest ones at dispatch time, so hold them in a ref rather than making the
  // native menu rebuild on each render.
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  }, [handlers]);

  const state: AppMenuState = useMemo(() => ({
    signedIn,
    sessionInProgress: sessionStatus === "active" || sessionStatus === "paused",
    outputConnected: outputStatus === "connected",
    overlayMode,
    feedOverride,
    theme,
  }), [signedIn, sessionStatus, outputStatus, overlayMode, feedOverride, theme]);

  const sections = useMemo(() => buildAppMenu(state, platform), [state, platform]);

  const dispatch = useCallback((id: AppMenuActionId) => {
    const current = handlersRef.current;
    switch (id) {
      case "session.toggle": {
        const session = useSessionStore.getState();
        if (session.status === "active" || session.status === "paused") {
          session.end();
        } else {
          const config = useConfigStore.getState();
          session.start(config.unitId, config.unitName);
        }
        break;
      }
      case "output.open": {
        const display = selectedDisplay();
        if (display) void openProjectorOutput(display);
        else current.openSettings("display");
        break;
      }
      case "output.close":
        void closeProjectorOutput();
        break;
      case "summary.open":
        current.openSummary();
        break;
      case "notes.open":
        current.openNotes();
        break;
      case "settings.open":
        current.openSettings();
        break;
      case "settings.logs":
        current.openSettings("logs");
        break;
      case "settings.help":
        current.openSettings("help");
        break;
      case "presets.open":
        current.openPresetDownloads();
        break;
      case "view.fullscreen":
        void toggleWindowFullscreen().catch(() => undefined);
        break;
      case "view.theme.toggle":
        useConfigStore.getState().setTheme(useConfigStore.getState().theme === "dark" ? "light" : "dark");
        break;
      case "layout.widescreen":
        setOverlayMode("widescreen");
        break;
      case "layout.lower-third":
        setOverlayMode("lower-third");
        break;
      case "layout.split-screen":
        setOverlayMode("split-screen");
        break;
      case "feed.live":
        current.setFeedOverride("live");
        break;
      case "feed.logo":
        current.setFeedOverride("logo");
        break;
      case "feed.black":
        current.setFeedOverride("black");
        break;
      case "feed.clear":
        current.setFeedOverride("clear");
        break;
      case "window.minimize":
        void getCurrentWindow().minimize().catch(() => undefined);
        break;
      case "window.zoom":
        void getCurrentWindow().toggleMaximize().catch(() => undefined);
        break;
    }
  }, [setOverlayMode]);

  useEffect(() => {
    if (platform !== "macos") return;
    void applyNativeAppMenu(sections, dispatch);
  }, [platform, sections, dispatch]);

  return { sections, dispatch, showInWindowMenu: platform !== "macos" };
}
