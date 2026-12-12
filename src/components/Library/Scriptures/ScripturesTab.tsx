import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { centreVerseRow } from "../../../lib/centreVerseRow";
import { matchScriptureReferenceIncremental } from "../../../lib/scriptureSearch";
import { setActiveBibleVersion } from "../../../lib/sidecarClient";
import { useConfigStore } from "../../../stores/configStore";
import { useScriptureNavigatorStore } from "../../../stores/scriptureNavigatorStore";
import type { BibleBook, BibleBookPayload, BibleImportResult, BibleVerse, BibleVersionEntry, LocalBibleEntry, ScriptureSearchMode, SearchableLibraryTabProps } from "../types";
import { PaneEmpty } from "../shared";
import { slideActionButtonStyle } from "../styles";
import { isTauriRuntime, normalizeSearch } from "../utils";
import { fetchBibleJson, referenceLabel, toProjectorSlide } from "./bibleApi";
import { ScriptureCellButton, ScripturePane } from "./ScripturePane";
import { AccordionGroup, BibleItem } from "./AccordionGroup";
import { AddScriptureModal } from "./AddScriptureModal";

export function ScripturesTab({
  isActive,
  previewReference,
  liveReference,
  onPreviewSlide,
  onSendLive,
  searchQuery,
  searchMode,
  onNavigationHandlerChange,
  onSelectedScriptureChange,
}: SearchableLibraryTabProps & { searchMode: ScriptureSearchMode }) {
  const [localOpen, setLocalOpen] = useState(true);
  const [apiOpen, setApiOpen] = useState(false);
  const defaultBibleVersion = useConfigStore((state) => state.bibleVersion);
  const configuredVersions = useConfigStore((state) => state.bibleVersions);
  const setDefaultBibleVersion = useConfigStore((state) => state.setBibleVersion);
  // SS-081: one rule for the whole app — the deck reads the same setting.
  const slideClickAction = useConfigStore((state) => state.slideClickAction);
  const setSlideClickAction = useConfigStore((state) => state.setSlideClickAction);
  const setBibleVersions = useConfigStore((state) => state.setBibleVersions);
  const [versions, setVersions] = useState<BibleVersionEntry[]>([]);
  const [books, setBooks] = useState<BibleBook[]>([]);
  const [bookPayload, setBookPayload] = useState<BibleBookPayload | null>(null);
  const [selectedBibleId, setSelectedBibleId] = useState<string | null>(null);
  const [selectedBook, setSelectedBook] = useState<string | null>(null);
  const [selectedChapter, setSelectedChapter] = useState<number | null>(null);
  const [selectedVerse, setSelectedVerse] = useState<number | null>(null);
  const [selectedReference, setSelectedReference] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [isImporting, setIsImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  // Chapter/verse a reference search resolved to, applied once the matching book's
  // payload finishes loading — otherwise loadBook's "default to chapter 1" reset wins the race.
  const pendingReferenceRef = useRef<{ book: string; chapter: number; verse: number | null } | null>(null);
  const verseRowRefs = useRef<Map<number, HTMLButtonElement>>(new Map());
  // SS-081b: the Book and Chapter columns scroll to what is open, the same way
  // the Verse column already did. Opening Mark from a card selected Mark but
  // left the Book column sitting at Genesis, so the panel looked like it had
  // ignored the click until the operator scrolled sixty books down.
  const bookCellRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const chapterCellRefs = useRef<Map<number, HTMLButtonElement>>(new Map());
  // SS-081: the span a range card asked for, so every verse in it is marked
  // and not only the one that goes on air.
  const [highlightRange, setHighlightRange] = useState<{ start: number; end: number } | null>(null);
  // SS-081b: bumped every time something asks for a verse to be brought into
  // view — a card click, a transcript chip, a verse going live. The centring
  // effect keys on it as well as on the verse number, because clicking the
  // same card twice leaves selectedVerse unchanged and the operator still
  // expects the row to be found. Without it, re-opening a card that is already
  // selected but scrolled off screen did nothing at all.
  const [centreNonce, setCentreNonce] = useState(0);
  // SS-081: set when the verse on air has no counterpart in the version the
  // operator just picked (versification differences). Shown in the Verse
  // column; the old version stays on air.
  const [versionNote, setVersionNote] = useState<string | null>(null);
  // What a version switch has to put back once the new version's book loads:
  // whether the reference was live, so it can be re-sent in the new version
  // rather than silently only changing what is on screen.
  const versionSwitchRef = useRef<{ wasLive: boolean } | null>(null);
  // Mirrors selectedBook for loadCatalog, which must not list it as a
  // dependency: doing so would reload the whole catalog on every book change.
  const selectedBookRef = useRef<string | null>(null);
  // Held in a ref so loadBook can preview/send after a version switch without
  // listing these in its deps: the parent re-creates them on every render, and
  // depending on them would refetch the whole book each time.
  const slideHandlersRef = useRef({ onPreviewSlide, onSendLive });
  useEffect(() => {
    slideHandlersRef.current = { onPreviewSlide, onSendLive };
  }, [onPreviewSlide, onSendLive]);
  useEffect(() => {
    selectedBookRef.current = selectedBook;
  }, [selectedBook]);
  const navigationRequest = useScriptureNavigatorStore((state) => state.request);
  const clearNavigationRequest = useScriptureNavigatorStore((state) => state.clearRequest);

  useEffect(() => {
    const timeoutId = window.setTimeout(() => {
      // Always mirror the store, including when it goes empty (e.g. the last
      // version was just deleted) — otherwise a deleted version lingers here
      // until the panel remounts.
      setVersions(configuredVersions);
    }, 0);
    return () => window.clearTimeout(timeoutId);
  }, [configuredVersions]);

  const localBibles = useMemo(
    () =>
      versions
        .filter((version) => version.available)
        .map((version) => ({
          id: version.abbreviation.toLowerCase(),
          name: version.name,
          abbreviation: version.abbreviation,
          available: version.available,
        }))
        .sort((a, b) => (a.name || a.abbreviation).localeCompare(b.name || b.abbreviation, undefined, { sensitivity: "base" })),
    [versions],
  );

  const selectedBible = useMemo(
    () => localBibles.find((bible) => bible.id === selectedBibleId) ?? localBibles.find((bible) => bible.available) ?? localBibles[0],
    [localBibles, selectedBibleId],
  );
  const selectedVersion = selectedBible?.abbreviation ?? defaultBibleVersion;
  const selectedDisplayName = selectedBible?.name || selectedBible?.abbreviation || defaultBibleVersion;
  const activeBookPayload = selectedBook && selectedBible?.available ? bookPayload : null;
  const selectedChapterData = activeBookPayload?.chapters.find((chapter) => chapter.number === selectedChapter) ?? null;
  const resolvedSearchReference = useMemo(
    () => (searchMode === "reference" ? matchScriptureReferenceIncremental(searchQuery, books.map((entry) => entry.name)) : null),
    [searchMode, searchQuery, books],
  );
  const textSearchQuery = searchMode === "words" ? normalizeSearch(searchQuery) : "";

  const [wholeBibleResults, setWholeBibleResults] = useState<{ book: string; chapter: number; verse: BibleVerse }[]>([]);
  const [isSearchingWholeBible, setIsSearchingWholeBible] = useState(false);

  // Distinct books/chapters that actually contain a hit, so the Book and Chapter
  // panes behave as narrowing filters over the search results instead of the
  // full catalog. A book or chapter can (and often will) reappear here once per
  // matching verse it contains — that's expected, every hit still surfaces.
  const searchedBookNames = useMemo(() => new Set(wholeBibleResults.map((row) => row.book)), [wholeBibleResults]);
  const searchedChapterNumbers = useMemo(() => {
    if (!selectedBook) {
      return [];
    }
    const numbers = new Set(wholeBibleResults.filter((row) => row.book === selectedBook).map((row) => row.chapter));
    return Array.from(numbers).sort((a, b) => a - b);
  }, [selectedBook, wholeBibleResults]);

  const filteredBooks = useMemo(() => {
    if (textSearchQuery) {
      // Below the sidecar's 2-char search threshold there's no result set yet — show
      // the full catalog rather than an empty list until a real search has run.
      if (searchQuery.trim().length < 2) {
        return books;
      }
      return books.filter((entry) => searchedBookNames.has(entry.name));
    }

    if (!resolvedSearchReference || !searchQuery.trim()) {
      return books;
    }

    return books.filter((entry) => resolvedSearchReference.candidateBooks.includes(entry.name));
  }, [books, resolvedSearchReference, searchQuery, searchedBookNames, textSearchQuery]);
  const filteredChapterNumbers = useMemo(() => {
    if (textSearchQuery) {
      return searchedChapterNumbers;
    }

    if (!activeBookPayload) {
      return [];
    }

    if (resolvedSearchReference?.chapter != null) {
      return activeBookPayload.chapters
        .filter((chapter) => chapter.number === resolvedSearchReference.chapter)
        .map((chapter) => chapter.number);
    }

    return activeBookPayload.chapters.map((chapter) => chapter.number);
  }, [activeBookPayload, resolvedSearchReference, searchedChapterNumbers, textSearchQuery]);
  const [wholeBibleSearchError, setWholeBibleSearchError] = useState<string | null>(null);

  // Free-text queries search every book via the sidecar's FTS5 index, not just
  // whichever book happens to be selected in the Book pane.
  useEffect(() => {
    const trimmedQuery = searchQuery.trim();
    const shouldSearch = Boolean(textSearchQuery) && trimmedQuery.length >= 2 && Boolean(selectedBible?.available);
    const abortController = new AbortController();
    let timeoutId: number | null = null;
    let cancelled = false;

    if (!shouldSearch) {
      queueMicrotask(() => {
        if (cancelled) {
          return;
        }
        setWholeBibleResults([]);
        setWholeBibleSearchError(null);
        setIsSearchingWholeBible(false);
      });
    } else {
      timeoutId = window.setTimeout(() => {
        if (cancelled) {
          return;
        }

        setIsSearchingWholeBible(true);
        setWholeBibleSearchError(null);

        fetchBibleJson<{ results: { book: string; chapter: number; verse: number; text: string }[] }>(
          `/api/bible/search?q=${encodeURIComponent(trimmedQuery)}&version=${encodeURIComponent(selectedVersion)}&limit=40`,
          abortController.signal,
        )
          .then((payload) => {
            if (cancelled) return;
            setWholeBibleResults(
              payload.results.map((entry) => ({
                book: entry.book,
                chapter: entry.chapter,
                verse: { verse: entry.verse, text: entry.text },
              })),
            );
          })
          .catch((error: unknown) => {
            if (cancelled || (error instanceof DOMException && error.name === "AbortError")) return;
            setWholeBibleResults([]);
            setWholeBibleSearchError(error instanceof Error ? error.message : "Bible search failed");
          })
          .finally(() => {
            if (!cancelled) setIsSearchingWholeBible(false);
          });
      }, 180);
    }

    return () => {
      cancelled = true;
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
      }
      abortController.abort();
    };
  }, [textSearchQuery, searchQuery, selectedVersion, selectedBible?.available]);

  const displayedVerseRows = useMemo(() => {
    if (textSearchQuery) {
      return wholeBibleResults.filter(
        (row) => (!selectedBook || row.book === selectedBook) && (selectedChapter === null || row.chapter === selectedChapter),
      );
    }

    if (!activeBookPayload) {
      return [];
    }

    const bookName = activeBookPayload.book.name;
    // SS-081: the whole chapter stays listed once a verse is picked. It used to
    // collapse to the single selected verse, which left nothing to centre the
    // selection in and nothing for the arrow keys to move through — an operator
    // following a reading had to go back up to the chapter to see the next
    // verse. The selection is shown by highlighting instead.
    const verses = selectedChapterData?.verses ?? [];
    return verses.map((verse) => ({ book: bookName, chapter: selectedChapter ?? selectedChapterData?.number ?? 1, verse }));
  }, [
    activeBookPayload,
    selectedBook,
    selectedChapter,
    selectedChapterData?.number,
    selectedChapterData?.verses,
    textSearchQuery,
    wholeBibleResults,
  ]);

  // SS-081: a suggestion card or a transcript chip asking for a reference.
  // Uses the same pendingReferenceRef hand-off as the reference search above:
  // when the book changes its payload is not loaded yet, so the chapter and
  // verse are queued for loadBook rather than raced against its "default to
  // chapter 1" reset.
  useEffect(() => {
    if (!navigationRequest || !selectedBible?.available) {
      return;
    }

    const { book, chapter, verse, verseEnd } = navigationRequest;
    const timeoutId = window.setTimeout(() => {
      setHighlightRange(verseEnd != null ? { start: verse, end: verseEnd } : null);
      // SS-081b: mark the verse as the selected one here, not only in the
      // verse column's own click handler. A card click reaches the panel
      // through this request, so without it selectedReference kept whatever
      // the operator last clicked and the opened verse drew no highlight.
      setSelectedReference(`${book} ${chapter}:${verse}`);
      setCentreNonce((n) => n + 1);

      if (selectedBook !== book) {
        pendingReferenceRef.current = { book, chapter, verse };
        setSelectedBook(book);
      } else {
        if (chapter !== selectedChapter) {
          setSelectedChapter(chapter);
        }
        setSelectedVerse(verse);
      }
      clearNavigationRequest();
    }, 0);

    return () => window.clearTimeout(timeoutId);
  }, [clearNavigationRequest, navigationRequest, selectedBible?.available, selectedBook, selectedChapter]);

  // SS-081b: keep the Book and Chapter columns showing what is open.
  useEffect(() => {
    if (selectedBook == null) {
      return;
    }
    centreVerseRow(bookCellRefs.current.get(selectedBook));
  }, [selectedBook, filteredBooks, centreNonce]);

  useEffect(() => {
    if (selectedChapter == null) {
      return;
    }
    centreVerseRow(chapterCellRefs.current.get(selectedChapter));
  }, [selectedChapter, filteredChapterNumbers, centreNonce]);

  // SS-081b: the highlight follows whatever is on air.
  //
  // The verse column used to mark the live verse only while nothing else was
  // selected, so sending Mark 1:35 live with Mark 1 already listed left 1:35
  // unmarked: selectedReference still held the row the operator had clicked
  // before, and the live branch was guarded on it being null. Sending a verse
  // live is the strongest statement of where the operator is, so it now takes
  // the selection with it and brings the row into view. Scoped to the chapter
  // on screen — going live from a card in another book navigates through the
  // navigation request above instead, and this must not fight it.
  useEffect(() => {
    if (!liveReference || selectedBook == null || selectedChapter == null) {
      return;
    }
    const match = displayedVerseRows.find(
      ({ book, chapter, verse }) =>
        `${book} ${chapter}:${verse.verse}` === liveReference,
    );
    if (!match) {
      return;
    }
    // Deferred for the same reason as the navigation request above: setting
    // state straight out of an effect cascades renders.
    const timeoutId = window.setTimeout(() => {
      setSelectedReference(liveReference);
      setSelectedVerse(match.verse.verse);
      setCentreNonce((n) => n + 1);
    }, 0);
    return () => window.clearTimeout(timeoutId);
  }, [liveReference, displayedVerseRows, selectedBook, selectedChapter]);

  // Scroll the resolved verse into view once its row exists, e.g. after a
  // reference search or a card being opened. Centred, and skipped when the row
  // is already comfortably on screen — see centreVerseRow.
  useEffect(() => {
    if (selectedVerse == null) {
      return;
    }
    centreVerseRow(verseRowRefs.current.get(selectedVerse));
  }, [selectedVerse, displayedVerseRows, centreNonce]);

  const loadCatalog = useCallback(
    async (preferredVersion?: string) => {
      setIsLoading(true);
      setLoadError(null);

      try {
        const versionData = await fetchBibleJson<{ versions: BibleVersionEntry[] }>("/api/bible/versions");
        const availableVersionData = versionData.versions.filter((version) => version.abbreviation.toUpperCase() !== "KJV");
        setVersions(availableVersionData);
        setBibleVersions(availableVersionData);

        const requestedVersion = preferredVersion?.trim().toLowerCase();
        const availableDefault =
          availableVersionData.find((version) => version.abbreviation.toLowerCase() === requestedVersion && version.available) ??
          availableVersionData.find((version) => version.abbreviation.toLowerCase() === defaultBibleVersion.toLowerCase() && version.available) ??
          availableVersionData.find((version) => version.available);

        const nextVersion = availableDefault?.abbreviation ?? null;
        if (!nextVersion) {
          setSelectedBibleId(null);
          setBooks([]);
          setBookPayload(null);
          setSelectedBook(null);
          setSelectedChapter(null);
          setSelectedVerse(null);
          setLoadError("No imported Bibles are available yet.");
          return;
        }

        setSelectedBibleId(nextVersion.toLowerCase());
        setDefaultBibleVersion(nextVersion);
        const bookData = await fetchBibleJson<{ books: BibleBook[] }>(`/api/bible/books?version=${encodeURIComponent(nextVersion)}`);
        setBooks(bookData.books);
        // SS-081: picking a version writes it to the config store, which
        // recreates this callback and re-runs it — so a plain clear here wiped
        // the reference the version switch had just carried over, a few
        // hundred milliseconds after it appeared. The hand-off itself has
        // already been consumed by then, so the test is whether the book still
        // exists in the version now loaded: if it does, the operator keeps
        // their place, and the loadBook effect fills in the new text.
        const keepsPlace = selectedBookRef.current != null
          && bookData.books.some((book) => book.name === selectedBookRef.current);
        if (!keepsPlace) {
          setSelectedBook(null);
          setSelectedChapter(null);
          setSelectedVerse(null);
          setBookPayload(null);
        }
      } catch (err) {
        setVersions([]);
        setSelectedBibleId(null);
        setBooks([]);
        setBookPayload(null);
        setSelectedBook(null);
        setSelectedChapter(null);
        setSelectedVerse(null);
        const msg = err instanceof Error ? err.message : String(err);
        const isUnreachable =
          msg.includes("Failed to fetch") ||
          msg.includes("NetworkError") ||
          msg.toLowerCase().includes("fetch");
        setLoadError(
          isUnreachable
            ? "Python sidecar unreachable \u2014 run: cd python-sidecar && python main.py"
            : `Bible API error: ${msg}`,
        );
      } finally {
        setIsLoading(false);
      }
    },
    [defaultBibleVersion, setBibleVersions, setDefaultBibleVersion],
  );

  useEffect(() => {
    const timeout = window.setTimeout(() => {
      void loadCatalog();
    }, 0);

    return () => window.clearTimeout(timeout);
  }, [loadCatalog]);

  useEffect(() => {
    if (searchMode !== "reference" || !resolvedSearchReference?.matchedBook) {
      return;
    }

    const targetBook = resolvedSearchReference.matchedBook;
    const targetChapter = resolvedSearchReference.chapter;
    const targetVerse = resolvedSearchReference.verse;

    const timeoutId = window.setTimeout(() => {
      if (selectedBook !== targetBook) {
        // New book: its payload isn't loaded yet, so queue the chapter/verse for
        // loadBook to apply once fetched instead of racing it here.
        pendingReferenceRef.current = targetChapter != null ? { book: targetBook, chapter: targetChapter, verse: targetVerse } : null;
        setSelectedBook(targetBook);
        return;
      }

      // Same book already selected and its payload is already loaded — apply directly.
      if (targetChapter != null && targetChapter !== selectedChapter) {
        setSelectedChapter(targetChapter);
      }
      if (targetVerse !== selectedVerse) {
        const chapterData = bookPayload?.chapters.find((chapter) => chapter.number === (targetChapter ?? selectedChapter));
        const verseExists = targetVerse != null && chapterData?.verses.some((verse) => verse.verse === targetVerse);
        setSelectedVerse(verseExists ? targetVerse : null);
      }
    }, 0);
    return () => window.clearTimeout(timeoutId);
  }, [bookPayload, resolvedSearchReference, searchMode, selectedBook, selectedChapter, selectedVerse]);

  useEffect(() => {
    if (!selectedBible?.available || !selectedVersion) {
      return;
    }
    void setActiveBibleVersion(selectedVersion).catch(() => undefined);
  }, [selectedBible?.available, selectedVersion]);

  useEffect(() => {
    if (!selectedBook || !selectedBible?.available) {
      return;
    }

    const bookName = selectedBook;

    async function loadBook() {
      setIsLoading(true);
      setLoadError(null);

      try {
        const payload = await fetchBibleJson<BibleBookPayload>(
          `/api/bible/book?version=${encodeURIComponent(selectedVersion)}&book=${encodeURIComponent(bookName)}`,
        );

        setBookPayload(payload);

        const pending = pendingReferenceRef.current;
        if (pending && pending.book === bookName) {
          pendingReferenceRef.current = null;
          const matchedChapter = payload.chapters.find((chapter) => chapter.number === pending.chapter);
          const matchedVerse = pending.verse != null
            ? matchedChapter?.verses.find((verse) => verse.verse === pending.verse)
            : undefined;
          const verseExists = matchedVerse != null;
          setSelectedChapter(matchedChapter?.number ?? payload.chapters[0]?.number ?? null);
          setSelectedVerse(verseExists ? pending.verse : null);

          // SS-081: a version switch carries the reference across rather than
          // only changing what is listed. The operator chose the version, so
          // nothing asks them to confirm it — but a verse that does not exist
          // in the new translation (versification differences) must not take
          // the old one off air, so in that case only a note changes.
          const versionSwitch = versionSwitchRef.current;
          versionSwitchRef.current = null;
          if (versionSwitch) {
            if (verseExists && matchedChapter) {
              setVersionNote(null);
              const slide = toProjectorSlide(payload.book.name, matchedChapter.number, matchedVerse, payload.version || selectedVersion);
              setSelectedReference(referenceLabel(slide));
              slideHandlersRef.current.onPreviewSlide(slide);
              if (versionSwitch.wasLive) {
                slideHandlersRef.current.onSendLive(slide);
              }
            } else {
              setVersionNote(
                `${bookName} ${pending.chapter}:${pending.verse} is not in ${selectedVersion}. The previous version is still live.`,
              );
            }
          }
        } else {
          pendingReferenceRef.current = null;
          setSelectedChapter(payload.chapters[0]?.number ?? null);
          setSelectedVerse(null);
        }
      } catch {
        pendingReferenceRef.current = null;
        setBookPayload(null);
        setSelectedChapter(null);
        setSelectedVerse(null);
        setLoadError("Could not load the full Bible book.");
      } finally {
        setIsLoading(false);
      }
    }

    void loadBook();
  }, [selectedBible?.available, selectedBook, selectedVersion]);

  const selectBible = (bible: LocalBibleEntry) => {
    if (!bible.available) {
      return;
    }

    setSelectedBibleId(bible.id);
    setDefaultBibleVersion(bible.abbreviation);
    // The operator's choice is already remembered for references opened later:
    // setDefaultBibleVersion above feeds `defaultBibleVersion`, which is what
    // `selectedBible` falls back to. No second copy of that state here.
    setVersionNote(null);

    // SS-081: switching version used to throw away the operator's place, which
    // made comparing a verse across translations a matter of navigating back to
    // it by hand. If a reference is open, keep it: the loadBook effect already
    // re-runs on a version change, so queueing the chapter and verse is enough
    // for it to come back in the new version.
    const openReference = selectedBook && selectedChapter != null && selectedVerse != null
      ? { book: selectedBook, chapter: selectedChapter, verse: selectedVerse }
      : null;

    if (openReference) {
      const openVerse = selectedChapterData?.verses.find((verse) => verse.verse === selectedVerse);
      const openLabel = openVerse
        ? referenceLabel(toProjectorSlide(openReference.book, openReference.chapter, openVerse, selectedDisplayName))
        : null;
      pendingReferenceRef.current = openReference;
      versionSwitchRef.current = { wasLive: openLabel != null && openLabel === liveReference };
    } else {
      versionSwitchRef.current = null;
      setSelectedBook(null);
      setSelectedChapter(null);
      setSelectedVerse(null);
      setBookPayload(null);
    }

    fetchBibleJson<{ books: BibleBook[] }>(`/api/bible/books?version=${encodeURIComponent(bible.abbreviation)}`)
      .then((payload) => {
        setBooks(payload.books);
        // Only drop the selection when there was no reference to keep —
        // clearing it here would undo the hand-off set up above.
        if (!openReference) {
          setSelectedBook(null);
        }
      })
      .catch(() => {
        setBooks([]);
        setSelectedBook(null);
        pendingReferenceRef.current = null;
        versionSwitchRef.current = null;
        setLoadError("Could not load Bible metadata.");
      });
  };

  const importBibleFile = useCallback(
    async () => {
      setIsImporting(true);
      setImportError(null);

      try {
        if (!isTauriRuntime()) {
          throw new Error("Open SermonSync in Tauri to import local XML files.");
        }

        const selected = await open({
          multiple: false,
          filters: [{ name: "Bible XML", extensions: ["xml"] }],
        });

        if (!selected) {
          return;
        }

        const path = Array.isArray(selected) ? selected[0] : selected;
        if (!path) {
          return;
        }

        const result = await invoke<BibleImportResult>("import_bible_file", { path });
        await loadCatalog(result.version.abbreviation);
        setAddModalOpen(false);
      } catch (error) {
        const message =
          error instanceof Error
            ? error.message
            : typeof error === "string"
              ? error
              : "Bible import failed.";
        setImportError(message);
      } finally {
        setIsImporting(false);
      }
    },
    [loadCatalog],
  );

  /**
   * SS-081: a verse row and a suggestion card obey the same rule, whichever
   * way the operator sets it.
   *
   * The "Preview First / Live" toggle used to live here alone and default to
   * Live, so a single click in this one pane put a verse on air while the same
   * click on a card only previewed. Two rules for one gesture is one too many.
   * The toggle is now app-wide (`slideClickAction`) and defaults to Preview
   * First: one click previews and two send live, unless the operator chooses
   * Live, and then it means Live everywhere.
   */
  const selectVerse = (book: string, chapter: number, verse: BibleVerse) => {
    const slide = toProjectorSlide(book, chapter, verse, selectedDisplayName);
    setSelectedReference(referenceLabel(slide));
    setSelectedVerse(verse.verse);
    onSelectedScriptureChange?.(slide);
    return slide;
  };

  const handleTextClick = (book: string, chapter: number, verse: BibleVerse) => {
    const slide = selectVerse(book, chapter, verse);
    if (slideClickAction === "live") {
      onSendLive(slide);
      return;
    }
    onPreviewSlide(slide);
  };

  const handleTextDoubleClick = (book: string, chapter: number, verse: BibleVerse) => {
    onSendLive(selectVerse(book, chapter, verse));
  };

  const handleTextKeyDown = (event: React.KeyboardEvent, book: string, chapter: number, verse: BibleVerse) => {
    if (event.key === "Enter") {
      event.preventDefault();
      onSendLive(selectVerse(book, chapter, verse));
      return;
    }

    // SS-081: up and down move the preview selection. These are handled on the
    // verse row rather than on the document, which is what scopes them to the
    // panel: the operator typing in the transcript inject box never has an
    // arrow key taken from them, because the event never starts in a row.
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    event.preventDefault();

    const step = event.key === "ArrowDown" ? 1 : -1;
    const index = displayedVerseRows.findIndex(
      (row) => row.chapter === chapter && row.verse.verse === verse.verse,
    );
    const target = index === -1 ? undefined : displayedVerseRows[index + step];
    if (!target) {
      return; // Top or bottom of the list: stay put rather than wrapping.
    }

    onPreviewSlide(selectVerse(target.book, target.chapter, target.verse));
    // Focus follows the selection so the next arrow key continues from here.
    // Safe to move it: this only runs because focus was already in a row.
    verseRowRefs.current.get(target.verse.verse)?.focus();
  };

  /**
   * SS-081: step the live verse through the chapter, and across chapters.
   *
   * This used to wrap with a modulo, so NEXT on the last verse of a chapter
   * jumped back to its first — which is never what a preacher reading
   * straight through wants. It now carries on into the next chapter, and PREV
   * into the last verse of the previous one. At either end of the *book* it
   * stops rather than rolling into a neighbouring book: the operator asked to
   * read on, not to change book, and silently landing in Judges while the
   * header still says Joshua is worse than nothing happening.
   *
   * A range card needs no special handling here. Its verses are ordinary
   * consecutive verses, so stepping walks the range and then continues past
   * it, which is the behaviour asked for.
   */
  const navigateVerses = useCallback(
    (direction: -1 | 1) => {
      if (!activeBookPayload || selectedChapter == null) return;

      const chapters = activeBookPayload.chapters;
      const chapterIndex = chapters.findIndex((chapter) => chapter.number === selectedChapter);
      if (chapterIndex === -1) return;

      const verses = chapters[chapterIndex].verses ?? [];
      if (verses.length === 0) return;

      const go = (targetChapterIndex: number, targetVerseIndex: number) => {
        const chapter = chapters[targetChapterIndex];
        const verse = chapter.verses[targetVerseIndex];
        if (!verse) return;
        // Setting the selection as well as sending live is what keeps the
        // centred scroll following along, so the operator can see what is
        // coming up next rather than only what is on air.
        if (chapter.number !== selectedChapter) {
          setSelectedChapter(chapter.number);
        }
        setSelectedVerse(verse.verse);
        const slide = toProjectorSlide(activeBookPayload.book.name, chapter.number, verse, selectedDisplayName);
        setSelectedReference(referenceLabel(slide));
        onPreviewSlide(slide);
        onSendLive(slide);
      };

      // Prefer where the operator actually is: what is on air, else what is
      // selected. With neither, stepping starts at the top of the chapter.
      const liveIndex = verses.findIndex(
        (verse) => referenceLabel(toProjectorSlide(activeBookPayload.book.name, selectedChapter, verse, selectedDisplayName)) === liveReference,
      );
      const selectedIndex = selectedVerse != null ? verses.findIndex((verse) => verse.verse === selectedVerse) : -1;
      const currentIndex = liveIndex !== -1 ? liveIndex : selectedIndex;
      if (currentIndex === -1) {
        go(chapterIndex, 0);
        return;
      }

      const nextIndex = currentIndex + direction;
      if (nextIndex >= 0 && nextIndex < verses.length) {
        go(chapterIndex, nextIndex);
        return;
      }

      const nextChapterIndex = chapterIndex + direction;
      if (nextChapterIndex < 0 || nextChapterIndex >= chapters.length) {
        return; // First or last chapter of the book: stop here.
      }
      const nextChapterVerses = chapters[nextChapterIndex].verses ?? [];
      if (nextChapterVerses.length === 0) return;
      go(nextChapterIndex, direction === 1 ? 0 : nextChapterVerses.length - 1);
    },
    [activeBookPayload, liveReference, onPreviewSlide, onSendLive, selectedChapter, selectedDisplayName, selectedVerse],
  );

  useEffect(() => {
    if (isActive === false) return;
    onNavigationHandlerChange?.(navigateVerses);
    return () => onNavigationHandlerChange?.(null);
  }, [isActive, navigateVerses, onNavigationHandlerChange]);

  return (
    <div
      style={{
        display: "flex",
        height: "100%",
        position: "relative",
        overflow: "hidden",
      }}
    >
      {/* Left sidebar */}
      <div
        style={{
          width: 188,
          flexShrink: 0,
          borderRight: "1px solid var(--border-base)",
          display: "flex",
          flexDirection: "column",
          overflow: "hidden",
        }}
      >
        <div className="scripture-scroll-pane" style={{ flex: 1, minHeight: 0 }}>
          {/* Local Bibles accordion */}
          <AccordionGroup
            label="Local Bibles"
            isOpen={localOpen}
            onToggle={() => setLocalOpen((v) => !v)}
          >
            {localBibles.map((bible) => (
              <BibleItem
                key={bible.id}
                bible={bible}
                isSelected={selectedBibleId === bible.id}
                onSelect={() => selectBible(bible)}
              />
            ))}
            {localBibles.length === 0 && (
              <div
                style={{
                  padding: "6px 12px 6px 24px",
                  fontSize: "var(--text-xs)",
                  color: "var(--fg-subtle)",
                  fontStyle: "italic",
                }}
              >
                Import a Bible file to populate this library
              </div>
            )}
          </AccordionGroup>

          {/* API Bibles accordion */}
          <AccordionGroup
            label="API Bibles"
            isOpen={apiOpen}
            onToggle={() => setApiOpen((v) => !v)}
            showDivider={false}
          >
            <div
              style={{
                padding: "6px 12px 6px 24px",
                fontSize: "var(--text-xs)",
                color: "var(--fg-subtle)",
                fontStyle: "italic",
              }}
            >
              No API bibles connected
            </div>
          </AccordionGroup>
        </div>

        {/* Add button pinned to bottom */}
        <div
          style={{
            padding: "var(--space-2)",
          }}
        >
          <button
            type="button"
            onClick={() => setAddModalOpen(true)}
            title="Add scripture"
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              width: 28,
              height: 28,
              borderRadius: "var(--radius-sm)",
              background: "var(--color-primary-muted)",
              border: "none",
              color: "var(--color-primary)",
              fontSize: "var(--text-base)",
              lineHeight: 1,
              cursor: "pointer",
              transition: "background 120ms ease",
            }}
            onMouseEnter={(e) => {
              (e.currentTarget as HTMLButtonElement).style.background = "var(--color-primary)";
              (e.currentTarget as HTMLButtonElement).style.color = "#fff";
            }}
            onMouseLeave={(e) => {
              (e.currentTarget as HTMLButtonElement).style.background = "var(--color-primary-muted)";
              (e.currentTarget as HTMLButtonElement).style.color = "var(--color-primary)";
            }}
          >
            +
          </button>
        </div>
      </div>

      {/* Main browser */}
      <div
        style={{
          flex: 1,
          minWidth: 0,
          height: "100%",
          display: "grid",
          gridTemplateColumns: "108px 76px minmax(220px, 2.2fr)",
          gridTemplateRows: "100%",
          overflow: "hidden",
          borderRight: "1px solid var(--border-base)",
        }}
      >
        <ScripturePane title="Book">
          {filteredBooks.map((entry) => (
            <ScriptureCellButton
              key={entry.name}
              cellRef={(el) => {
                if (el) {
                  bookCellRefs.current.set(entry.name, el);
                } else {
                  bookCellRefs.current.delete(entry.name);
                }
              }}
              isActive={selectedBook === entry.name}
              onClick={() => {
                setSelectedBook(entry.name);
                setSelectedChapter(null);
                setSelectedVerse(null);
              }}
            >
              {entry.name}
            </ScriptureCellButton>
          ))}
          {books.length === 0 && <PaneEmpty>No books available</PaneEmpty>}
          {books.length > 0 && filteredBooks.length === 0 && <PaneEmpty>No matching books</PaneEmpty>}
        </ScripturePane>

        <ScripturePane title="Chapter">
          {filteredChapterNumbers.map((chapterNumber) => (
            <ScriptureCellButton
              key={chapterNumber}
              cellRef={(el) => {
                if (el) {
                  chapterCellRefs.current.set(chapterNumber, el);
                } else {
                  chapterCellRefs.current.delete(chapterNumber);
                }
              }}
              align="center"
              isActive={selectedChapter === chapterNumber}
              onClick={() => {
                setSelectedChapter(chapterNumber);
                setSelectedVerse(null);
              }}
            >
              {chapterNumber}
            </ScriptureCellButton>
          ))}
          {textSearchQuery ? (
            <>
              {!selectedBook && <PaneEmpty>Select a book to narrow results</PaneEmpty>}
              {selectedBook && filteredChapterNumbers.length === 0 && <PaneEmpty>No matches in this book</PaneEmpty>}
            </>
          ) : (
            <>
              {!activeBookPayload && <PaneEmpty>{selectedBible?.available === false ? "Unavailable" : "Select a book"}</PaneEmpty>}
              {activeBookPayload && filteredChapterNumbers.length === 0 && <PaneEmpty>No matching chapter</PaneEmpty>}
            </>
          )}
        </ScripturePane>

        <ScripturePane
          title={textSearchQuery ? "Search Results" : "Verse"}
          action={
            <div role="group" aria-label="Scripture click action" style={{ display: "flex", overflow: "hidden", borderRadius: "var(--radius-sm)" }}>
              <button
                type="button"
                aria-pressed={slideClickAction === "preview"}
                onClick={() => setSlideClickAction("preview")}
                style={slideActionButtonStyle(slideClickAction === "preview")}
              >
                Preview First
              </button>
              <button
                type="button"
                aria-pressed={slideClickAction === "live"}
                onClick={() => setSlideClickAction("live")}
                style={slideActionButtonStyle(slideClickAction === "live", "live")}
                title="One click sends the verse straight to the screen"
              >
                Live
              </button>
            </div>
          }
        >
          {versionNote && (
            <div
              role="status"
              style={{
                margin: "var(--space-2)",
                padding: "8px 10px",
                borderRadius: "var(--radius-sm)",
                background: "var(--bg-elevated)",
                borderLeft: "2px solid var(--color-warning, var(--color-primary))",
                color: "var(--fg-muted)",
                fontSize: "var(--text-xs)",
              }}
            >
              {versionNote}
            </div>
          )}
          {displayedVerseRows.map(({ book, chapter, verse }) => {
            const slide = toProjectorSlide(book, chapter, verse, selectedDisplayName);
            const label = referenceLabel(slide);
            // SS-081: every verse of a range card's span is banded, so the
            // operator can see how far the passage runs. Scoped to the chapter
            // the range belongs to, so moving away and back is not confusing.
            const inHighlightRange =
              highlightRange != null
              && chapter === selectedChapter
              && verse.verse >= highlightRange.start
              && verse.verse <= highlightRange.end;
            const isLiveRow = liveReference === label;
            const isSelectedRow = selectedReference === label;
            const isPreviewRow = previewReference === label;

            return (
              <div key={`${book}-${chapter}-${verse.verse}`} style={{ position: "relative" }}>
              <button
                type="button"
                ref={(el) => {
                  if (el) {
                    verseRowRefs.current.set(verse.verse, el);
                  } else {
                    verseRowRefs.current.delete(verse.verse);
                  }
                }}
                onClick={() => handleTextClick(book, chapter, verse)}
                onDoubleClick={() => handleTextDoubleClick(book, chapter, verse)}
                onFocus={() => setSelectedReference(label)}
                onKeyDown={(event) => handleTextKeyDown(event, book, chapter, verse)}
                style={{
                  width: "100%",
                  display: "grid",
                  gridTemplateColumns: textSearchQuery ? "96px minmax(0, 1fr)" : "56px minmax(0, 1fr)",
                  gap: "var(--space-2)",
                  padding: "8px 12px",
                  background: isLiveRow || isSelectedRow || isPreviewRow
                    ? "var(--color-primary-muted)"
                    : inHighlightRange
                      ? "var(--bg-elevated)"
                      : "transparent",
                  border: "none",
                  // Live wins the marker: the operator needs to see what is on
                  // the screen even while previewing somewhere else.
                  borderLeft: isLiveRow
                    ? "2px solid var(--color-success)"
                    : isSelectedRow || isPreviewRow
                      ? "2px solid var(--color-primary)"
                      : "2px solid transparent",
                  color: "var(--fg-base)",
                  cursor: "pointer",
                  outline: "none",
                  textAlign: "left",
                }}
              >
                <span
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: "2px",
                    minWidth: 0,
                    color: isLiveRow ? "var(--color-success)" : "var(--color-primary)",
                    fontFamily: "var(--font-mono)",
                    fontSize: "var(--text-xs)",
                    fontWeight: 700,
                  }}
                >
                  {textSearchQuery ? (
                    <>
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{book}</span>
                      <span>{chapter}:{verse.verse}</span>
                    </>
                  ) : (
                    <span>{chapter}:{verse.verse}</span>
                  )}
                </span>
                <span style={{ color: "var(--fg-muted)", fontSize: "var(--text-xs)", lineHeight: 1.45 }}>
                  {verse.text}
                </span>
              </button>
              </div>
            );
          })}
          {textSearchQuery && isSearchingWholeBible && <PaneEmpty>Searching the whole Bible...</PaneEmpty>}
          {textSearchQuery && !isSearchingWholeBible && wholeBibleSearchError && <PaneEmpty>{wholeBibleSearchError}</PaneEmpty>}
          {displayedVerseRows.length === 0 && !(textSearchQuery && (isSearchingWholeBible || wholeBibleSearchError)) && (
            <PaneEmpty>
              {isLoading
                ? "Loading scriptures..."
                : textSearchQuery
                  ? "No matching verses in the whole Bible"
                  : selectedBible?.available === false
                    ? "This Bible has no local text yet"
                    : "Select a verse"}
            </PaneEmpty>
          )}
          {loadError && <PaneEmpty>{loadError}</PaneEmpty>}
        </ScripturePane>
      </div>

      {/* Add scripture modal */}
      {addModalOpen && (
        <AddScriptureModal
          onClose={() => setAddModalOpen(false)}
          onImportBible={importBibleFile}
          isImporting={isImporting}
          importError={importError}
        />
      )}
    </div>
  );
}
