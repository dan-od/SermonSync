import { create } from "zustand";

/**
 * SS-081: where a suggestion card (or a transcript chip) asks the Scriptures
 * panel to go.
 *
 * This is a store rather than props because the three things that need to meet
 * sit far apart in the tree: the suggestion deck and the Ingestion Timeline
 * raise a reference, `App` owns which library tab is showing, and
 * `ScripturesTab` is lazy-loaded several levels down. Threading a callback
 * through all of that would touch every panel in between for no benefit.
 */
export interface ScriptureNavigationRequest {
  book: string;
  chapter: number;
  verse: number;
  /** Last verse of a range card (SS-080's `verse_end`); null for a single verse. */
  verseEnd: number | null;
  /**
   * Monotonic, so asking for the verse that is already open still re-centres
   * it. Operators click the same card twice to find their place again, and a
   * request keyed only on the reference would look like no change at all.
   */
  requestedAt: number;
}

interface ScriptureNavigatorStore {
  request: ScriptureNavigationRequest | null;
  /**
   * The version the operator last chose by hand, used as the default for
   * references opened afterwards. Session-scoped on purpose: it is not
   * persisted, because next week's service is a fresh decision.
   */
  preferredVersion: string | null;
  openReference: (reference: { book: string; chapter: number; verse: number; verseEnd?: number | null }) => void;
  setPreferredVersion: (version: string | null) => void;
  clearRequest: () => void;
  reset: () => void;
}

export const useScriptureNavigatorStore = create<ScriptureNavigatorStore>((set) => ({
  request: null,
  preferredVersion: null,

  openReference: ({ book, chapter, verse, verseEnd = null }) =>
    set({
      request: {
        book,
        chapter,
        verse,
        // A range that ends at or before its start is not a range.
        verseEnd: verseEnd != null && verseEnd > verse ? verseEnd : null,
        requestedAt: Date.now(),
      },
    }),

  setPreferredVersion: (version) => set({ preferredVersion: version }),

  // Called once the panel has acted on a request, so a remount does not
  // yank the operator back to a reference they have already moved on from.
  clearRequest: () => set({ request: null }),

  reset: () => set({ request: null, preferredVersion: null }),
}));
