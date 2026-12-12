// ---------------------------------------------------------------------------
// Transcription
// ---------------------------------------------------------------------------

export type TranscriptionEventType = "speech" | "worship" | "silence";

export interface TranscriptionEvent {
  id: string;
  /** epoch ms */
  timestamp: number;
  text: string;
  type: TranscriptionEventType;
  /** 0.0 - 1.0 */
  confidence: number;
  isFinal?: boolean;
  language?: string;
  latencyMs?: number;
  context?: string[];
}

/**
 * SS-081: a scripture reference Stage 0 found inside a transcript line.
 *
 * `reference` is SS-080's canonical form ("Luke 11:1"); `raw` is the text as it
 * was actually heard ("Luke 11-1"), kept because the transcript is a record of
 * what was said and the operator may need to see the difference. `start`/`end`
 * index into the item's own `text`.
 */
export interface TranscriptReferenceSpan {
  reference: string;
  raw: string;
  start: number;
  end: number;
}

export interface TranscriptItem {
  id: string;
  timestamp: string;
  speaker: string;
  text: string;
  matches: string[];
  references?: TranscriptReferenceSpan[];
}

export interface TranscriptionState {
  events: TranscriptionEvent[];
  timeline: TranscriptItem[];
  latestPartial: string;
  contextWindow: string[];
  themes: string[];
  themeConfidence: number;
}
