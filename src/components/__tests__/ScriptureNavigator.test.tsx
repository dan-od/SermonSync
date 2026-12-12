// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@tauri-apps/api/core", () => ({ convertFileSrc: (path: string) => path, invoke: vi.fn() }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ open: vi.fn() }));

import { LocalLibraryPanel } from "../LocalLibraryPanel";
import type { LibraryNavigationHandler } from "../Library/types";
import { useScriptureNavigatorStore } from "../../stores/scriptureNavigatorStore";
import { useConfigStore } from "../../stores/configStore";
import { useSongStore } from "../../stores/songStore";
import type { ProjectorSlide } from "../../types/state";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** Two chapters so boundary crossing can be exercised. John 3 ends at 3. */
const BOOK_PAYLOAD = {
  version: "TEST",
  book: { name: "John", abbreviation: "Jn", testament: "NT", position: 1 },
  chapters: [
    {
      number: 2,
      verses: [
        { verse: 10, text: "thou hast kept the good wine until now" },
        { verse: 11, text: "This beginning of miracles did Jesus" },
      ],
    },
    {
      number: 3,
      verses: [
        { verse: 1, text: "There was a man of the Pharisees" },
        { verse: 2, text: "The same came to Jesus by night" },
        { verse: 3, text: "Except a man be born again" },
      ],
    },
  ],
};

/** A second translation that has no John 3:3 — the versification case. */
const SHORT_PAYLOAD = {
  ...BOOK_PAYLOAD,
  version: "SHORT",
  chapters: [
    BOOK_PAYLOAD.chapters[0],
    { number: 3, verses: BOOK_PAYLOAD.chapters[1].verses.slice(0, 2) },
  ],
};

