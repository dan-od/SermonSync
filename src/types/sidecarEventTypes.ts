// ---------------------------------------------------------------------------
// Sidecar websocket payloads
// ---------------------------------------------------------------------------

export interface SidecarAckEvent {
  type: "ack";
  message: string;
}

export interface SidecarAudioLevelEvent {
  type: "audio_level";
  rms: number;
  peak: number;
}

export interface SidecarVadStateEvent {
  type: "vad_state";
  is_speech: boolean;
  confidence: number;
}

export interface SidecarAudioStateChangeEvent {
  type: "state_change";
  state: "silence" | "speech" | "worship";
  confidence: number;
}

export interface SidecarAudioErrorEvent {
  type: "audio_error";
  error: string;
  detail: string;
}

export interface SidecarTranscriptionEvent {
  type: "transcription";
  text: string;
  timestamp: number;
  is_final: boolean;
  confidence: number;
  language?: string;
  latency_ms?: number;
  /**
   * SS-080: scripture references Stage 0 found in this final, each with the
   * canonical form ("Luke 6:13-14") and the character span it occupies in
   * `text`. The raw transcript is never rewritten — the span is there so the
   * UI can mark it up. Present only on finals that name a verse.
   */
  references?: TranscriptionReference[];
}

export interface TranscriptionReference {
  reference: string;
  start: number;
  end: number;
}

export interface SidecarSentenceEvent {
  type: "sentence";
  text: string;
  timestamp: number;
  context: string[];
}

export interface SidecarSuggestionResult {
  reference: string;
  book: string;
  chapter: number;
  verse: number;
  /**
   * SS-080 sends this for a range ("Luke 6:13-24"); null for a single verse.
   * It has been in the payload since spoken_matcher started clamping ranges —
   * the UI simply never read it.
   */
  verse_end?: number | null;
  text: string;
  version: string;
  confidence: number;
  confidence_pct: number;
  stage: number;
  source_stages: number[];
  /**
   * SS-082: raised from interim (not yet revised) transcription text and not
   * yet confirmed by a final. Sent on every result, `false` included — the
   * deck merges an incoming card over the one it holds, so a final's card has
   * to carry `false` explicitly to clear an earlier `true`.
   */
  provisional?: boolean;
}

export interface SidecarSuggestionsEvent {
  type: "suggestions";
  sentence: string;
  results: SidecarSuggestionResult[];
}

/**
 * SS-082: a provisional suggestion no final confirmed. Identified by passage
 * rather than by card id, because the sidecar never sees the deck's ids, and
 * without the version, which the operator may have switched since.
 */
export interface SidecarSuggestionRetractedEvent {
  type: "suggestion_retracted";
  reference: string;
  book: string;
  chapter: number;
  verse: number;
  reason: string;
}

export interface SidecarContextUpdateEvent {
  type: "context_update";
  themes: string[];
  confidence: number;
}

export interface StageMetrics {
  avg_ms: number;
  last_ms: number;
  max_ms: number;
  errors: number;
  healthy: boolean;
}

export interface SidecarSystemStatusEvent {
  type: "system_status";
  uptime_seconds: number;
  latency_ms: number;
  latency_age_ms?: number | null;
  latency_avg_ms: number;
  latency_peak_ms: number;
  /**
   * SS-080: speech end -> text on screen. `latency_ms` is measured from the
   * *first* audio in the chunk, so it includes the whole chunk length; these
   * start where the speaker stopped. Optional because an older sidecar does
   * not send them.
   */
  speech_to_text_ms?: number | null;
  speech_to_text_avg_ms?: number | null;
  status: "idle" | "stable" | "degraded" | "alert";
  alert: boolean;
  pipeline_stages_healthy: boolean[];
  stages: Record<string, StageMetrics>;
}

/**
 * Dev-only live-feed test harness (SS-072): a file or YouTube URL is playing
 * through the live pipeline instead of the microphone.
 */
export interface SidecarTestFeedEvent {
  type: "test_feed";
  state: "idle" | "loading" | "playing" | "draining" | "stopped" | "error";
  title: string | null;
  source: string | null;
  /** Seconds into the source media. */
  position: number;
  start: number;
  end: number | null;
  speed: number;
  label?: string | null;
  captions?: string | null;
  run_dir?: string | null;
  report?: string | null;
  error?: string | null;
  /** Total length of the source media, seconds. */
  duration?: number | null;
  seeks?: number;
  last_seek?: { from: number; to: number } | null;
  /** References the matcher suggested during this run (SS-075). */
  markers?: TestFeedDetectedMarker[];
}

/** A reference the matcher suggested during a feed, at the source position it was broadcast. */
export interface TestFeedDetectedMarker {
  time: number;
  reference: string;
  confidence: number;
}

/** A caption line of a test-feed source (dev-only, SS-072). */
export interface TestFeedCue {
  start: number;
  end: number;
  text: string;
}

/** A scripture reference spoken in a test-feed source's captions. */
export interface TestFeedMarker {
  time: number;
  reference: string;
  caption_text: string;
}

/** POST /api/audio/test-feed/prepare: what the seek bar needs to draw a source. */
export interface TestFeedSourceInfo {
  source: string;
  title: string;
  duration: number | null;
  captions: string | null;
  cues: TestFeedCue[];
  markers: TestFeedMarker[];
}

export type SidecarWsEvent =
  | SidecarTestFeedEvent
  | SidecarAckEvent
  | SidecarAudioLevelEvent
  | SidecarVadStateEvent
  | SidecarAudioStateChangeEvent
  | SidecarAudioErrorEvent
  | SidecarTranscriptionEvent
  | SidecarSentenceEvent
  | SidecarSuggestionsEvent
  | SidecarSuggestionRetractedEvent
  | SidecarContextUpdateEvent
  | SidecarSystemStatusEvent;
