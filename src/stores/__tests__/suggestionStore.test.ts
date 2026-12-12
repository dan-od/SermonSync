import { beforeEach, describe, expect, it } from "vitest";

import { useSuggestionStore } from "../suggestionStore";

describe("suggestionStore", () => {
  beforeEach(() => {
    useSuggestionStore.getState().clear();
  });

  it("deduplicates by reference and keeps higher confidence", () => {
    const store = useSuggestionStore.getState();

    store.addCard({
      id: "a",
      reference: { book: "John", chapter: 3, verse: 16 },
      text: "low",
      confidence: 0.5,
      pipelineStage: 2,
      status: "pending",
      version: "KJV",
      themes: [],
    });

    store.addCard({
      id: "b",
      reference: { book: "John", chapter: 3, verse: 16 },
      text: "high",
      confidence: 0.9,
      pipelineStage: 3,
      status: "pending",
      version: "KJV",
      themes: [],
    });

    const state = useSuggestionStore.getState();
    expect(state.cards).toHaveLength(1);
    expect(state.cards[0].text).toBe("high");
  });

  it("brings a repeated reference back to the top of the deck (SS-080)", () => {
    const store = useSuggestionStore.getState();
    const card = (id: string, book: string, chapter: number, verse: number) => ({
      id,
      reference: { book, chapter, verse },
      text: id,
      confidence: 0.95,
      pipelineStage: 0 as const,
      status: "pending" as const,
      version: "KJV",
      themes: [],
    });

    // A passage is read, then others arrive and bury it.
    store.addCard(card("ezekiel-25", "Ezekiel", 36, 25));
    store.addCards([card("later-a", "John", 3, 16), card("later-b", "Romans", 8, 28)]);

    const refs = useSuggestionStore.getState().cards.map((c) => c.reference.book);
    expect(refs).toEqual(["John", "Romans", "Ezekiel"]);

    // The preacher comes back to it minutes later: same card, now on top,
    // and not a second copy of it.
    store.addCard(card("ezekiel-25-again", "Ezekiel", 36, 25));

    const after = useSuggestionStore.getState().cards;
    expect(after).toHaveLength(3);
    expect(after[0].reference).toEqual({ book: "Ezekiel", chapter: 36, verse: 25 });
  });

  it("keeps a repeat's first sighting as the card's age (SS-080)", () => {
    const store = useSuggestionStore.getState();
    const base = {
      reference: { book: "Luke", chapter: 11, verse: 1 },
      text: "and it came to pass",
      confidence: 0.95,
      pipelineStage: 0 as const,
      status: "pending" as const,
      version: "KJV",
      themes: [],
    };

    store.addCard({ ...base, id: "first", createdAt: 1_000 });
    store.addCard({ ...base, id: "repeat", createdAt: 500_000 });

    const cards = useSuggestionStore.getState().cards;
    expect(cards).toHaveLength(1);
    expect(cards[0].createdAt).toBe(1_000);
  });

  it("ingests sidecar suggestions and applies themes", () => {
    useSuggestionStore.getState().ingestSuggestions(
      {
        type: "suggestions",
        sentence: "test",
        results: [
          {
            reference: "John 3:16",
            book: "John",
            chapter: 3,
            verse: 16,
            text: "For God so loved the world",
            version: "KJV",
            confidence: 0.87,
            confidence_pct: 87,
            stage: 7,
            source_stages: [1, 2],
          },
        ],
      },
      ["SALVATION"],
    );

    const [card] = useSuggestionStore.getState().cards;
    expect(card.pipelineStage).toBe(4);
    expect(card.themes).toEqual(["SALVATION"]);
  });

  it("preserves the sidecar ranking order for an incoming batch", () => {
    useSuggestionStore.getState().ingestSuggestions({
      type: "suggestions",
      sentence: "sample",
      results: [
        {
          reference: "John 3:16",
          book: "John",
          chapter: 3,
          verse: 16,
          text: "first-ranked",
          version: "KJV",
          confidence: 0.91,
          confidence_pct: 91,
          stage: 2,
          source_stages: [2],
        },
        {
          reference: "Acts 1:8",
          book: "Acts",
          chapter: 1,
          verse: 8,
          text: "second-ranked",
          version: "KJV",
          confidence: 0.72,
          confidence_pct: 72,
          stage: 2,
          source_stages: [2],
        },
      ],
    });

    expect(useSuggestionStore.getState().cards.map((card) => card.text)).toEqual(["first-ranked", "second-ranked"]);
  });

  it("keeps newest suggestions at top and allows pinning", () => {
    const store = useSuggestionStore.getState();

    store.addCard({
      id: "older",
      reference: { book: "Acts", chapter: 1, verse: 8 },
      text: "older",
      confidence: 0.8,
      pipelineStage: 2,
      status: "pending",
      version: "KJV",
      themes: [],
      createdAt: 100,
      pinned: false,
    });

    store.addCard({
      id: "newer",
      reference: { book: "John", chapter: 3, verse: 16 },
      text: "newer",
      confidence: 0.8,
      pipelineStage: 2,
      status: "pending",
      version: "KJV",
      themes: [],
      createdAt: 200,
      pinned: false,
    });

    expect(useSuggestionStore.getState().cards[0].id).toBe("newer");

    store.togglePin("older");
    const pinned = useSuggestionStore.getState().cards.find((card) => card.id === "older");
    expect(pinned?.pinned).toBe(true);
  });

  it("removes dismissed cards and caps the deck at 20 cards", () => {
    const store = useSuggestionStore.getState();
    const cards = Array.from({ length: 21 }, (_, index) => ({
      id: `card-${index}`,
      reference: { book: "John", chapter: 3, verse: index + 1 },
      text: `verse ${index + 1}`,
      confidence: 0.8,
      pipelineStage: 2 as const,
      status: "pending" as const,
      version: "KJV",
      themes: [],
      createdAt: index,
    }));

    store.addCards(cards);

    expect(useSuggestionStore.getState().cards).toHaveLength(20);
    store.dismiss("card-20");
    expect(useSuggestionStore.getState().cards.some((card) => card.id === "card-20")).toBe(false);
  });

  it("merges a single verse into a range card that already covers it (SS-081)", () => {
    const store = useSuggestionStore.getState();

    store.addCard({
      id: "range",
      reference: { book: "Luke", chapter: 6, verse: 13, verseEnd: 24 },
      text: "And when it was day, he called unto him his disciples",
      confidence: 0.95,
      pipelineStage: 0,
      status: "pending",
      version: "KJV",
      themes: [],
    });

    // The preacher reads verse 17 out of the range he just announced.
    store.addCard({
      id: "inside",
      reference: { book: "Luke", chapter: 6, verse: 17, verseEnd: null },
      text: "And he came down with them, and stood in the plain",
      confidence: 0.95,
      pipelineStage: 0,
      status: "pending",
      version: "KJV",
      themes: [],
    });

    const cards = useSuggestionStore.getState().cards;
    expect(cards).toHaveLength(1);
    expect(cards[0].id).toBe("range");
    expect(cards[0].reference.verseEnd).toBe(24);
  });

  it("keeps a verse outside the range, and a wider range, as their own cards (SS-081)", () => {
    const store = useSuggestionStore.getState();
    const base = {
      text: "…",
      confidence: 0.95,
      pipelineStage: 0 as const,
      status: "pending" as const,
      version: "KJV",
      themes: [],
    };

    store.addCard({ ...base, id: "range", reference: { book: "Luke", chapter: 6, verse: 13, verseEnd: 24 } });
    // Just past the end of the range.
    store.addCard({ ...base, id: "outside", reference: { book: "Luke", chapter: 6, verse: 25, verseEnd: null } });
    // Same chapter, different version.
    store.addCard({ ...base, id: "other-version", version: "NKJV", reference: { book: "Luke", chapter: 6, verse: 17, verseEnd: null } });
    const cards = useSuggestionStore.getState().cards;
    expect(cards).toHaveLength(3);
    expect(cards.map((c) => c.id).sort()).toEqual(["other-version", "outside", "range"]);
  });

  it("widens a range card when the same passage is re-announced longer (SS-081)", () => {
    const store = useSuggestionStore.getState();
    const base = {
      text: "…",
      confidence: 0.95,
      pipelineStage: 0 as const,
      status: "pending" as const,
      version: "KJV",
      themes: [],
    };

    store.addCard({ ...base, id: "range", reference: { book: "Luke", chapter: 6, verse: 13, verseEnd: 24 } });
    // Same starting verse, so this is the same card rather than a second one —
    // the operator wants one Luke 6:13 card, reading as far as it now goes.
    store.addCard({ ...base, id: "wider", reference: { book: "Luke", chapter: 6, verse: 13, verseEnd: 30 } });

    const cards = useSuggestionStore.getState().cards;
    expect(cards).toHaveLength(1);
    expect(cards[0].reference.verseEnd).toBe(30);
  });
});

