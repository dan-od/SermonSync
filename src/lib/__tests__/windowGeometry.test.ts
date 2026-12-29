import { describe, expect, it } from "vitest";

import { toLogicalBounds } from "../windowGeometry";

describe("toLogicalBounds", () => {
  it("leaves an unscaled display alone", () => {
    expect(toLogicalBounds({ x: 0, y: 0, width: 1920, height: 1080, scaleFactor: 1 }))
      .toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
  });

  it("halves a 2x display, which is the bug this fixes", () => {
    // The built-in Retina panel the projector was landing off: 3360x2100
    // physical. Created at those numbers the window was twice the screen.
    expect(toLogicalBounds({ x: 0, y: 0, width: 3360, height: 2100, scaleFactor: 2 }))
      .toEqual({ x: 0, y: 0, width: 1680, height: 1050 });
  });

  it("handles a fractional Windows scale", () => {
    expect(toLogicalBounds({ x: 0, y: 0, width: 2560, height: 1440, scaleFactor: 1.25 }))
      .toEqual({ x: 0, y: 0, width: 2048, height: 1152 });
  });

  it("converts the origin of a second monitor too", () => {
    expect(toLogicalBounds({ x: 3360, y: 0, width: 1920, height: 1080, scaleFactor: 2 }))
      .toEqual({ x: 1680, y: 0, width: 960, height: 540 });
  });

  it("keeps a negative origin negative", () => {
    expect(toLogicalBounds({ x: -2560, y: -200, width: 2560, height: 1440, scaleFactor: 2 }))
      .toEqual({ x: -1280, y: -100, width: 1280, height: 720 });
  });

  it("never produces a window of zero or negative size", () => {
    expect(toLogicalBounds({ x: 0, y: 0, width: 1, height: 1, scaleFactor: 4 }))
      .toEqual({ x: 0, y: 0, width: 1, height: 1 });
  });

  it("treats an unusable scale factor as 1 rather than dividing by it", () => {
    for (const scaleFactor of [0, -2, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(toLogicalBounds({ x: 0, y: 0, width: 1920, height: 1080, scaleFactor }))
        .toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
    }
  });

  it("produces a window that fits inside the display it describes, at any scale", () => {
    for (const scaleFactor of [1, 1.25, 1.5, 1.75, 2, 3]) {
      for (const [width, height] of [[1366, 768], [1920, 1080], [3360, 2100], [3840, 2160]] as const) {
        const logical = toLogicalBounds({ x: 0, y: 0, width, height, scaleFactor });
        expect(logical.width).toBeLessThanOrEqual(width);
        expect(logical.height).toBeLessThanOrEqual(height);
        // Rounding to whole logical units can leave up to half a logical unit
        // on the table, which is at most one physical pixel on either edge.
        expect(Math.abs(logical.width * scaleFactor - width)).toBeLessThanOrEqual(scaleFactor);
        expect(Math.abs(logical.height * scaleFactor - height)).toBeLessThanOrEqual(scaleFactor);
      }
    }
  });
});
