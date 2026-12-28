import type { ProjectorSlide } from "../../types/state";

/**
 * SS-088: one internal concept that receives "show this verse" and "clear".
 * Everything that can display a verse — the projector window today, a browser
 * source, ProPresenter, OBS, a text file — becomes an adapter behind this.
 */

export type OutputTargetStatus = "connected" | "unreachable" | "disabled";

export interface OutputTargetState {
  id: string;
  name: string;
  enabled: boolean;
  status: OutputTargetStatus;
  lastError: string | null;
  /** Unix ms of the last successful show/clear, for the status bar. */
  lastSentAt: number | null;
}

/**
 * The spec's `show(reference, text, version, verse_end)` as one object.
 *
 * `slide` is a projector-only passthrough and every other adapter ignores it.
 * The projector accepts more than a verse — an operator can edit the slide's
 * text before sending, and song and media slides travel the same action — so
 * reducing what it is given to four strings would lose the operator's edit.
 * The four fields below are what a target that only understands text reads.
 */
export interface OutputVerse {
  reference: string;
  text: string;
  version: string;
  verseEnd?: number | null;
  /** Projector-only: the exact slide the operator built. */
  slide?: ProjectorSlide;
  /** Projector-only: `sendLive`'s reveal flag (force the feed back to live). */
  reveal?: boolean;
}

export interface OutputTarget {
  readonly id: string;
  readonly name: string;
  enabled: boolean;
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  /** Never throws — a target reports its own trouble through its state. */
  status(): OutputTargetState;
  show(verse: OutputVerse): Promise<void>;
  clear(): Promise<void>;
}

/** `"John 3:16"`, or `"John 3:16-18"` for a range. */
export function referenceLabel(slide: ProjectorSlide): string {
  const { book, chapter, verse, verseEnd } = slide.reference;
  const base = `${book} ${chapter}:${verse}`;
  return verseEnd && verseEnd > verse ? `${base}-${verseEnd}` : base;
}

export function verseFromSlide(slide: ProjectorSlide, reveal = false): OutputVerse {
  return {
    reference: referenceLabel(slide),
    text: slide.text,
    version: slide.version,
    verseEnd: slide.reference.verseEnd ?? null,
    slide,
    reveal,
  };
}

/**
 * The reverse of `verseFromSlide`, for a caller that only has the spec's four
 * fields (a future target pushing a verse back in, say). A reference that does
 * not parse keeps its whole text as the book so nothing is silently dropped.
 */
export function slideFromVerse(verse: OutputVerse): ProjectorSlide {
  if (verse.slide) return verse.slide;
  const match = /^(.*?)\s+(\d+):(\d+)(?:-(\d+))?$/.exec(verse.reference.trim());
  const reference = match
    ? {
      book: match[1],
      chapter: Number(match[2]),
      verse: Number(match[3]),
      verseEnd: match[4] ? Number(match[4]) : (verse.verseEnd ?? null),
    }
    : { book: verse.reference, chapter: 0, verse: 0, verseEnd: verse.verseEnd ?? null };
  return { reference, text: verse.text, version: verse.version };
}
