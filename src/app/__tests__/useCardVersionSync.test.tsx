// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { fetchBibleJson } = vi.hoisted(() => ({
  fetchBibleJson: vi.fn<(path: string, signal?: AbortSignal) => Promise<unknown>>(),
}));
vi.mock("../../components/Library/Scriptures/bibleApi", () => ({ fetchBibleJson }));

import { useCardVersionSync } from "../useCardVersionSync";
import { useSuggestionStore } from "../../stores/suggestionStore";
import { useConfigStore } from "../../stores/configStore";
import type { SidecarSuggestionsEvent } from "../../types/state";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Probe() {
  useCardVersionSync();
  const cards = useSuggestionStore((s) => s.cards);
  return (
    <>
      <span data-testid="count">{cards.length}</span>
      <span data-testid="text">{cards[0]?.text ?? ""}</span>
      <span data-testid="version">{cards[0]?.version ?? ""}</span>
    </>
  );
}

const SUGGESTION = {
  type: "suggestions",
  sentence: "John chapter three verse sixteen",
  results: [
    {
      reference: "John 3:16",
      book: "John",
      chapter: 3,
      verse: 16,
      text: "For God so loved the world (KJV)",
      confidence: 0.95,
      stage: 0,
      version: "KJV",
    },
  ],
} as unknown as SidecarSuggestionsEvent;

describe("SS-083: a card is shown before its version is re-read", () => {
  let container: HTMLDivElement;
  let root: ReturnType<typeof createRoot>;

  beforeEach(() => {
    fetchBibleJson.mockReset();
    useSuggestionStore.setState({ cards: [] });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const read = (id: string) =>
    container.querySelector(`[data-testid="${id}"]`)?.textContent ?? "";

  /**
   * The deck must not wait on the SS-081b re-read. A suggestion is the operator's
   * cue that a reference was spoken, and the whole point of the latency work is
   * the moment it becomes visible; re-reading the passage in the panel's own
   * translation is a correction that can land afterwards. This pins the ordering
   * so a future `await` in front of the card cannot creep in unnoticed.
   */
  it("renders the card with the sidecar's text while the lookup is still in flight", async () => {
    useConfigStore.setState({ bibleVersion: "ENGLISHNKJ" });
    // A lookup that never settles: the card must appear regardless.
    fetchBibleJson.mockReturnValue(new Promise(() => {}));

    await act(async () => {
      root.render(<Probe />);
    });
    await act(async () => {
      useSuggestionStore.getState().ingestSuggestions(SUGGESTION);
    });

    expect(read("count")).toBe("1");
    expect(read("text")).toBe("For God so loved the world (KJV)");
    expect(read("version")).toBe("KJV");
    expect(fetchBibleJson).toHaveBeenCalled();
  });

  it("replaces the text once the re-read lands", async () => {
    useConfigStore.setState({ bibleVersion: "ENGLISHNKJ" });
    fetchBibleJson.mockResolvedValue({ text: "For God so loved the world (NKJV)" });

    await act(async () => {
      root.render(<Probe />);
    });
    await act(async () => {
      useSuggestionStore.getState().ingestSuggestions(SUGGESTION);
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(read("text")).toBe("For God so loved the world (NKJV)");
    expect(read("version")).toBe("ENGLISHNKJ");
  });

  it("does not look the passage up at all when the versions already agree", async () => {
    useConfigStore.setState({ bibleVersion: "KJV" });

    await act(async () => {
      root.render(<Probe />);
    });
    await act(async () => {
      useSuggestionStore.getState().ingestSuggestions(SUGGESTION);
    });

    expect(read("count")).toBe("1");
    expect(read("text")).toBe("For God so loved the world (KJV)");
    expect(fetchBibleJson).not.toHaveBeenCalled();
  });
});
