import { describe, expect, it } from "vitest";

import { parseCanonicalReference, segmentTranscriptText } from "../transcriptSegments";

describe("segmentTranscriptText (SS-081)", () => {
  const span = (reference: string, raw: string, start: number) => ({
    reference,
    raw,
    start,
    end: start + raw.length,
  });

  it("returns the line untouched when nothing was matched", () => {
    expect(segmentTranscriptText("turn with me please", undefined)).toEqual([
      { kind: "text", value: "turn with me please" },
    ]);
    expect(segmentTranscriptText("turn with me please", [])).toEqual([
      { kind: "text", value: "turn with me please" },
    ]);
  });

  it("splits the matched wording out, keeping what was heard", () => {
    const text = "so turn to Luke 11-1 with me";
    const segments = segmentTranscriptText(text, [span("Luke 11:1", "Luke 11-1", 11)]);

    expect(segments).toEqual([
      { kind: "text", value: "so turn to " },
      { kind: "reference", value: "Luke 11-1", span: span("Luke 11:1", "Luke 11-1", 11) },
      { kind: "text", value: " with me" },
    ]);
  });

  it("handles a reference at the very start and the very end", () => {
    expect(segmentTranscriptText("Luke 11-1 says", [span("Luke 11:1", "Luke 11-1", 0)])).toEqual([
      { kind: "reference", value: "Luke 11-1", span: span("Luke 11:1", "Luke 11-1", 0) },
      { kind: "text", value: " says" },
    ]);
    expect(segmentTranscriptText("read Luke 11-1", [span("Luke 11:1", "Luke 11-1", 5)])).toEqual([
      { kind: "text", value: "read " },
      { kind: "reference", value: "Luke 11-1", span: span("Luke 11:1", "Luke 11-1", 5) },
    ]);
  });

  it("orders spans by position whatever order the parser reported them in", () => {
    const text = "John 3-16 and Romans 8-28";
    const segments = segmentTranscriptText(text, [
      span("Romans 8:28", "Romans 8-28", 14),
      span("John 3:16", "John 3-16", 0),
    ]);

    expect(segments.map((segment) => segment.kind)).toEqual(["reference", "text", "reference"]);
    expect(segments[0]).toMatchObject({ value: "John 3-16" });
    expect(segments[2]).toMatchObject({ value: "Romans 8-28" });
  });

  it("drops a span that does not fit the text rather than mis-marking it", () => {
    // A re-anchored span that no longer matches, or a clipped one from an
    // earlier fragment: a chip over the wrong words is worse than no chip.
    const text = "short line";
    expect(segmentTranscriptText(text, [span("Luke 11:1", "Luke 11-1", 40)])).toEqual([
      { kind: "text", value: "short line" },
    ]);
    expect(segmentTranscriptText(text, [{ reference: "Luke 11:1", raw: "x", start: 5, end: 2 }])).toEqual([
      { kind: "text", value: "short line" },
    ]);
  });

  it("keeps the first of two overlapping spans", () => {
    const text = "Luke 11-1-2 here";
    const segments = segmentTranscriptText(text, [
      span("Luke 11:1", "Luke 11-1", 0),
      span("Luke 11:2", "11-1-2", 5),
    ]);

    expect(segments).toEqual([
      { kind: "reference", value: "Luke 11-1", span: span("Luke 11:1", "Luke 11-1", 0) },
      { kind: "text", value: "-2 here" },
    ]);
  });
});

describe("parseCanonicalReference (SS-081)", () => {
  it("reads a single verse", () => {
    expect(parseCanonicalReference("Luke 11:1")).toEqual({
      book: "Luke",
      chapter: 11,
      verse: 1,
      verseEnd: null,
    });
  });

  it("reads a range, with either kind of dash", () => {
    expect(parseCanonicalReference("Luke 6:13-14")).toEqual({
      book: "Luke",
      chapter: 6,
      verse: 13,
      verseEnd: 14,
    });
    expect(parseCanonicalReference("Luke 6:13–24")).toEqual({
      book: "Luke",
      chapter: 6,
      verse: 13,
      verseEnd: 24,
    });
  });

  it("keeps a numbered book's number with the book", () => {
    // Splitting on the first space would give book "1" and lose Corinthians.
    expect(parseCanonicalReference("1 Corinthians 2:9")).toEqual({
      book: "1 Corinthians",
      chapter: 2,
      verse: 9,
      verseEnd: null,
    });
    expect(parseCanonicalReference("Song of Solomon 2:1")).toEqual({
      book: "Song of Solomon",
      chapter: 2,
      verse: 1,
      verseEnd: null,
    });
  });

  it("ignores a range that does not run forwards", () => {
    expect(parseCanonicalReference("Luke 6:13-13")?.verseEnd).toBeNull();
    expect(parseCanonicalReference("Luke 6:13-2")?.verseEnd).toBeNull();
  });

  it("returns null for anything that is not a reference", () => {
    expect(parseCanonicalReference("")).toBeNull();
    expect(parseCanonicalReference("Luke")).toBeNull();
    expect(parseCanonicalReference("Luke 11")).toBeNull();
  });
});
