import { useEffect, useRef } from "react";
import { useConfigStore } from "../stores/configStore";
import { useSuggestionStore } from "../stores/suggestionStore";
import { fetchBibleJson } from "../components/Library/Scriptures/bibleApi";

/** Matches the sidecar's own clamp (spoken_matcher.MAX_RANGE_VERSES). */
const MAX_RANGE_VERSES = 12;

interface LookupResponse {
  text?: string;
  version?: string;
}

function lookupPath(book: string, chapter: number, verse: number, version: string) {
  const params = new URLSearchParams({
    book,
    chapter: String(chapter),
    verse: String(verse),
    version,
  });
  return `/api/bible/lookup?${params.toString()}`;
}

/**
 * SS-081b: keep the deck in the version the operator actually chose.
 *
 * The sidecar renders each suggestion in its own active version, which is a
 * separate setting from the panel's. The visible symptom was a card showing KJV
 * while NIV was selected, and sending that card put KJV on the screen — the
 * operator had no way to tell before it was projected.
 *
 * Re-reading the passage is deliberately not re-matching it: the reference,
 * confidence and stage all stand, only the words change. A range card re-reads
 * its whole span and joins it the way the sidecar's _hydrate does, so a range
 * does not silently shrink to its first verse on a version change.
 *
 * Failures are left alone rather than retried in a loop. A card keeps the text
 * it arrived with, which is the safe direction: wrong translation beats no
 * verse at all when something is about to go on screen.
 *
 * Two sets, not one, and the difference matters. `failed` is for lookups that
 * genuinely came back wrong — a versification gap, a 404 — and stops them being
 * retried for ever. `inFlight` only stops the same card being fetched twice at
 * once. An earlier version marked a card as tried *before* fetching, which read
 * fine until a live service proved otherwise: every new suggestion re-runs this
 * effect and aborts the in-flight request, so a card whose fetch was cut short
 * by the next card arriving was marked tried and never refreshed again. In a
 * real run 3 John 1:2 sat in NLT while everything around it moved to NKJV.
 * An abort is not a failure, so it must leave no trace.
 */
export function useCardVersionSync() {
  const cards = useSuggestionStore((s) => s.cards);
  const retextCard = useSuggestionStore((s) => s.retextCard);
  const bibleVersion = useConfigStore((s) => s.bibleVersion);
  const failed = useRef<Set<string>>(new Set());
  const inFlight = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (!bibleVersion) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();

    const stale = cards.filter(
      (card) => card.version?.toUpperCase() !== bibleVersion.toUpperCase(),
    );

    void (async () => {
      for (const card of stale) {
        const key = `${card.id}:${bibleVersion}`;
        if (failed.current.has(key) || inFlight.current.has(key)) {
          continue;
        }
        inFlight.current.add(key);

        const { book, chapter, verse, verseEnd } = card.reference;
        const last =
          verseEnd != null && verseEnd > verse
            ? Math.min(verseEnd, verse + MAX_RANGE_VERSES - 1)
            : verse;

        try {
          const parts: string[] = [];
          for (let v = verse; v <= last; v += 1) {
            const row = await fetchBibleJson<LookupResponse>(
              lookupPath(book, chapter, v, bibleVersion),
              controller.signal,
            );
            if (typeof row.text === "string" && row.text) {
              parts.push(row.text);
            }
          }
          if (!cancelled && parts.length > 0) {
            retextCard(card.id, parts.join(" "), bibleVersion);
          }
        } catch {
          // An abort means the deck changed under us — another suggestion
          // arrived — and this card simply has not been tried yet. Only a real
          // failure is remembered, or a card could be skipped for ever.
          if (!controller.signal.aborted) {
            failed.current.add(key);
          }
        } finally {
          inFlight.current.delete(key);
        }
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [cards, bibleVersion, retextCard]);
}
