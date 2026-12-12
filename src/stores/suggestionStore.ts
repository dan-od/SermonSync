/**
 * Suggestion deck store (SS-004 scaffold).
 *
 * Holds the chronological deck of scripture suggestion cards emitted by the
 * 4-stage matching pipeline. The WebSocket bridge feeds suggestions here;
 * projector actions remain owned by the projector store.
 */
import { create } from "zustand";

import type { PipelineStage, SidecarSuggestionsEvent, SuggestionCard, SuggestionStatus } from "../types/state";

interface SuggestionStore {
  cards: SuggestionCard[];
  setCards: (cards: SuggestionCard[]) => void;
  retextCard: (id: string, text: string, version: string) => void;
  retractProvisional: (passage: { book: string; chapter: number; verse: number }) => void;
  addCard: (card: SuggestionCard) => void;
  addCards: (cards: SuggestionCard[]) => void;
  ingestSuggestions: (event: SidecarSuggestionsEvent, themes?: string[]) => void;
  togglePin: (id: string) => void;
  updateStatus: (id: string, status: SuggestionStatus) => void;
  editReference: (id: string, card: Partial<SuggestionCard>) => void;
  dismiss: (id: string) => void;
  clear: () => void;
}

const MAX_DECK_SIZE = 20;

function stageOrFallback(value: number): PipelineStage {
  if (value === 0 || value === 1 || value === 2 || value === 3 || value === 4) {
    return value;
  }
  return 4;
}

function cardKey(card: Pick<SuggestionCard, "reference" | "version">) {
  return `${card.reference.book}:${card.reference.chapter}:${card.reference.verse}:${card.version}`;
}

/**
 * SS-081: does `candidate` name a verse that `card` already covers?
 *
 * A preacher who announces "Luke 6:13 to 24" and then reads verse 17 out of it
 * produces both a range card and a single-verse card for the same passage. The
 * second is not new information — it is part of the first — so it merges into
 * the range rather than splitting the operator's attention across two cards for
 * one reading. Only this direction: a range arriving later is a genuinely wider
 * passage and keeps its own card.
 */
function isInsideRange(
  card: Pick<SuggestionCard, "reference" | "version">,
  candidate: Pick<SuggestionCard, "reference" | "version">,
) {
  const end = card.reference.verseEnd;
  if (end == null || end <= card.reference.verse) {
    return false;
  }
  if (candidate.reference.verseEnd != null) {
    return false;
  }
  return (
    card.version === candidate.version
    && card.reference.book === candidate.reference.book
    && card.reference.chapter === candidate.reference.chapter
    && candidate.reference.verse >= card.reference.verse
    && candidate.reference.verse <= end
  );
}

function mergeCards(existing: SuggestionCard[], incoming: SuggestionCard[]) {
  const deck = existing.map((card) => ({
    ...card,
    createdAt: card.createdAt ?? Date.now(),
    pinned: card.pinned ?? false,
  }));
  const newCards: SuggestionCard[] = [];

  for (const candidate of incoming) {
    const next = {
      ...candidate,
      createdAt: candidate.createdAt ?? Date.now(),
      pinned: candidate.pinned ?? false,
    };
    const key = cardKey(next);
    let index = deck.findIndex((card) => cardKey(card) === key);
    if (index === -1) {
      // No card for this exact verse — but a range card may already cover it.
      index = deck.findIndex((card) => isInsideRange(card, next));
      if (index !== -1) {
        // Keep the range card as it stands (its reference and text describe
        // the whole passage) and simply bring it back to the top.
        const [range] = deck.splice(index, 1);
        newCards.push(range);
        continue;
      }
      newCards.push(next);
      continue;
    }

    const current = deck[index];
    const winner =
      next.confidence >= current.confidence
        ? {
            ...current,
            ...next,
            pinned: current.pinned,
            status: current.status,
            createdAt: current.createdAt ?? next.createdAt,
          }
        : current;
    // SS-082: provisional only while every sighting of this passage was. The
    // flag has to clear whichever card won the confidence comparison above,
    // or a passage a final confirmed could still be retracted later.
    const merged = {
      ...winner,
      provisional: Boolean(current.provisional && next.provisional),
    };

    // SS-080: a card already in the deck comes back to the top rather than
    // being updated where it sits. Preachers return to a passage minutes
    // later, and the fixture has such a reading — Ezekiel 36:25 and :26
    // recapped some three minutes on. Before this the second mention changed
    // nothing an operator could see: the card stayed buried under whatever
    // had arrived since, which reads as the reference having been missed.
    // The deck is rendered in array order, so moving it is the whole fix.
    // createdAt stays the first sighting, since it is the card's age.
    deck.splice(index, 1);
    newCards.push(merged);
  }

  return [...newCards, ...deck].slice(0, MAX_DECK_SIZE);
}

