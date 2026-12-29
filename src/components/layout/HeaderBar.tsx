import { MAC_TRAFFIC_LIGHT_INSET, isMacOS } from "../../lib/platform";
import type { AppMenuBinding } from "../../app/useAppMenu";
import type { OverlayMode, SessionStatus, UiTheme } from "../../types/state";
import { useProjectorStore } from "../../stores/projectorStore";
import { FeedOverrideControl, ScreenLayoutControl, SettingsButton, ThemeToggle } from "./HeaderControls";
import { HeaderMenuBar } from "./HeaderMenuBar";
import { SessionClock } from "./SessionClock";
import { headerChrome } from "./headerChrome";
import { useHeaderWindow } from "./useHeaderWindow";

export interface HeaderBarProps {
  onOverlayModeChange: (mode: OverlayMode) => void;
  feedOverride: "live" | "logo" | "black" | "clear";
  onFeedOverrideChange: (mode: "live" | "logo" | "black" | "clear") => void;
  uiTheme: UiTheme;
  onUiThemeChange: (theme: UiTheme) => void;
  sessionStatus: SessionStatus;
  onSessionStart: () => void;
  onSessionEnd: () => void;
  onSync?: () => void;
  onOpenSummary: () => void;
  onOpenSettings: () => void;
  /** SS-091: the shared menu model and dispatcher. */
  appMenu: AppMenuBinding;
}

export function HeaderBar({
  onOverlayModeChange,
  feedOverride,
  onFeedOverrideChange,
  uiTheme,
  onUiThemeChange,
  sessionStatus,
  onSessionStart,
  onSessionEnd,
  onSync,
  onOpenSummary,
  onOpenSettings,
  appMenu,
}: HeaderBarProps) {
  const overlayMode = useProjectorStore((s) => s.overlayMode);
  const { isTauriWindow, handleHeaderMouseDown, handleHeaderDoubleClick } = useHeaderWindow();
  const sessionInProgress = sessionStatus === "active" || sessionStatus === "paused";
  // SS-091: the OS draws the window controls on every platform now, so the app
  // draws none of its own. On macOS the real traffic lights are overlaid at the
  // top-left (Overlay title-bar style), so the bar's left content is inset to
  // clear them; elsewhere the native title bar sits above this one.
  const macInset = isTauriWindow && isMacOS();

  return (
    <>
    <style>{headerChrome}</style>
    <header
      onMouseDown={handleHeaderMouseDown}
      onDoubleClick={handleHeaderDoubleClick}
      style={{
        display: "grid",
        gridTemplateColumns: "1fr 1fr",
        alignItems: "center",
        gap: "12px",
        padding: `0 12px 0 ${macInset ? MAC_TRAFFIC_LIGHT_INSET : 12}px`,
        height: "34px",
        background: "var(--bg-surface)",
        borderBottom: "none",
        fontSize: "var(--text-xs)",
        userSelect: "none",
      }}
    >
      <div
        style={{
          flex: 1,
          display: "flex",
          alignItems: "center",
          gap: "14px",
          color: "var(--fg-base)",
        }}
      >
        {appMenu.showInWindowMenu ? (
          <>
            <HeaderMenuBar sections={appMenu.sections} onSelect={appMenu.dispatch} />
            <span style={{ width: "1px", height: "14px", background: "var(--border-base)", flexShrink: 0 }} />
          </>
        ) : null}
        <button
          type="button"
          data-no-drag="true"
          className={`ss-header-session${sessionInProgress ? " active" : ""}`}
          onClick={sessionInProgress ? onSessionEnd : onSessionStart}
        >
          {sessionInProgress ? "END SESSION" : "START SESSION"}
        </button>
        <span
          data-no-drag="true"
          style={{
            padding: "4px 8px",
            borderRadius: "4px",
            background: "var(--bg-elevated)",
            color: "var(--fg-base)",
            fontFamily: "var(--font-mono)",
            fontSize: "9px",
            fontWeight: 700,
            letterSpacing: "0.06em",
            lineHeight: 1,
          }}
          aria-label="Session timer"
          title="Session elapsed"
        >
          <SessionClock />
        </span>
        <button
          type="button"
          data-no-drag="true"
          className="ss-header-session"
          onClick={onOpenSummary}
          title="Open session summary and history"
        >
          SUMMARY
        </button>
        <span style={{ width: "1px", height: "14px", background: "var(--border-base)", flexShrink: 0 }} />
        <span
          data-no-drag="true"
          style={{
            padding: "4px 7px",
            borderRadius: "4px",
            background: "var(--bg-elevated)",
            color: "var(--fg-muted)",
            fontFamily: "var(--font-mono)",
            fontSize: "9px",
            fontWeight: 700,
            letterSpacing: "0.04em",
            lineHeight: 1,
          }}
        >
          OFFLINE MODE
        </span>
        <button
          type="button"
          data-no-drag="true"
          onClick={() => onSync?.()}
          style={{
            border: "none",
            borderRadius: "4px",
            background: "var(--bg-elevated)",
            color: "var(--fg-base)",
            padding: "4px 8px",
            fontFamily: "var(--font-mono)",
            fontSize: "9px",
            fontWeight: 700,
            letterSpacing: "0.06em",
            lineHeight: 1,
            cursor: "pointer",
          }}
        >
          SYNC
        </button>
      </div>

      <div
        style={{
          flex: 1,
          display: "flex",
          alignItems: "center",
          justifyContent: "flex-end",
          gap: "8px",
        }}
      >
        <ScreenLayoutControl overlayMode={overlayMode} onOverlayModeChange={onOverlayModeChange} />

        <span style={{ width: "1px", height: "14px", background: "var(--border-base)", flexShrink: 0, margin: "0 2px" }} />

        <FeedOverrideControl feedOverride={feedOverride} onFeedOverrideChange={onFeedOverrideChange} />

        <ThemeToggle uiTheme={uiTheme} onUiThemeChange={onUiThemeChange} />

        <SettingsButton onOpenSettings={onOpenSettings} />
      </div>
    </header>
    </>
  );
}