describe("provisional suggestions (SS-082)", () => {
  const result = (
    verse: number,
    provisional: boolean,
    extra: Partial<{ verse_end: number; confidence: number }> = {},
  ) => ({
    reference: `John 3:${verse}`,
    book: "John",
    chapter: 3,
    verse,
    text: `verse ${verse}`,
    version: "KJV",
    confidence: extra.confidence ?? 0.95,
    confidence_pct: 95,
    stage: 0,
    source_stages: [0],
    provisional,
    ...(extra.verse_end ? { verse_end: extra.verse_end } : {}),
  });

  const ingest = (...results: ReturnType<typeof result>[]) =>
    useSuggestionStore.getState().ingestSuggestions({
      type: "suggestions",
      sentence: "test",
      results,
    });

  beforeEach(() => {
    useSuggestionStore.getState().clear();
  });

  it("marks a card raised from interim text", () => {
    ingest(result(16, true));
    expect(useSuggestionStore.getState().cards[0].provisional).toBe(true);
  });

  it("takes back a provisional card no final confirmed", () => {
    ingest(result(16, true));
    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 16 });
    expect(useSuggestionStore.getState().cards).toHaveLength(0);
  });

  it("clears the mark when a final raises the same passage", () => {
    ingest(result(16, true));
    ingest(result(16, false));

    const cards = useSuggestionStore.getState().cards;
    expect(cards).toHaveLength(1);
    expect(cards[0].provisional).toBe(false);

    // A retraction that arrives late must not take a confirmed card away.
    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 16 });
    expect(useSuggestionStore.getState().cards).toHaveLength(1);
  });

  it("clears the mark even when the confirming card loses the confidence test", () => {
    // The merge keeps whichever sighting scored higher, so the flag has to be
    // settled separately — otherwise a confirmed card stays retractable.
    ingest(result(16, true));
    ingest(result(16, false, { confidence: 0.85 }));
    expect(useSuggestionStore.getState().cards[0].provisional).toBe(false);
  });

  it("leaves a card the operator has already acted on", () => {
    ingest(result(16, true));
    const [card] = useSuggestionStore.getState().cards;
    useSuggestionStore.getState().updateStatus(card.id, "sent");

    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 16 });
    expect(useSuggestionStore.getState().cards).toHaveLength(1);
  });

  it("leaves a pinned card alone", () => {
    ingest(result(16, true));
    const [card] = useSuggestionStore.getState().cards;
    useSuggestionStore.getState().togglePin(card.id);

    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 16 });
    expect(useSuggestionStore.getState().cards).toHaveLength(1);
  });

  it("leaves a card that never was provisional", () => {
    ingest(result(16, false));
    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 16 });
    expect(useSuggestionStore.getState().cards).toHaveLength(1);
  });

  it("only takes back the passage named", () => {
    ingest(result(16, true), result(17, true));
    useSuggestionStore.getState().retractProvisional({ book: "John", chapter: 3, verse: 17 });

    const cards = useSuggestionStore.getState().cards;
    expect(cards.map((c) => c.reference.verse)).toEqual([16]);
  });
});
