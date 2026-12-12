// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useCardVersionSync } from "../../app/useCardVersionSync";
import { useConfigStore } from "../configStore";
import { useSuggestionStore } from "../suggestionStore";
import type { SuggestionCard } from "../../types/state";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function card(partial: Partial<SuggestionCard> = {}): SuggestionCard {
  return {
    id: "c1",
    reference: { book: "Luke", chapter: 11, verse: 4 },
    text: "And forgive us our sins — KJV wording",
    confidence: 0.95,
    pipelineStage: 0,
    status: "pending",
    version: "KJV",
    themes: [],
    ...partial,
  };
}

function Harness() {
  useCardVersionSync();
  return null;
}

describe("card version sync (SS-081b)", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    useSuggestionStore.setState({ cards: [] });
    useConfigStore.setState({ bibleVersion: "NIV" });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  const settle = async (times = 6) => {
    for (let i = 0; i < times; i += 1) {
      await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
    }
  };

  it("re-reads a card that arrived in another version", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ text: "Forgive us our sins — NIV wording", version: "NIV" }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    )));
    useSuggestionStore.setState({ cards: [card()] });

    await act(async () => root.render(<Harness />));
    await settle();

    const updated = useSuggestionStore.getState().cards[0];
    expect(updated.version).toBe("NIV");
    expect(updated.text).toContain("NIV wording");
  });

  it("asks for every verse of a range and joins them", async () => {
    const seen: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL) => {
      const url = String(input);
      seen.push(url);
      const verse = new URL(url, "http://x").searchParams.get("verse");
      return new Response(
        JSON.stringify({ text: `verse ${verse}`, version: "NIV" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }));
    useSuggestionStore.setState({
      cards: [card({ reference: { book: "Luke", chapter: 11, verse: 2, verseEnd: 4 } })],
    });

    await act(async () => root.render(<Harness />));
    await settle();

    // A range must not silently shrink to its first verse on a version change.
    expect(seen.filter((u) => u.includes("/api/bible/lookup"))).toHaveLength(3);
    expect(useSuggestionStore.getState().cards[0].text).toBe("verse 2 verse 3 verse 4");
  });

  it("keeps the original text when the verse is missing from that version", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ detail: "verse not found" }),
      { status: 404, headers: { "Content-Type": "application/json" } },
    )));
    useSuggestionStore.setState({ cards: [card()] });

    await act(async () => root.render(<Harness />));
    await settle();

    // Blanking a card that is about to go on screen is the worse failure.
    const kept = useSuggestionStore.getState().cards[0];
    expect(kept.text).toContain("KJV wording");
    expect(kept.version).toBe("KJV");
  });

  it("still refreshes a card whose first fetch was cut short by a new card", async () => {
    // The regression, found in a live run: every arriving suggestion re-runs
    // the effect and aborts the request in flight. Marking a card as tried
    // before fetching meant an aborted card was never retried — 3 John 1:2 sat
    // in NLT while every card around it moved to NKJV.
    let release: (() => void) | null = null;
    const firstCallBlocked = new Promise<void>((resolve) => { release = resolve; });
    let calls = 0;

    vi.stubGlobal("fetch", vi.fn(async () => {
      calls += 1;
      if (calls === 1) {
        // Hold the first request open, then fail it the way an abort does.
        await firstCallBlocked;
        const error = new Error("aborted");
        error.name = "AbortError";
        throw error;
      }
      return new Response(
        JSON.stringify({ text: "refreshed wording", version: "NIV" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }));

    useSuggestionStore.setState({ cards: [card()] });
    await act(async () => root.render(<Harness />));
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });

    // A second suggestion lands, which re-runs the effect and aborts the first.
    act(() => {
      useSuggestionStore.setState({ cards: [card(), card({ id: "c2" })] });
    });
    act(() => { release?.(); });
    await settle();

    // Both cards end up in the chosen version; neither is stranded.
    const cards = useSuggestionStore.getState().cards;
    expect(cards.every((c) => c.version === "NIV")).toBe(true);
    expect(cards.every((c) => c.text === "refreshed wording")).toBe(true);
  });

  it("leaves a card already in the chosen version alone", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    useSuggestionStore.setState({ cards: [card({ version: "NIV" })] });

    await act(async () => root.render(<Harness />));
    await settle();

    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
