/**
 * SS-091: builds the macOS system menu bar from the shared definition in
 * `appMenu.ts`.
 *
 * The menu is created through `@tauri-apps/api/menu`, which constructs a real
 * `tauri::menu::Menu` in the native shell — the items are NSMenuItems, not DOM.
 * It is built here rather than in Rust so that one definition drives both this
 * and the in-window strip Windows and Linux keep; a Rust-side copy would be a
 * second definition to keep in step, and keeping those in step by hand is what
 * failed before.
 *
 * Replacing the whole menu on every state change is deliberate: menus are
 * rebuilt only when a label, a check mark or an enabled state actually changes
 * (see `useAppMenu`), and rebuilding is far simpler to reason about than
 * mutating NSMenuItems in place.
 */
import type { PredefinedMenuItemOptions } from "@tauri-apps/api/menu";

import type { AppMenuActionId, AppMenuItem, AppMenuSection } from "./appMenu";

/** True only inside the Tauri shell; a plain browser has no menu bar to set. */
export function canUseNativeMenu(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

type Dispatch = (id: AppMenuActionId) => void;

async function buildItem(item: AppMenuItem, sectionId: string, index: number, dispatch: Dispatch) {
  const { CheckMenuItem, MenuItem, PredefinedMenuItem } = await import("@tauri-apps/api/menu");

  if (item.kind === "separator") {
    return PredefinedMenuItem.new({ item: "Separator" });
  }

  if (item.kind === "predefined") {
    const predefined: PredefinedMenuItemOptions["item"] =
      item.item === "About" ? { About: null } : item.item;
    return PredefinedMenuItem.new({ item: predefined, text: item.label });
  }

  const id = `${sectionId}:${index}:${item.id}`;
  const options = {
    id,
    text: item.label,
    accelerator: item.accelerator,
    enabled: item.enabled ?? true,
    action: () => dispatch(item.id),
  };
  return item.checked === undefined
    ? MenuItem.new(options)
    : CheckMenuItem.new({ ...options, checked: item.checked });
}

async function buildSection(section: AppMenuSection, dispatch: Dispatch) {
  const { Submenu } = await import("@tauri-apps/api/menu");
  const items = await Promise.all(
    section.items.map((item, index) => buildItem(item, section.id, index, dispatch)),
  );
  return Submenu.new({ text: section.label, items });
}

/**
 * Install `sections` as the application menu. Resolves to false when there is
 * no native shell (tests, a browser) or the shell refused — never throws, since
 * a menu that cannot be installed must not take the operator console down with
 * it.
 */
export async function applyNativeAppMenu(
  sections: AppMenuSection[],
  dispatch: Dispatch,
): Promise<boolean> {
  if (!canUseNativeMenu()) return false;
  try {
    const { Menu } = await import("@tauri-apps/api/menu");
    const items = await Promise.all(sections.map((section) => buildSection(section, dispatch)));
    const menu = await Menu.new({ items });
    await menu.setAsAppMenu();
    return true;
  } catch (error) {
    console.warn("[app-menu] could not install the native menu", error);
    return false;
  }
}
