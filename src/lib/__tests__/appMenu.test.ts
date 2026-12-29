import { describe, expect, it } from "vitest";

import { appMenuActionIds, buildAppMenu, type AppMenuState } from "../appMenu";

const baseState: AppMenuState = {
  signedIn: true,
  sessionInProgress: false,
  outputConnected: false,
  overlayMode: "widescreen",
  feedOverride: "live",
  theme: "dark",
};

function section(state: AppMenuState, platform: "macos" | "other", id: string) {
  const found = buildAppMenu(state, platform).find((entry) => entry.id === id);
  if (!found) throw new Error(`no ${id} section on ${platform}`);
  return found;
}

function labels(state: AppMenuState, platform: "macos" | "other", id: string) {
  return section(state, platform, id).items.flatMap((item) =>
    item.kind === "separator" ? [] : [item.kind === "predefined" ? item.label ?? item.item : item.label],
  );
}

describe("buildAppMenu on macOS", () => {
  it("puts the app menu first, with Settings, Services, the hide items and Quit", () => {
    const sections = buildAppMenu(baseState, "macos");
    expect(sections[0].id).toBe("app");
    expect(sections[0].label).toBe("SermonSync");
    expect(labels(baseState, "macos", "app")).toEqual([
      "About SermonSync",
      "Settings…",
      "Services",
      "Hide SermonSync",
      "HideOthers",
      "ShowAll",
      "Quit SermonSync",
    ]);
  });

  it("carries the full native Edit set — this is what makes copy and paste work in the webview", () => {
    expect(labels(baseState, "macos", "edit")).toEqual([
      "Undo",
      "Redo",
      "Cut",
      "Copy",
      "Paste",
      "SelectAll",
    ]);
  });

  it("offers Full Screen rather than maximize", () => {
    const view = section(baseState, "macos", "view");
    expect(view.items[0]).toEqual({ kind: "predefined", item: "Fullscreen", label: "Enter Full Screen" });
  });

  it("has a Window menu with Minimize, Zoom, the output window and Bring All to Front", () => {
    expect(labels(baseState, "macos", "window")).toEqual([
      "Minimize",
      "Zoom",
      "Output Window",
      "BringAllToFront",
    ]);
  });

  it("names the sections macOS expects, in order", () => {
    expect(buildAppMenu(baseState, "macos").map((entry) => entry.label)).toEqual([
      "SermonSync",
      "File",
      "Edit",
      "View",
      "Window",
      "Help",
    ]);
  });
});

describe("buildAppMenu on Windows and Linux", () => {
  it("has no app menu and no Edit menu — the webview handles Ctrl+C/V/X/A/Z itself there", () => {
    const ids = buildAppMenu(baseState, "other").map((entry) => entry.id);
    expect(ids).not.toContain("app");
    expect(ids).not.toContain("edit");
  });

  it("moves Settings and Exit to the bottom of File", () => {
    expect(labels(baseState, "other", "file").slice(-2)).toEqual(["Settings", "Exit"]);
  });

  it("emits no predefined items, because only macOS can act on them", () => {
    const predefined = buildAppMenu(baseState, "other")
      .flatMap((entry) => entry.items)
      .filter((item) => item.kind === "predefined" && item.item !== "Quit");
    expect(predefined).toEqual([]);
  });

  it("offers About under Help, where Windows and Linux operators look for it", () => {
    expect(labels(baseState, "other", "help")).toContain("About SermonSync");
  });
});

describe("menu state", () => {
  it("flips the session item between starting and ending", () => {
    expect(labels(baseState, "macos", "file")).toContain("New Session");
    expect(labels({ ...baseState, sessionInProgress: true }, "macos", "file")).toContain("End Session");
  });

  it("enables only the output action that can be taken", () => {
    const closed = section(baseState, "macos", "file").items;
    const open = section({ ...baseState, outputConnected: true }, "macos", "file").items;
    const enabledOf = (items: typeof closed, id: string) =>
      items.find((item) => item.kind === "action" && item.id === id && "enabled" in item)?.kind === "action"
        ? (items.find((item) => item.kind === "action" && item.id === id) as { enabled?: boolean }).enabled
        : undefined;
    expect(enabledOf(closed, "output.open")).toBe(true);
    expect(enabledOf(closed, "output.close")).toBe(false);
    expect(enabledOf(open, "output.open")).toBe(false);
    expect(enabledOf(open, "output.close")).toBe(true);
  });

  it("checks the overlay mode, the feed override and the theme that are live", () => {
    const state: AppMenuState = { ...baseState, overlayMode: "lower-third", feedOverride: "black", theme: "light" };
    const checked = section(state, "macos", "view").items
      .filter((item) => item.kind === "action" && item.checked)
      .map((item) => (item as { label: string }).label);
    expect(checked).toEqual(["Lower Third", "Black Feed"]);
  });

  it("checks Dark Theme only in the dark theme", () => {
    const dark = section(baseState, "macos", "view").items.find(
      (item) => item.kind === "action" && item.id === "view.theme.toggle",
    ) as { checked?: boolean };
    expect(dark.checked).toBe(true);
  });
});

describe("accelerators", () => {
  it("gives Settings the platform's standard shortcut", () => {
    const mac = section(baseState, "macos", "app").items.find(
      (item) => item.kind === "action" && item.id === "settings.open",
    ) as { accelerator?: string };
    const other = section(baseState, "other", "file").items.find(
      (item) => item.kind === "action" && item.id === "settings.open",
    ) as { accelerator?: string };
    expect(mac.accelerator).toBe("CmdOrCtrl+,");
    expect(other.accelerator).toBe("CmdOrCtrl+,");
  });

  it("never gives two items in one section the same accelerator", () => {
    for (const platform of ["macos", "other"] as const) {
      for (const entry of buildAppMenu(baseState, platform)) {
        const accelerators = entry.items.flatMap((item) =>
          item.kind === "action" && item.accelerator ? [item.accelerator] : [],
        );
        expect(new Set(accelerators).size).toBe(accelerators.length);
      }
    }
  });
});

describe("before sign-in", () => {
  it("disables every app command, since the operator console is not on screen yet", () => {
    const enabled = buildAppMenu({ ...baseState, signedIn: false }, "macos")
      .flatMap((entry) => entry.items)
      .filter((item) => item.kind === "action" && item.enabled !== false);
    expect(enabled).toEqual([]);
  });

  it("leaves Quit, the Edit items and the window items alone", () => {
    const predefined = buildAppMenu({ ...baseState, signedIn: false }, "macos")
      .flatMap((entry) => entry.items)
      .filter((item) => item.kind === "predefined");
    expect(predefined.length).toBeGreaterThan(10);
  });
});

describe("appMenuActionIds", () => {
  it("lists each action once, however many menus it appears in", () => {
    const ids = appMenuActionIds(buildAppMenu(baseState, "macos"));
    expect(new Set(ids).size).toBe(ids.length);
    // output.open is in both File and Window.
    expect(ids).toContain("output.open");
  });
});