describe("scripture navigator (SS-081)", () => {
  let container: HTMLDivElement;
  let root: Root;
  let navigate: LibraryNavigationHandler | null = null;
  let sentLive: ProjectorSlide[] = [];
  let previewed: ProjectorSlide[] = [];

  beforeEach(() => {
    navigate = null;
    sentLive = [];
    previewed = [];
    useScriptureNavigatorStore.getState().reset();
    // selectBible writes the chosen version to the config store, which persists
    // across tests in this file; without this a later test starts on whichever
    // version the previous one picked.
    useConfigStore.setState({ bibleVersion: "TEST", slideClickAction: "preview" });
    useSongStore.setState({ songs: [], initialized: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    // jsdom has no scrollIntoView; every verse row gets a spy via the prototype.
    (Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn();

    vi.stubGlobal("fetch", vi.fn(async (input: string | URL) => {
      const url = String(input);
      const body = url.includes("/api/bible/versions")
        ? {
          versions: [
            { abbreviation: "TEST", name: "Test Bible", available: true, verse_count: 5 },
            { abbreviation: "SHORT", name: "Short Bible", available: true, verse_count: 4 },
          ],
        }
        : url.includes("/api/bible/books")
          ? { books: [BOOK_PAYLOAD.book] }
          : url.includes("/api/bible/book")
            ? (url.includes("SHORT") ? SHORT_PAYLOAD : BOOK_PAYLOAD)
            : {};
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  /**
   * Re-render with whatever is currently on air. The panel learns what is live
   * from this prop, exactly as App.tsx feeds it, and a version switch has to
   * know whether the open reference was live in order to re-send it.
   */
  const render = async () => {
    const live = sentLive.at(-1);
    const liveLabel = live
      ? `${live.reference.book} ${live.reference.chapter}:${live.reference.verse}`
      : null;
    await act(async () => root.render(
      <LocalLibraryPanel
        activeTab="scriptures"
        onActiveTabChange={vi.fn()}
        previewReference={null}
        liveReference={liveLabel}
        onPreviewSlide={(slide) => { previewed.push(slide); }}
        onSendLive={(slide) => { sentLive.push(slide); }}
        onNavigationHandlerChange={(handler) => { navigate = handler; }}
        onSelectedScriptureChange={vi.fn()}
        onSelectedSongChange={vi.fn()}
        searchQuery=""
        searchMode="words"
        onPreviewMedia={vi.fn()}
        onSendMedia={vi.fn()}
      />,
    ));
  };

  /** Let the panel's deferred effects and fetches settle. */
  const settle = async (times = 10) => {
    for (let attempt = 0; attempt < times; attempt += 1) {
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    }
  };

  const verseRow = (text: string) => [...container.querySelectorAll<HTMLButtonElement>("button")]
    .find((button) => button.textContent?.includes(text));

  it("opens the chapter a card asks for and centres its verse", async () => {
    await render();
    await settle();

    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 2 });
    });
    await settle();

    const row = verseRow("The same came to Jesus by night");
    expect(row).not.toBeUndefined();
    // The whole chapter is listed, not just the matched verse — otherwise
    // there is nothing to centre it in and nothing to read on into.
    expect(verseRow("There was a man of the Pharisees")).not.toBeUndefined();
    expect(verseRow("Except a man be born again")).not.toBeUndefined();
    expect(row!.scrollIntoView).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
  });

  it("centres verse 1 the same way, with no special casing", async () => {
    // Nothing sits above verse 1, so `block: "center"` simply leaves it at the
    // top — there is no padding trick to go wrong.
    await render();
    await settle();

    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const row = verseRow("There was a man of the Pharisees");
    expect(row!.scrollIntoView).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
  });

  it("previews on one click and sends live on two", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const row = verseRow("The same came to Jesus by night")!;
    await act(async () => row.click());
    expect(previewed.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    expect(sentLive).toHaveLength(0);

    await act(async () => row.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })));
    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
  });

  it("sends live on a single click once the operator chooses Live", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const liveToggle = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent === "Live")!;
    expect(liveToggle).not.toBeUndefined();
    await act(async () => liveToggle.click());

    const row = verseRow("The same came to Jesus by night")!;
    const previewedBefore = previewed.length;
    await act(async () => row.click());

    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    expect(previewed).toHaveLength(previewedBefore);
    // And it is the shared setting, so the deck behaves the same way.
    expect(useConfigStore.getState().slideClickAction).toBe("live");
  });

  it("marks the Live option so one-click-live cannot be mistaken for the safe setting", async () => {
    await render();
    await settle();

    const toggle = (text: string) => [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent === text)!;

    // Preview First is the pressed option to begin with.
    expect(toggle("Preview First").getAttribute("aria-pressed")).toBe("true");
    expect(toggle("Live").getAttribute("aria-pressed")).toBe("false");

    await act(async () => toggle("Live").click());

    expect(toggle("Live").getAttribute("aria-pressed")).toBe("true");
    expect(toggle("Preview First").getAttribute("aria-pressed")).toBe("false");
    // The active Live option uses the error colour, not the ordinary accent,
    // so the dangerous mode does not look like the safe one.
    expect(toggle("Live").style.background).toContain("--color-error");
    expect(toggle("Preview First").style.background).not.toContain("--color-error");
  });

  it("still previews on a single click in the default mode", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const row = verseRow("The same came to Jesus by night")!;
    await act(async () => row.click());

    expect(previewed.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    expect(sentLive).toHaveLength(0);
  });

  it("steps into the next chapter instead of wrapping to verse 1", async () => {
    await render();
    await settle();
    act(() => {
      // Last verse of John 2.
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 2, verse: 11 });
    });
    await settle();

    expect(navigate).not.toBeNull();
    await act(async () => { navigate!(1); });
    await settle(3);

    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 1 });
  });

  it("steps back into the last verse of the previous chapter", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    await act(async () => { navigate!(-1); });
    await settle(3);

    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 2, verse: 11 });
  });

  it("stops at the end of the book rather than rolling into the next one", async () => {
    await render();
    await settle();
    act(() => {
      // Last verse of the last chapter in the payload.
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 3 });
    });
    await settle();

    const sentBefore = sentLive.length;
    await act(async () => { navigate!(1); });
    await settle(3);

    expect(sentLive).toHaveLength(sentBefore);
  });

  it("marks every verse of a range card's span", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1, verseEnd: 2 });
    });
    await settle();

    const inRange = verseRow("There was a man of the Pharisees")!;
    const alsoInRange = verseRow("The same came to Jesus by night")!;
    const outOfRange = verseRow("Except a man be born again")!;

    // The banded verses are styled; the one past the end is not.
    expect(outOfRange.style.background).toBe("transparent");
    expect([inRange.style.background, alsoInRange.style.background]).not.toContain("transparent");
  });

  it("moves the preview selection with the arrow keys", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const row = verseRow("There was a man of the Pharisees")!;
    await act(async () => {
      row.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    });

    expect(previewed.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    expect(sentLive).toHaveLength(0);
  });

  it("carries a live reference into the version the operator picks", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 2 });
    });
    await settle();

    // Put it on air, then switch translation.
    const row = verseRow("The same came to Jesus by night")!;
    await act(async () => row.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })));
    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    await render();
    await settle(2);

    const shortVersion = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent?.includes("Short Bible"))!;
    await act(async () => shortVersion.click());
    await settle();

    // Same verse, new translation — and the place was not thrown away.
    expect(sentLive).toHaveLength(2);
    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 2 });
    expect(sentLive.at(-1)?.version).toBe("SHORT");

    // And the panel still shows the chapter. Picking a version writes it to
    // the config store, which re-runs the catalog load; left unguarded that
    // cleared the selection a moment after the switch carried it over, so the
    // live send alone is not enough to prove the feature works.
    await settle(4);
    expect(verseRow("The same came to Jesus by night")).not.toBeUndefined();
    expect(verseRow("There was a man of the Pharisees")).not.toBeUndefined();
  });

  it("keeps the old version live when the verse is missing, and says so", async () => {
    await render();
    await settle();
    act(() => {
      // John 3:3 exists in TEST but not in SHORT.
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 3 });
    });
    await settle();

    const row = verseRow("Except a man be born again")!;
    await act(async () => row.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })));
    const liveBefore = sentLive.length;
    await render();
    await settle(2);

    const shortVersion = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent?.includes("Short Bible"))!;
    await act(async () => shortVersion.click());
    await settle();

    // Nothing new went on air: clearing the output because a lookup failed
    // would be a blank screen mid service.
    expect(sentLive).toHaveLength(liveBefore);
    expect(container.textContent).toContain("is not in SHORT");
    expect(container.textContent).toContain("still live");
  });

  // SS-081b -----------------------------------------------------------------

  it("marks the live verse even when another row is selected", async () => {
    await render();
    await settle();

    // Select 3:1, then put 3:3 on air from elsewhere (a card, a shortcut).
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    sentLive.push({
      reference: { book: "John", chapter: 3, verse: 3 },
      text: "Except a man be born again",
      version: "TEST",
    });
    await render();
    await settle();

    // The regression: the live branch used to be guarded on nothing being
    // selected, so Mark 1:35 going live with Mark 1 listed drew no highlight.
    const liveRow = verseRow("Except a man be born again")!;
    expect(liveRow.style.borderLeft).toContain("var(--color-success)");
  });

  it("re-centres a card that is opened again while already selected", async () => {
    await render();
    await settle();

    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 2 });
    });
    await settle();

    const scrollIntoView = (Element.prototype as unknown as { scrollIntoView: ReturnType<typeof vi.fn> }).scrollIntoView;
    scrollIntoView.mockClear();

    // The same verse again: selectedVerse does not change, so without the
    // centre nonce the effect never re-runs and a row scrolled out of sight
    // stays out of sight.
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 2 });
    });
    await settle();

    expect(scrollIntoView).toHaveBeenCalled();
  });

  it("scrolls the Book and Chapter columns to what the card opened", async () => {
    await render();
    await settle();

    const scrollIntoView = (Element.prototype as unknown as { scrollIntoView: ReturnType<typeof vi.fn> }).scrollIntoView;
    scrollIntoView.mockClear();

    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 2, verse: 11 });
    });
    await settle();

    // The book cell, the chapter cell and the verse row all ask to be shown.
    // Before this the Book column sat where it was, so opening Mark from a card
    // left the panel looking like it had ignored the click.
    const scrolled = scrollIntoView.mock.instances as unknown as HTMLElement[];
    const scrolledText = scrolled.map((el) => el?.textContent ?? "");
    expect(scrolledText.some((text) => text.trim() === "John")).toBe(true);
    expect(scrolledText.some((text) => text.trim() === "2")).toBe(true);
  });

  it("sends live on Enter from a verse row", async () => {
    await render();
    await settle();
    act(() => {
      useScriptureNavigatorStore.getState().openReference({ book: "John", chapter: 3, verse: 1 });
    });
    await settle();

    const row = verseRow("Except a man be born again")!;
    await act(async () => {
      row.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });

    expect(sentLive.at(-1)?.reference).toMatchObject({ book: "John", chapter: 3, verse: 3 });
  });
});
