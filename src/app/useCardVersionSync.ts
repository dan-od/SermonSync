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
 * verse at all when something is about to go on screen. `attempted` holds the
 * card/version pairs already tried so a 404 from a versification gap does not
 * spin.
 */
export function useCardVersionSync() {
  const cards = useSuggestionStore((s) => s.cards);
  const retextCard = useSuggestionStore((s) => s.retextCard);
  const bibleVersion = useConfigStore((s) => s.bibleVersion);
  const attempted = useRef<Set<string>>(new Set());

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
        if (attempted.current.has(key)) {
          continue;
        }
        attempted.current.add(key);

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
          // Versification gap or the API being unavailable: keep the text the
          // card arrived with rather than blanking a card about to go live.
        }
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [cards, bibleVersion, retextCard]);
}
