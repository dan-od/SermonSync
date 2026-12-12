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
    const index = deck.findIndex((card) => cardKey(card) === key);
    if (index === -1) {
      newCards.push(next);
      continue;
    }

    const current = deck[index];
    const merged =
      next.confidence >= current.confidence
        ? {
            ...current,
            ...next,
            pinned: current.pinned,
            status: current.status,
            createdAt: current.createdAt ?? next.createdAt,
          }
        : current;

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
        },
        text: result.text,
        confidence: result.confidence,
        pipelineStage: stageOrFallback(result.stage),
        status: "pending",
        version: result.version,
        themes,
        createdAt: now,
        pinned: false,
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

  clear: () => set({ cards: [] }),
}));
