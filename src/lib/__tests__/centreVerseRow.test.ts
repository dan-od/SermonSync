// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";

import { centreVerseRow, isComfortablyInView } from "../centreVerseRow";

/** A row inside a scrolling column, with both boxes stubbed. */
function buildRow({
  rowTop,
  rowHeight = 20,
  parentTop = 0,
  parentHeight = 200,
  scrollable = true,
}: {
  rowTop: number;
  rowHeight?: number;
  parentTop?: number;
  parentHeight?: number;
  scrollable?: boolean;
}) {
  const parent = document.createElement("div");
  const row = document.createElement("button");
  parent.appendChild(row);
  document.body.appendChild(parent);

  Object.defineProperty(parent, "scrollHeight", { value: scrollable ? 1000 : 100, configurable: true });
  Object.defineProperty(parent, "clientHeight", { value: 100, configurable: true });

  parent.getBoundingClientRect = () => ({
    top: parentTop,
    bottom: parentTop + parentHeight,
    height: parentHeight,
  }) as DOMRect;
  row.getBoundingClientRect = () => ({
    top: rowTop,
    bottom: rowTop + rowHeight,
    height: rowHeight,
  }) as DOMRect;

  row.scrollIntoView = vi.fn();
  return { parent, row };
}

describe("centreVerseRow (SS-081)", () => {
  it("centres a row that is off screen", () => {
    const { row } = buildRow({ rowTop: 800 });

    expect(centreVerseRow(row)).toBe(true);
    expect(row.scrollIntoView).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
  });

  it("leaves a row that is already comfortably in view alone", () => {
    // Suggestions land while the operator is reading; re-scrolling a visible
    // row pulls the list out from under them.
    const { row } = buildRow({ rowTop: 90 });

    expect(centreVerseRow(row)).toBe(false);
    expect(row.scrollIntoView).not.toHaveBeenCalled();
  });

  it("still scrolls a row that is only just inside the edge", () => {
    // Within the box, but inside the comfort inset — the operator would have to
    // hunt for it at the very bottom of the column.
    const { row } = buildRow({ rowTop: 185 });

    expect(centreVerseRow(row)).toBe(true);
    expect(row.scrollIntoView).toHaveBeenCalled();
  });

  it("scrolls when it cannot tell, rather than guessing", () => {
    // Zero-height boxes are what every element reports under jsdom unless the
    // test stubs them. Guessing "already visible" there would silently skip the
    // scroll in exactly the case a test means to assert.
    const { row } = buildRow({ rowTop: 0, rowHeight: 0, parentHeight: 0 });

    expect(isComfortablyInView(row)).toBe(false);
    expect(centreVerseRow(row)).toBe(true);
  });

  it("scrolls when there is no scrolling ancestor", () => {
    const { row } = buildRow({ rowTop: 90, scrollable: false });

    expect(centreVerseRow(row)).toBe(true);
  });

  it("does nothing without a row, or where scrollIntoView is unavailable", () => {
    expect(centreVerseRow(null)).toBe(false);
    expect(centreVerseRow(undefined)).toBe(false);

    const { row } = buildRow({ rowTop: 800 });
    (row as unknown as { scrollIntoView?: unknown }).scrollIntoView = undefined;
    expect(centreVerseRow(row)).toBe(false);
  });
});
