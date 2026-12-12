// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@tauri-apps/api/core", () => ({ convertFileSrc: (path: string) => path, invoke: vi.fn() }));

import { TranscriptTimelinePanel } from "../TranscriptTimelinePanel";
import { rangeExtraCount, rangeLabel, referenceLabel } from "../suggestionDeck/suggestionDeckUtils";
import { useScriptureNavigatorStore } from "../../stores/scriptureNavigatorStore";
import type { SuggestionCard, TranscriptItem } from "../../types/state";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const item = (overrides: Partial<TranscriptItem>): TranscriptItem => ({
  id: "t1",
  timestamp: "10:15:02",
  speaker: "Resident Minister",
  text: "so turn to Luke 11-1 with me",
  matches: [],
  references: [{ reference: "Luke 11:1", raw: "Luke 11-1", start: 11, end: 20 }],
  ...overrides,
});

describe("transcript reference chip (SS-081)", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    useScriptureNavigatorStore.getState().reset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const render = (items: TranscriptItem[]) => act(() => root.render(
    <TranscriptTimelinePanel items={items} onAddManualTranscript={vi.fn()} />,
  ));

  const chip = () => [...container.querySelectorAll<HTMLButtonElement>("button")]
    .find((button) => button.textContent === "Luke 11:1");

  it("shows the canonical reference in place of the raw wording", () => {
    render([item({})]);

    expect(chip()).not.toBeUndefined();
    // The rest of the line is still there, with the misheard words removed from
    // the running text.
    expect(container.textContent).toContain("so turn to");
    expect(container.textContent).toContain("with me");
  });

  it("keeps what was actually heard on hover", () => {
    // The transcript is a record of what was said. Rewriting it outright would
    // hide a mishearing instead of showing that it was understood.
    render([item({})]);

    expect(chip()?.title).toBe('Heard as "Luke 11-1"');
  });

  it("opens the reference in the scriptures panel when clicked", () => {
    render([item({})]);

    act(() => { chip()!.click(); });

    expect(useScriptureNavigatorStore.getState().request).toMatchObject({
      book: "Luke",
      chapter: 11,
      verse: 1,
      verseEnd: null,
    });
  });

  it("opens a range chip across its whole span", () => {
    render([item({
      text: "read Luke 6-13 to 24 for me",
      references: [{ reference: "Luke 6:13-24", raw: "Luke 6-13 to 24", start: 5, end: 20 }],
    })]);

    const rangeChip = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent === "Luke 6:13-24");
    act(() => { rangeChip!.click(); });

    expect(useScriptureNavigatorStore.getState().request).toMatchObject({
      book: "Luke",
      chapter: 6,
      verse: 13,
      verseEnd: 24,
    });
  });

  it("does not hijack typing in the transcript inject box", () => {
    // The arrow keys move the verse selection, but only from inside the
    // scripture panel. An operator typing a correction into the transcript must
    // keep their arrow keys.
    render([item({})]);

    const input = container.querySelector("input, textarea") as HTMLElement | null;
    expect(input).not.toBeNull();

    act(() => {
      input!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      input!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });

    // Nothing was opened in the scriptures panel by those presses.
    expect(useScriptureNavigatorStore.getState().request).toBeNull();
  });

  it("leaves a line with no references as plain text", () => {
    render([item({ text: "good morning everyone", references: [] })]);

    expect(container.textContent).toContain("good morning everyone");
    expect(chip()).toBeUndefined();
  });
});

describe("range card labels (SS-081)", () => {
  const card = (verse: number, verseEnd: number | null): SuggestionCard => ({
    id: "c1",
    reference: { book: "Luke", chapter: 6, verse, verseEnd, version: "NKJV" },
    text: "And when it was day, he called unto him his disciples",
    confidence: 0.95,
    themes: [],
    status: "new",
    pinned: false,
    source: "spoken",
  } as unknown as SuggestionCard);

  it("titles a range with both ends", () => {
    expect(rangeLabel(card(13, 24))).toBe("Luke 6:13–24");
    expect(rangeExtraCount(card(13, 24))).toBe(11);
  });

  it("titles a single verse unchanged", () => {
    expect(rangeLabel(card(13, null))).toBe("Luke 6:13");
    expect(rangeExtraCount(card(13, null))).toBe(0);
  });

  it("keeps the identity label on the verse that goes live", () => {
    // Preview and live highlighting compare against this. A range title here
    // would stop a range card from ever showing as live, since only its first
    // verse is sent.
    expect(referenceLabel(card(13, 24))).toBe("Luke 6:13");
  });
});
