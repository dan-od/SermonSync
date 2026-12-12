// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@tauri-apps/api/core", () => ({ convertFileSrc: (path: string) => path, invoke: vi.fn() }));

import { SuggestionCardView } from "../suggestionDeck/SuggestionCard";
import { useConfigStore } from "../../stores/configStore";
import type { SuggestionCard } from "../../types/state";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const card = {
  id: "c1",
  reference: { book: "Luke", chapter: 11, verse: 1, verseEnd: null, version: "NKJV" },
  text: "And it came to pass, that, as he was praying in a certain place",
  confidence: 0.95,
  themes: [],
  status: "new",
  pinned: false,
  source: "spoken",
} as unknown as SuggestionCard;

describe("one-click behaviour on suggestion cards (SS-081)", () => {
  let container: HTMLDivElement;
  let root: Root;
  let previewed: SuggestionCard[];
  let sentLive: SuggestionCard[];

  beforeEach(() => {
    previewed = [];
    sentLive = [];
    useConfigStore.setState({ slideClickAction: "preview" });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const render = () => act(() => root.render(
    <SuggestionCardView
      card={card}
      previewReference={null}
      onPreview={(c) => { previewed.push(c); }}
      onSendLive={(c) => { sentLive.push(c); }}
      onEdit={vi.fn()}
      onTogglePin={vi.fn()}
      onDismiss={vi.fn()}
    />,
  ));

  const cardEl = () => container.querySelector("article")!;

  it("previews on a single click by default", () => {
    // Sending to the screen should take a deliberate second action unless the
    // operator has asked otherwise.
    expect(useConfigStore.getState().slideClickAction).toBe("preview");
    render();

    act(() => { cardEl().click(); });

    expect(previewed).toHaveLength(1);
    expect(sentLive).toHaveLength(0);
  });

  it("still sends live on a double click in preview mode", () => {
    render();

    act(() => {
      cardEl().dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    });

    expect(sentLive).toHaveLength(1);
  });

  it("sends live on a single click once the operator chooses Live", () => {
    act(() => { useConfigStore.getState().setSlideClickAction("live"); });
    render();

    act(() => { cardEl().click(); });

    expect(sentLive).toHaveLength(1);
    expect(previewed).toHaveLength(0);
  });

  it("keeps the choice in the persisted config, not component state", () => {
    // The operator sets this once; it has to survive a relaunch, and the
    // scripture panel and the deck have to read the same value.
    act(() => { useConfigStore.getState().setSlideClickAction("live"); });
    expect(useConfigStore.getState().slideClickAction).toBe("live");

    act(() => { useConfigStore.getState().setSlideClickAction("preview"); });
    expect(useConfigStore.getState().slideClickAction).toBe("preview");
  });
});