export const useSuggestionStore = create<SuggestionStore>((set) => ({
  cards: [],

  setCards: (cards) =>
    set({
      cards: mergeCards([], cards),
    }),

  // TODO(Dee): dedupe by reference, keep highest confidence (see orchestrator).
  addCard: (card) => set((s) => ({ cards: mergeCards(s.cards, [card]) })),

  addCards: (incoming) => set((s) => ({ cards: mergeCards(s.cards, incoming) })),

  ingestSuggestions: (event, themes = []) =>
    set((s) => {
      const now = Date.now();
      const incoming = event.results.map<SuggestionCard>((result) => ({
        id: `${result.book}-${result.chapter}-${result.verse}-${result.stage}`,
        reference: {
          book: result.book,
          chapter: result.chapter,
          verse: result.verse,
          verseEnd: result.verse_end ?? null,
        },
        text: result.text,
        confidence: result.confidence,
        pipelineStage: stageOrFallback(result.stage),
        status: "pending",
        version: result.version,
        themes,
        createdAt: now,
        pinned: false,
        provisional: result.provisional ?? false,
      }));
      return { cards: mergeCards(s.cards, incoming) };
    }),

  togglePin: (id) =>
    set((s) => ({
      cards: s.cards.map((card) => (card.id === id ? { ...card, pinned: !card.pinned } : card)),
    })),

  updateStatus: (id, status) =>
    set((s) => ({
      cards: s.cards.map((c) => (c.id === id ? { ...c, status } : c)),
    })),

  // TODO(Dee): validate reference against the Bible API before applying.
  editReference: (id, patch) =>
    set((s) => ({
      cards: s.cards.map((c) =>
        c.id === id ? { ...c, ...patch, status: "edited" } : c,
      ),
    })),

  dismiss: (id) =>
    set((s) => ({
      cards: s.cards.filter((card) => card.id !== id),
    })),

  /**
   * SS-081b: replace a card's text with the same passage in another version.
   *
   * The sidecar renders every suggestion in its own active version, which is
   * not necessarily the one the operator has chosen in the panel — a card could
   * read KJV while the panel was set to NIV, and sending it live put KJV on the
   * screen. The deck re-reads the passage instead of re-matching it, so the
   * reference, confidence and stage are untouched.
   */
  retextCard: (id, text, version) =>
    set((s) => ({
      cards: s.cards.map((card) => (card.id === id ? { ...card, text, version } : card)),
    })),

  /**
   * SS-082: drop a provisional card no final confirmed.
   *
   * Matched by passage, not by id: the sidecar never sees the deck's ids, and
   * not by version either, since the operator may have switched translation
   * since the card arrived. A card that is pinned, sent or edited stays — once
   * the operator has acted on a suggestion, removing it from under them is
   * worse than leaving a reference they can dismiss themselves.
   */
  retractProvisional: ({ book, chapter, verse }) =>
    set((s) => ({
      cards: s.cards.filter(
        (card) =>
          !(
            card.provisional === true
            && card.status === "pending"
            && !card.pinned
            && card.reference.book === book
            && card.reference.chapter === chapter
            && card.reference.verse === verse
          ),
      ),
    })),

  clear: () => set({ cards: [] }),
}));
