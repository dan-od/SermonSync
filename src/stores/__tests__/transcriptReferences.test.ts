import { beforeEach, describe, expect, it } from "vitest";

import { useTranscriptionStore } from "../transcriptionStore";
import { useScriptureNavigatorStore } from "../scriptureNavigatorStore";

const finalEvent = (
  text: string,
  references?: { reference: string; start: number; end: number }[],
  timestamp = 1_700_000_000,
) => ({
  type: "transcription" as const,
  text,
  timestamp,
  is_final: true,
  confidence: 0.9,
  language: "en",
  ...(references ? { references } : {}),
});

describe("transcript references (SS-081)", () => {
  beforeEach(() => {
    useTranscriptionStore.getState().reset();
  });

  it("keeps the canonical reference and what was heard", () => {
    useTranscriptionStore.getState().ingestTranscription(
      finalEvent("so turn to Luke 11-1 with me", [{ reference: "Luke 11:1", start: 11, end: 20 }]),
    );

    const [item] = useTranscriptionStore.getState().timeline;
    expect(item.references).toEqual([
      { reference: "Luke 11:1", raw: "Luke 11-1", start: 11, end: 20 },
    ]);
  });

  it("carries references through sentence assembly", () => {
    // The sentence replaces the fragment rows. Without carrying the spans the
    // chips would show for about a second and then disappear.
    useTranscriptionStore.getState().ingestTranscription(
      finalEvent("turn to Luke 11-1", [{ reference: "Luke 11:1", start: 8, end: 17 }]),
    );
    useTranscriptionStore.getState().ingestTranscription(finalEvent("and read it with me"));

    useTranscriptionStore.getState().ingestSentence({
      type: "sentence",
      text: "turn to Luke 11-1 and read it with me",
      timestamp: 1_700_000_001,
      context: [],
    });

    const [item] = useTranscriptionStore.getState().timeline;
    expect(item.text).toBe("turn to Luke 11-1 and read it with me");
    expect(item.references).toEqual([
      { reference: "Luke 11:1", raw: "Luke 11-1", start: 8, end: 17 },
    ]);
  });

  it("re-anchors a reference whose position moved in the sentence", () => {
    useTranscriptionStore.getState().ingestTranscription(
      finalEvent("Luke 11-1", [{ reference: "Luke 11:1", start: 0, end: 9 }]),
    );

    useTranscriptionStore.getState().ingestSentence({
      type: "sentence",
      text: "now please turn to Luke 11-1 and follow",
      timestamp: 1_700_000_002,
      context: [],
    });

    const [item] = useTranscriptionStore.getState().timeline;
    expect(item.references?.[0]).toEqual({
      reference: "Luke 11:1",
      raw: "Luke 11-1",
      start: 19,
      end: 28,
    });
    expect(item.text.slice(19, 28)).toBe("Luke 11-1");
  });

  it("drops a reference the assembled sentence no longer contains", () => {
    // Whisper can re-transcribe a final differently as it assembles. A span
    // that cannot be found again is dropped rather than left pointing at
    // whatever happens to sit at those offsets.
    useTranscriptionStore.getState().ingestTranscription(
      finalEvent("Luke 11-1", [{ reference: "Luke 11:1", start: 0, end: 9 }]),
    );

    useTranscriptionStore.getState().ingestSentence({
      type: "sentence",
      text: "Luke chapter eleven verse one",
      timestamp: 1_700_000_003,
      context: [],
    });

    expect(useTranscriptionStore.getState().timeline[0].references).toEqual([]);
  });

  it("has no references when the sidecar sends none", () => {
    useTranscriptionStore.getState().ingestTranscription(finalEvent("just talking here"));
    expect(useTranscriptionStore.getState().timeline[0].references).toEqual([]);
  });
});

describe("scriptureNavigatorStore (SS-081)", () => {
  beforeEach(() => {
    useScriptureNavigatorStore.getState().reset();
  });

  it("re-requests the same reference so clicking a card twice re-centres it", () => {
    const { openReference } = useScriptureNavigatorStore.getState();

    openReference({ book: "Luke", chapter: 11, verse: 1 });
    const first = useScriptureNavigatorStore.getState().request;
    openReference({ book: "Luke", chapter: 11, verse: 1 });
    const second = useScriptureNavigatorStore.getState().request;

    expect(first).not.toBe(second);
    expect(second?.verse).toBe(1);
  });

  it("only treats a forward range as a range", () => {
    const { openReference } = useScriptureNavigatorStore.getState();

    openReference({ book: "Luke", chapter: 6, verse: 13, verseEnd: 24 });
    expect(useScriptureNavigatorStore.getState().request?.verseEnd).toBe(24);

    openReference({ book: "Luke", chapter: 6, verse: 13, verseEnd: 13 });
    expect(useScriptureNavigatorStore.getState().request?.verseEnd).toBeNull();

    openReference({ book: "Luke", chapter: 6, verse: 13 });
    expect(useScriptureNavigatorStore.getState().request?.verseEnd).toBeNull();
  });

  it("clears a request once the panel has acted on it", () => {
    const { openReference, clearRequest } = useScriptureNavigatorStore.getState();

    openReference({ book: "Luke", chapter: 11, verse: 1 });
    clearRequest();

    expect(useScriptureNavigatorStore.getState().request).toBeNull();
  });
});
