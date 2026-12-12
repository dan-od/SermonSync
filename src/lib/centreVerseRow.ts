/**
 * SS-081: bring a verse row to the middle of the Verse column.
 *
 * Two rules the operator notices immediately, which is why this is not a bare
 * `scrollIntoView` call at the call site:
 *
 *  - **Centred, not just visible.** The point of opening a chapter is to see
 *    what comes before and after the matched verse. `block: "center"` does the
 *    right thing at the top of a list too: verse 1 has nothing above it, so it
 *    simply sits at the top rather than needing any padding trick.
 *  - **No jump when it is already there.** Suggestions land while the operator
 *    is reading, and re-scrolling a row that is already comfortably on screen
 *    pulls the list out from under them. Stepping with NEXT through a chapter
 *    would otherwise twitch on every verse.
 */

/** How much of the column's height counts as "comfortably" in view. */
const COMFORT_INSET = 0.15;

function scrollParentOf(row: HTMLElement): HTMLElement | null {
  let node = row.parentElement;
  while (node) {
    const overflowY = node.scrollHeight > node.clientHeight;
    if (overflowY) {
      return node;
    }
    node = node.parentElement;
  }
  return null;
}

/**
 * True only when we can *see* that the row is well inside the visible area.
 *
 * Deliberately fails open: if there is no scroll parent, or either box has no
 * height — which is every element under jsdom unless the test stubs
 * `getBoundingClientRect` — this returns false and the caller scrolls. Guessing
 * "already visible" from a zero-height box would silently skip the scroll in
 * exactly the case a test is trying to assert.
 */
export function isComfortablyInView(row: HTMLElement): boolean {
  const parent = scrollParentOf(row);
  if (!parent) {
    return false;
  }

  const rowBox = row.getBoundingClientRect();
  const parentBox = parent.getBoundingClientRect();
  if (!rowBox?.height || !parentBox?.height) {
    return false;
  }

  const inset = parentBox.height * COMFORT_INSET;
  return rowBox.top >= parentBox.top + inset && rowBox.bottom <= parentBox.bottom - inset;
}

/**
 * Centre `row` in its scrolling column. Returns whether it actually scrolled,
 * which the tests use to tell "left alone on purpose" from "never ran".
 */
export function centreVerseRow(row: HTMLElement | null | undefined): boolean {
  if (!row || typeof row.scrollIntoView !== "function") {
    return false;
  }
  if (isComfortablyInView(row)) {
    return false;
  }
  row.scrollIntoView({ block: "center", behavior: "smooth" });
  return true;
}
