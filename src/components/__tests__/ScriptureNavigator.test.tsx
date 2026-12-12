// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@tauri-apps/api/core", () => ({ convertFileSrc: (path: string) => path, invoke: vi.fn() }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ open: vi.fn() }));

import { LocalLibraryPanel } from "../LocalLibraryPanel";
import type { LibraryNavigationHandler } from "../Library/types";
import { useScriptureNavigatorStore } from "../../stores/scriptureNavigatorStore";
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
    useSongStore.setState({ songs: [], initialized: true });
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    // jsdom has no scrollIntoView; every verse row gets a spy via the prototype.
    (Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn();

    vi.stubGlobal("fetch", vi.fn(async (input: string | URL) => {
      const url = String(input);
      const body = url.includes("/api/bible/versions")
        ? { versions: [{ abbreviation: "TEST", name: "Test Bible", available: true, verse_count: 5 }] }
        : url.includes("/api/bible/books")
          ? { books: [BOOK_PAYLOAD.book] }
          : url.includes("/api/bible/book")
            ? BOOK_PAYLOAD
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

  const render = async () => {
    await act(async () => root.render(
      <LocalLibraryPanel
        activeTab="scriptures"
        onActiveTabChange={vi.fn()}
        previewReference={null}
        liveReference={null}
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
