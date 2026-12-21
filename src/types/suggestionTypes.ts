// ---------------------------------------------------------------------------
// Scripture suggestions
// ---------------------------------------------------------------------------

export interface ScriptureReference {
  book: string;
  chapter: number;
  verse: number;
  /**
   * SS-081: last verse of a range ("Luke 6:13-24"), absent or null for a
   * single verse. The card shows the range, opening it highlights the whole
   * span, and only the *first* verse goes on air — twelve verses do not fit
   * on a slide.
   */
  verseEnd?: number | null;
}

/** Which pipeline stage produced a suggestion (1=Trie … 4=Neural). */
/** 0 = explicitly spoken reference ("John 3:16"); 1–4 = matcher stages. */
export type PipelineStage = 0 | 1 | 2 | 3 | 4;

export type SuggestionStatus = "pending" | "sent" | "dismissed" | "edited";

export interface SuggestionCard {
  id: string;
  reference: ScriptureReference;
  text: string;
  /** 0.0 - 1.0 */
  confidence: number;
  pipelineStage: PipelineStage;
  status: SuggestionStatus;
  /** e.g. "ENGLISHNKJ" */
  version: string;
  /** theme/context labels, e.g. ["DIVINE SALVATION", "ETERNAL HOPE"] */
  themes: string[];
  /** epoch ms at ingest/creation time; used for chronological deck ordering */
  createdAt?: number;
  pinned?: boolean;
  /**
   * SS-082: raised from interim transcription text and not yet confirmed by a
   * final. Only a still-provisional card can be retracted, so a card the
   * operator has pinned, sent or edited is never taken away under them.
   */
  provisional?: boolean;
}
