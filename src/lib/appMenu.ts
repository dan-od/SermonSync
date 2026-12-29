/**
 * SS-091: the single source of truth for the application menu.
 *
 * macOS gets a real native menu in the system menu bar; Windows and Linux keep
 * the in-window File/View/Window/Help strip. Both are built from the model this
 * module returns, so the two cannot drift apart — that drift is exactly what
 * produced the pre-SS-091 state, where the in-window strip carried the app's
 * actions and the system menu bar carried Tauri's stock defaults, and neither
 * one was complete.
 *
 * Nothing here performs an action. `AppMenuActionId` names an action and
 * `useAppMenu` maps it onto what the operator UI already does; an item with no
 * existing action does not appear.
 */

/** Every app-specific command the menu can dispatch. */
export type AppMenuActionId =
  | "session.toggle"
  | "output.open"
  | "output.close"
  | "summary.open"
  | "notes.open"
  | "settings.open"
  | "settings.logs"
  | "settings.help"
  | "presets.open"
  | "view.fullscreen"
  | "view.theme.toggle"
  | "layout.widescreen"
  | "layout.lower-third"
  | "layout.split-screen"
  | "feed.live"
  | "feed.logo"
  | "feed.black"
  | "feed.clear"
  | "window.minimize"
  | "window.zoom";

/**
 * Items macOS implements itself. These are what make Cut/Copy/Paste work in a
 * WKWebView: without the native Edit items there is nothing to drive the
 * responder chain, and the keyboard shortcuts do nothing.
 */
export type AppMenuPredefinedItem =
  | "Separator"
  | "Undo"
  | "Redo"
  | "Cut"
  | "Copy"
  | "Paste"
  | "SelectAll"
  | "Minimize"
  | "Maximize"
  | "Fullscreen"
  | "Hide"
  | "HideOthers"
  | "ShowAll"
  | "Services"
  | "BringAllToFront"
  | "CloseWindow"
  | "Quit"
  | "About";

export type AppMenuPlatform = "macos" | "other";

export type AppMenuItem =
  | { kind: "separator" }
  /** Handed straight to the OS. Only ever rendered on macOS. */
  | { kind: "predefined"; item: AppMenuPredefinedItem; label?: string }
  | {
      kind: "action";
      id: AppMenuActionId;
      label: string;
      /** Tauri accelerator syntax, e.g. "CmdOrCtrl+N". */
      accelerator?: string;
      checked?: boolean;
      enabled?: boolean;
    };

export interface AppMenuSection {
  /** Stable id, used as the React key and the native submenu id. */
  id: string;
  label: string;
  items: AppMenuItem[];
}

/** Everything the menu's labels, check marks and enabled states depend on. */
export interface AppMenuState {
  /**
   * False on the launch and sign-in screens. The app's own commands all act on
   * the operator console, which is not on screen yet, so they are shown
   * disabled rather than firing into nothing — the menu bar is up from launch
   * and an item that silently does nothing is worse than one that says it
   * cannot. Quit, Hide, the Edit items and the window items stay live.
   */
  signedIn: boolean;
  sessionInProgress: boolean;
  outputConnected: boolean;
  overlayMode: "widescreen" | "lower-third" | "split-screen";
  feedOverride: "live" | "logo" | "black" | "clear";
  theme: "dark" | "light";
}

const OVERLAY_MODES = [
  ["widescreen", "Widescreen Slide", "layout.widescreen"],
  ["lower-third", "Lower Third", "layout.lower-third"],
  ["split-screen", "Split Screen", "layout.split-screen"],
] as const;

const FEED_OVERRIDES = [
  ["live", "Live Feed", "feed.live"],
  ["logo", "Logo Feed", "feed.logo"],
  ["black", "Black Feed", "feed.black"],
  ["clear", "Clear Feed", "feed.clear"],
] as const;

function viewItems(state: AppMenuState, platform: AppMenuPlatform): AppMenuItem[] {
  return [
    platform === "macos"
      ? { kind: "predefined", item: "Fullscreen", label: "Enter Full Screen" }
      : { kind: "action", id: "view.fullscreen", label: "Full Screen", accelerator: "F11" },
    { kind: "separator" },
    ...OVERLAY_MODES.map(([mode, label, id]): AppMenuItem => ({
      kind: "action",
      id,
      label,
      checked: state.overlayMode === mode,
    })),
    { kind: "separator" },
    ...FEED_OVERRIDES.map(([mode, label, id]): AppMenuItem => ({
      kind: "action",
      id,
      label,
      checked: state.feedOverride === mode,
    })),
    { kind: "separator" },
    {
      kind: "action",
      id: "view.theme.toggle",
      label: "Dark Theme",
      checked: state.theme === "dark",
    },
  ];
}

