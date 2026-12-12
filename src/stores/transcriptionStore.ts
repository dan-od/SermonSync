/**
 * Transcription store (SS-004 completion).
 *
 * Owns streaming transcription fragments, finalized sentence events, and the
 * timeline rendered by the desktop console.
 */
import { create } from "zustand";

import type {
  SidecarContextUpdateEvent,
  SidecarSentenceEvent,
  SidecarTranscriptionEvent,
  TranscriptionEvent,
  TranscriptionState,
  TranscriptItem,
  TranscriptReferenceSpan,
} from "../types/state";

const MAX_EVENTS = 100;
const MAX_TIMELINE_ITEMS = 20;

// Timeline row ids added by ingestTranscription since the last assembled
// sentence, so ingestSentence can replace them instead of duplicating a row
// for the same speech once punctuation/silence finalizes it.
let pendingFragmentIds: string[] = [];
/**
 * SS-081: references found in the fragments that a sentence will replace.
 *
 * ingestSentence removes those fragment items and puts one sentence item in
 * their place. Stage 0 reports its spans per final, so without carrying them
 * the reference chips would appear for a second and then vanish as the sentence
 * arrived — which reads as a bug rather than as assembly. They are re-anchored
 * against the sentence text by looking for the raw wording again, since the
 * fragment offsets mean nothing once the text has been rejoined.
 */
let pendingFragmentReferences: TranscriptReferenceSpan[] = [];

/** Re-anchor carried spans against `text`, dropping any that are not in it. */
function reanchorReferences(text: string, spans: TranscriptReferenceSpan[]): TranscriptReferenceSpan[] {
  const anchored: TranscriptReferenceSpan[] = [];
  let searchFrom = 0;
  for (const span of spans) {
    if (!span.raw) continue;
    const start = text.indexOf(span.raw, searchFrom);
    if (start === -1) continue;
    anchored.push({ ...span, start, end: start + span.raw.length });
    // Carry on past this one so a reference repeated in the sentence does not
    // anchor twice to the same place.
    searchFrom = start + span.raw.length;
  }
  return anchored;
}

interface TranscriptionStore extends TranscriptionState {
  seedTimeline: (items: TranscriptItem[]) => void;
  addManualTimelineItem: (text: string, matches?: string[]) => void;
  ingestTranscription: (event: SidecarTranscriptionEvent) => void;
  ingestSentence: (event: SidecarSentenceEvent, matches?: string[]) => void;
  setThemes: (event: SidecarContextUpdateEvent) => void;
  clear: () => void;
  reset: () => void;
}

const initialState: TranscriptionState = {
  events: [],
  timeline: [],
  latestPartial: "",
  contextWindow: [],
  themes: [],
  themeConfidence: 0,
};

/**
 * SS-077: the sidecar stamps every event with Python's `time.time()` — epoch
 * *seconds* — while `Date.now()` and the manual-entry path give milliseconds.
 * Feeding seconds to `new Date()` put the whole transcript in January 1970 and
 * collapsed every entry onto the same displayed clock time, which is what made
 * the timeline look like it was skipping words. Epoch seconds are ~1.7e9 and
 * epoch ms ~1.7e12, so the units are unambiguous at any plausible date.
 */
function formatTimestamp(epochSecondsOrMs: number) {
  const ms = epochSecondsOrMs < 1e12 ? epochSecondsOrMs * 1000 : epochSecondsOrMs;
  return new Date(ms).toLocaleTimeString("en-GB", { hour12: false });
}

function mapTranscriptionEvent(event: SidecarTranscriptionEvent): TranscriptionEvent {
  return {
    id: `tx-${event.timestamp}-${Math.random().toString(16).slice(2, 8)}`,
    timestamp: event.timestamp,
    text: event.text,
    type: "speech",
    confidence: event.confidence,
    isFinal: event.is_final,
    language: event.language,
    latencyMs: event.latency_ms,
  };
}

function clampEvents(events: TranscriptionEvent[]) {
  return events.slice(-MAX_EVENTS);
}

function clampTimeline(items: TranscriptItem[]) {
  return items.slice(0, MAX_TIMELINE_ITEMS);
}

export const useTranscriptionStore = create<TranscriptionStore>((set) => ({
  ...initialState,

  seedTimeline: (timeline) => set({ timeline: clampTimeline(timeline) }),

  addManualTimelineItem: (text, matches = []) =>
    set((s) => {
      const now = Date.now();
      const nextItem: TranscriptItem = {
        id: `manual-${now}`,
        timestamp: formatTimestamp(now),
        speaker: "Manual Override",
        text,
        matches,
      };
      return { timeline: clampTimeline([nextItem, ...s.timeline]) };
    }),

  ingestTranscription: (event) =>
    set((s) => {
      const mapped = mapTranscriptionEvent(event);
      let nextTimeline = s.timeline;
      if (event.is_final && event.text.trim()) {
        pendingFragmentIds.push(mapped.id);
        // SS-081: SS-080 reports where in this final each reference was said.
        // The raw wording is captured here, while the offsets still refer to
        // this text, so it survives sentence assembly.
        const references = (event.references ?? [])
          .map((ref) => ({
            reference: ref.reference,
            raw: event.text.slice(ref.start, ref.end),
            start: ref.start,
            end: ref.end,
          }))
          .filter((ref) => ref.raw.length > 0);
        pendingFragmentReferences.push(...references);
        nextTimeline = clampTimeline([
          {
            id: mapped.id,
            timestamp: formatTimestamp(event.timestamp),
            speaker: "Resident Minister",
            text: event.text,
            matches: [],
            references,
          },
          ...s.timeline,
        ]);
      }
      return {
        events: clampEvents([...s.events, mapped]),
        timeline: nextTimeline,
        latestPartial: event.is_final ? "" : event.text,
      };
    }),

  ingestSentence: (event, matches = []) =>
    set((s) => {
      const fragmentIds = new Set(pendingFragmentIds);
      pendingFragmentIds = [];
    pendingFragmentReferences = [];
      const carriedReferences = pendingFragmentReferences;
      pendingFragmentReferences = [];
      const baseTimeline = fragmentIds.size > 0 ? s.timeline.filter((item) => !fragmentIds.has(item.id)) : s.timeline;

      const nextItem: TranscriptItem = {
        id: `sentence-${event.timestamp}-${Math.random().toString(16).slice(2, 8)}`,
        timestamp: formatTimestamp(event.timestamp),
        speaker: "Resident Minister",
        text: event.text,
        matches,
        references: reanchorReferences(event.text, carriedReferences),
      };

      const sentenceEvent: TranscriptionEvent = {
        id: `sentence-event-${event.timestamp}-${Math.random().toString(16).slice(2, 8)}`,
        timestamp: event.timestamp,
        text: event.text,
        type: "speech",
        confidence: 1,
        isFinal: true,
        context: event.context,
      };

      return {
        timeline: clampTimeline([nextItem, ...baseTimeline]),
        events: clampEvents([...s.events, sentenceEvent]),
        latestPartial: "",
        contextWindow: event.context,
      };
    }),

  setThemes: (event) => set({ themes: event.themes, themeConfidence: event.confidence }),

  clear: () => {
    pendingFragmentIds = [];
    pendingFragmentReferences = [];
    set({ events: [], timeline: [], latestPartial: "", contextWindow: [] });
  },

  reset: () => {
    pendingFragmentIds = [];
    pendingFragmentReferences = [];
    set({ ...initialState });
  },
}));
