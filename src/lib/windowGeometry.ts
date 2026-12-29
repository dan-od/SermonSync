/**
 * SS-092: turning a display's reported bounds into window options.
 *
 * Tauri reports a monitor's position and size in PHYSICAL pixels on every
 * platform, while `WebviewWindow`'s `x` / `y` / `width` / `height` options are
 * read as LOGICAL units. Passing one straight into the other asks for a window
 * the size of the physical pixel count — on a 2x display, twice the screen in
 * both directions — and the projector output was doing exactly that. It was
 * created at double size while hidden, and the window manager then placed that
 * oversized window somewhere it fitted, which on a single Retina screen put it
 * a whole screen-height below the display, where nobody could see it. Only
 * re-picking the display, which took a second pass through the native
 * positioning command on an already-visible window, moved it back.
 *
 * The conversion lives here, as a pure function, so it can be tested without a
 * display attached and so neither platform's idea of DPI is baked into the call
 * site. The native `place_projector_window` command still takes physical values
 * and is right as it stands — this is only about the window's creation.
 */

export interface PhysicalBounds {
  x: number;
  y: number;
  width: number;
  height: number;
  scaleFactor: number;
}

export interface LogicalBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

/**
 * The logical window options that cover a display given in physical pixels.
 *
 * A scale factor that is zero, negative or not a number would come from a
 * monitor the platform could not describe; it is treated as 1 rather than
 * producing an infinite or negative window.
 */
export function toLogicalBounds(bounds: PhysicalBounds): LogicalBounds {
  const scale = Number.isFinite(bounds.scaleFactor) && bounds.scaleFactor > 0 ? bounds.scaleFactor : 1;
  return {
    x: Math.round(bounds.x / scale),
    y: Math.round(bounds.y / scale),
    width: Math.max(1, Math.round(bounds.width / scale)),
    height: Math.max(1, Math.round(bounds.height / scale)),
  };
}