function fileItems(state: AppMenuState, platform: AppMenuPlatform): AppMenuItem[] {
  const items: AppMenuItem[] = [
    {
      kind: "action",
      id: "session.toggle",
      label: state.sessionInProgress ? "End Session" : "New Session",
      accelerator: "CmdOrCtrl+N",
    },
    { kind: "separator" },
    {
      kind: "action",
      id: "output.open",
      label: "Open Output Window",
      enabled: !state.outputConnected,
    },
    {
      kind: "action",
      id: "output.close",
      label: "Close Output Window",
      enabled: state.outputConnected,
    },
    { kind: "separator" },
    { kind: "action", id: "summary.open", label: "Session Summary…", accelerator: "CmdOrCtrl+Shift+S" },
    { kind: "action", id: "notes.open", label: "Notes…" },
  ];

  // macOS puts Settings and Quit in the app menu; everywhere else they belong
  // at the bottom of File.
  if (platform === "macos") {
    items.push({ kind: "separator" }, { kind: "predefined", item: "CloseWindow" });
  } else {
    items.push(
      { kind: "separator" },
      { kind: "action", id: "settings.open", label: "Settings", accelerator: "CmdOrCtrl+," },
      { kind: "separator" },
      { kind: "predefined", item: "Quit", label: "Exit" },
    );
  }
  return items;
}

function helpItems(platform: AppMenuPlatform): AppMenuItem[] {
  const items: AppMenuItem[] = [
    { kind: "action", id: "settings.help", label: "Documentation" },
    { kind: "action", id: "settings.logs", label: "Show Logs" },
    { kind: "separator" },
    { kind: "action", id: "presets.open", label: "Download App Presets…" },
  ];
  if (platform !== "macos") {
    items.push({ kind: "separator" }, { kind: "action", id: "settings.help", label: "About SermonSync" });
  }
  return items;
}

/**
 * The whole menu for one platform.
 *
 * On macOS the first section is the bold app menu; on Windows and Linux there
 * is no app menu and no Edit section — the webview already handles Ctrl+C/V/X/A/Z
 * and its own context menu there, so an in-window Edit menu would either
 * duplicate that or, for Paste, be unable to do anything at all.
 */
export function buildAppMenu(state: AppMenuState, platform: AppMenuPlatform): AppMenuSection[] {
  const sections: AppMenuSection[] = [];

  if (platform === "macos") {
    sections.push({
      id: "app",
      label: "SermonSync",
      items: [
        { kind: "predefined", item: "About", label: "About SermonSync" },
        { kind: "separator" },
        { kind: "action", id: "settings.open", label: "Settings…", accelerator: "CmdOrCtrl+," },
        { kind: "separator" },
        { kind: "predefined", item: "Services" },
        { kind: "separator" },
        { kind: "predefined", item: "Hide", label: "Hide SermonSync" },
        { kind: "predefined", item: "HideOthers" },
        { kind: "predefined", item: "ShowAll" },
        { kind: "separator" },
        { kind: "predefined", item: "Quit", label: "Quit SermonSync" },
      ],
    });
  }

  sections.push({ id: "file", label: "File", items: fileItems(state, platform) });

  if (platform === "macos") {
    sections.push({
      id: "edit",
      label: "Edit",
      items: [
        { kind: "predefined", item: "Undo" },
        { kind: "predefined", item: "Redo" },
        { kind: "separator" },
        { kind: "predefined", item: "Cut" },
        { kind: "predefined", item: "Copy" },
        { kind: "predefined", item: "Paste" },
        { kind: "separator" },
        { kind: "predefined", item: "SelectAll" },
      ],
    });
  }

  sections.push({ id: "view", label: "View", items: viewItems(state, platform) });

  sections.push({
    id: "window",
    label: "Window",
    items: platform === "macos"
      ? [
          { kind: "predefined", item: "Minimize" },
          { kind: "predefined", item: "Maximize", label: "Zoom" },
          { kind: "separator" },
          { kind: "action", id: "output.open", label: "Output Window", enabled: !state.outputConnected },
          { kind: "separator" },
          { kind: "predefined", item: "BringAllToFront" },
        ]
      : [
          { kind: "action", id: "window.minimize", label: "Minimize" },
          { kind: "action", id: "window.zoom", label: "Zoom" },
          { kind: "separator" },
          { kind: "action", id: "output.open", label: "Output Window", enabled: !state.outputConnected },
        ],
  });

  sections.push({ id: "help", label: "Help", items: helpItems(platform) });

  if (!state.signedIn) {
    return sections.map((entry) => ({
      ...entry,
      items: entry.items.map((item) => item.kind === "action" ? { ...item, enabled: false } : item),
    }));
  }

  return sections;
}

/** Every action id the built menu actually dispatches, for tests and wiring. */
export function appMenuActionIds(sections: AppMenuSection[]): AppMenuActionId[] {
  const ids: AppMenuActionId[] = [];
  for (const section of sections) {
    for (const item of section.items) {
      if (item.kind === "action" && !ids.includes(item.id)) ids.push(item.id);
    }
  }
  return ids;
}
