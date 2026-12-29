import { useEffect, useRef, useState } from "react";
import type { AppMenuActionId, AppMenuSection } from "../../lib/appMenu";
import { formatAccelerator } from "./headerBarUtils";

/**
 * SS-091: the in-window menu strip, kept on Windows and Linux where an
 * in-window menu is the platform convention. It renders the same
 * `AppMenuSection[]` the macOS system menu bar is built from, so the two
 * cannot carry different items.
 *
 * Predefined items are macOS-only by construction (`buildAppMenu` emits none
 * for other platforms) — the webview handles Ctrl+C/V/X/A/Z itself there — so
 * anything that reaches this component is an action with a handler.
 */
export function HeaderMenuBar({
  sections,
  onSelect,
}: {
  sections: AppMenuSection[];
  onSelect: (id: AppMenuActionId) => void;
}) {
  const [openMenu, setOpenMenu] = useState<string | null>(null);
  const menuBarRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!openMenu) return;
    const closeOnOutsideClick = (event: MouseEvent) => {
      if (!menuBarRef.current?.contains(event.target as Node)) setOpenMenu(null);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenu(null);
    };
    document.addEventListener("mousedown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("mousedown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [openMenu]);

  return (
    <div ref={menuBarRef} style={{ display: "flex", alignItems: "center", gap: 2 }}>
      {sections.map((section) => (
        <div key={section.id} style={{ position: "relative" }} onMouseEnter={() => {
          if (openMenu) setOpenMenu(section.id);
        }}>
          <button
            type="button"
            className="ss-menubar-trigger"
            data-no-drag="true"
            aria-haspopup="menu"
            aria-expanded={openMenu === section.id}
            onClick={() => setOpenMenu((current) => current === section.id ? null : section.id)}
          >
            {section.label}
          </button>
          {openMenu === section.id ? (
            <div className="ss-compact-menu ss-menubar-popup" role="menu" aria-label={section.label}>
              {section.items.map((entry, index) => entry.kind !== "action" ? (
                <div key={`${section.id}-separator-${index}`} className="ss-menubar-separator" role="separator" />
              ) : (
                <button
                  key={`${section.id}-${entry.id}-${index}`}
                  type="button"
                  role="menuitem"
                  className="ss-compact-menu-item ss-menubar-item"
                  data-no-drag="true"
                  disabled={entry.enabled === false}
                  onClick={() => {
                    setOpenMenu(null);
                    onSelect(entry.id);
                  }}
                >
                  <span className="ss-menubar-check" aria-hidden="true">{entry.checked ? "\u2713" : ""}</span>
                  <span>{entry.label}</span>
                  {entry.accelerator ? <span className="ss-menubar-shortcut">{formatAccelerator(entry.accelerator)}</span> : null}
                </button>
              ))}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
