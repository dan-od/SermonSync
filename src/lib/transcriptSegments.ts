import type { TranscriptReferenceSpan } from "../types/state";

/**
 * SS-081: split a transcript line into plain text and the references found in
 * it, so the Ingestion Timeline can show a chip where a verse was named.
 *
 * Pure, and separate from the component, because the interesting part is the
 * edge cases rather than the markup: Stage 0's spans arrive in whatever order
 * the parser produced them, a reference may begin in an earlier fragment and so
 * be clipped, and a sentence that has been re-anchored can in principle carry a
 * span that no longer fits the text. Anything that does not land cleanly is
 * dropped rather than rendered at the wrong offset — a chip over the wrong
 * words is worse than no chip.
 */
export type TranscriptSegment =
  | { kind: "text"; value: string }
  | { kind: "reference"; value: string; span: TranscriptReferenceSpan };

export function segmentTranscriptText(
  text: string,
  references: TranscriptReferenceSpan[] | undefined,
): TranscriptSegment[] {
  if (!text) {
    return [];
  }
  if (!references || references.length === 0) {
    return [{ kind: "text", value: text }];
  }

  const usable = references
    .filter((span) => (
      Number.isInteger(span.start)
      && Number.isInteger(span.end)
      && span.start >= 0
      && span.end <= text.length
      && span.end > span.start
    ))
    .sort((a, b) => a.start - b.start);

  const segments: TranscriptSegment[] = [];
  let cursor = 0;

  for (const span of usable) {
    // Overlapping spans: keep the first and skip the rest, since rendering
    // both would double some of the words.
    if (span.start < cursor) {
      continue;
    }
    if (span.start > cursor) {
      segments.push({ kind: "text", value: text.slice(cursor, span.start) });
    }
    segments.push({ kind: "reference", value: text.slice(span.start, span.end), span });
    cursor = span.end;
  }

  if (cursor < text.length) {
    segments.push({ kind: "text", value: text.slice(cursor) });
  }

  return segments;
}

/**
 * Split SS-080's canonical reference string back into its parts.
 *
 * The sidecar sends the reference as text ("Luke 6:13-14", "1 Corinthians
 * 2:9"), which is what the chip displays, but opening it in the Scriptures
 * panel needs the book, chapter and verse separately. Book names can contain a
 * leading number and a space, so the split is anchored on the chapter:verse at
 * the end rather than on the first space.
 */
export function parseCanonicalReference(
  reference: string,
): { book: string; chapter: number; verse: number; verseEnd: number | null } | null {
  const match = /^(.+?)\s+(\d+):(\d+)(?:\s*[-–]\s*(\d+))?$/.exec(reference.trim());
  if (!match) {
    return null;
  }
  const [, book, chapter, verse, verseEnd] = match;
  const end = verseEnd ? Number(verseEnd) : null;
  const start = Number(verse);
  return {
    book,
    chapter: Number(chapter),
    verse: start,
    verseEnd: end != null && end > start ? end : null,
  };
}
