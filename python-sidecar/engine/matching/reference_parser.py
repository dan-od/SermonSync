"""Deterministic spoken scripture-reference parser.

Finds references the way a preacher says them and the way Whisper writes them
down, including the damage ASR does along the way:

* book names, aliases and ordinals ("first / 1st / I / 1 Corinthians",
  "Psalm / Psalms", "Song of Solomon / Song of Songs") from the shared table
  `data/bible_books.json` (also read by src/lib/scriptureSearch.ts);
* number words ("three sixteen", "twenty-three", "a hundred and nineteen");
* "chapter X verse Y", "X verse Y", "X:Y", "X.Y", "X, Y", "X Y", and ranges
  ("verses 4 to 7", "4 through 7", "4-7", "5 and 6");
* carry-over from earlier references: "John 3 … verse 17" -> John 3:17,
  "the next verse" -> +1;
* collapsed numbers ("John 316" -> 3:16; "Psalm 2312" resolved by Bible-DB
  validity and context, or dropped when still ambiguous);
* book homophones ("Michael" -> Micah, "June" -> Jude, "hey guy" -> Haggai,
  "X" -> Acts) which, like book names that are also everyday words (Mark,
  Numbers, Job), only count when chapter AND verse numbers follow.

Every reference is validated against the verse counts in bible.db.

`parse_references(text)` is the stateless core. `ReferenceTracker` adds what a
live stream needs: it re-parses a rolling ~15 s window, so a reference split
across two transcription chunks ("John three" | "sixteen") is still found, and
de-duplicates so one spoken reference yields one result.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

BOOKS_PATH = Path(__file__).resolve().parents[2] / "data" / "bible_books.json"

UNITS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}
TEENS = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fourty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
CHAPTER_WORDS = frozenset({"chapter", "chapters"})
VERSE_WORDS = frozenset({"verse", "verses"})
RANGE_WORDS = frozenset({"-", "to", "through", "thru", "till", "until"})
# SS-080: adverbs that may precede a range word ("up to", "up till", "down to").
RANGE_LEAD_WORDS = frozenset({"up", "down"})
# SS-080: how recently the book must have been spoken for a carried book to
# name a *different* chapter. See ReferenceTracker._stale_chapter_change.
CHAPTER_CHANGE_CARRY_TTL = 30.0
MAX_CHAPTER = 150
MAX_VERSE = 176
MAX_RANGE = 40

CONF_EXPLICIT = 0.95
CONF_CARRY = 0.92
CONF_WEAK = 0.9  # homophone / everyday-word book with chapter + verse
CONF_COLLAPSED = 0.85  # "John 316": a single valid split
CONF_COLLAPSED_CTX = 0.8  # several valid splits, context picked one

_TOKEN_RE = re.compile(r"\d+(?:st|nd|rd|th)\b|\d+|[a-z]+(?:'[a-z]+)?|[:.,;\-]")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _BookEntry:
    name: str
    homophone: bool
    weak: bool


@lru_cache(maxsize=1)
def _book_trie() -> dict:
    """Token-sequence trie: {token: {..., None: [_BookEntry, ...]}}."""
    doc = json.loads(BOOKS_PATH.read_text(encoding="utf-8"))
    ordinals = {int(k): v for k, v in doc["ordinals"].items()}
    trie: dict = {}

    def add(tokens: list[str], entry: _BookEntry) -> None:
        node = trie
        for tok in tokens:
            node = node.setdefault(tok, {})
        node.setdefault(None, []).append(entry)

    for book in doc["books"]:
        weak = bool(book.get("weak"))
        forms = [(a, False) for a in book["aliases"]]
        forms += [(h, True) for h in book.get("homophones", [])]
        for form, homophone in forms:
            tokens = _TOKEN_RE.findall(form.lower())
            entry = _BookEntry(book["name"], homophone, weak or homophone)
            if "ordinal" in book:
                for ordinal in ordinals[book["ordinal"]]:
                    add([ordinal, *tokens], entry)
            else:
                add(tokens, entry)
    return trie


@lru_cache(maxsize=1)
def _db_verse_counts() -> dict[str, dict[int, int]]:
    from database import get_connection

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT b.name, ch.number, MAX(v.verse_number)
            FROM verses v
            JOIN chapters ch ON v.chapter_id = ch.id
            JOIN books b ON ch.book_id = b.id
            GROUP BY b.name, ch.number
            """
        ).fetchall()
    finally:
        conn.close()
    counts: dict[str, dict[int, int]] = {}
    for book, chapter, verses in rows:
        counts.setdefault(book, {})[int(chapter)] = int(verses)
    return counts


_verse_counts_override: dict[str, dict[int, int]] | None = None


def set_verse_counts(counts: dict[str, dict[int, int]] | None) -> None:
    """Override the Bible-DB verse counts (tests)."""
    global _verse_counts_override
    _verse_counts_override = counts


def verse_counts() -> dict[str, dict[int, int]]:
    if _verse_counts_override is not None:
        return _verse_counts_override
    return _db_verse_counts()


def is_valid(
    book: str, chapter: int, verse: int | None = None, verse_end: int | None = None
) -> bool:
    chapters = verse_counts().get(book)
    if not chapters or chapter not in chapters:
        return False
    if verse is None:
        return True
    last = chapters[chapter]
    if not 1 <= verse <= last:
        return False
    return verse_end is None or verse < verse_end <= last


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SpokenRef:
    book: str
    chapter: int
    verse: int | None
    verse_end: int | None = None
    start: int = 0  # char span in the parsed text
    end: int = 0
    confidence: float = CONF_EXPLICIT
    kind: str = "explicit"  # explicit | carry | next | collapsed | homophone | weak
    t: float | None = None  # spoken time of the last word (ReferenceTracker only)
    t_start: float | None = None  # spoken time of the first word

    @property
    def reference(self) -> str:
        if self.verse is None:
            return f"{self.book} {self.chapter}"
        tail = f"-{self.verse_end}" if self.verse_end else ""
        return f"{self.book} {self.chapter}:{self.verse}{tail}"

    @property
    def key(self) -> tuple:
        return (self.book, self.chapter, self.verse)

    def covers(self, book: str, chapter: int, verse: int | None) -> bool:
        """Whether a suggestion for book chapter:verse satisfies this reference."""
        if book != self.book or chapter != self.chapter:
            return False
        if self.verse is None or verse is None:
            return True
        return self.verse <= verse <= (self.verse_end or self.verse)


@dataclass
class RefContext:
    """The passage the speaker is currently in, for carry-over."""

    book: str | None = None
    chapter: int | None = None
    verse: int | None = None

    def update(self, ref: SpokenRef) -> None:
        self.book, self.chapter = ref.book, ref.chapter
        if ref.verse is not None:
            self.verse = ref.verse_end or ref.verse
        else:
            self.verse = None

    def copy(self) -> RefContext:
        return RefContext(self.book, self.chapter, self.verse)


# ---------------------------------------------------------------------------
# Tokenising and number words
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tok:
    text: str  # lowercased
    start: int
    end: int
    capitalized: bool = False

    @property
    def is_digits(self) -> bool:
        return self.text.isdigit()


def _tokenize(text: str) -> list[_Tok]:
    norm = text.lower().replace("–", "-").replace("—", "-").replace("’", "'")
    return _merge_glued_numbers(
        [
            _Tok(m.group(), m.start(), m.end(), text[m.start()].isupper())
            for m in _TOKEN_RE.finditer(norm)
        ]
    )


def _merge_glued_numbers(toks: list[_Tok]) -> list[_Tok]:
    """Join a digit run to a number word written straight onto it.

    SS-080: Whisper renders a spoken "thirty-seven thirty-one" as "373one" —
    digits for the part it heard as a number and a word for the rest, with no
    space between them. Tokenized apart, the digits read as a collapsed
    "37:3" and the orphaned word is dropped, which is how Isaiah 37:31 ("the
    remnant that is escaped of the house of Judah") was recorded as Isaiah
    37:3 in the eval captions. Only merges when the two touch, so ordinary
    "37 one" is untouched.
    """
    out: list[_Tok] = []
    i = 0
    while i < len(toks):
        tok = toks[i]
        if (
            tok.is_digits
            and i + 1 < len(toks)
            and toks[i + 1].start == tok.end
            and (toks[i + 1].text in UNITS or toks[i + 1].text in TEENS)
        ):
            nxt = toks[i + 1]
            value = UNITS.get(nxt.text, TEENS.get(nxt.text, 0))
            out.append(_Tok(tok.text + str(value), tok.start, nxt.end, tok.capitalized))
            i += 2
            continue
        out.append(tok)
        i += 1
    return out


def _trailing_range_word(tail: str) -> bool:
    """True when `tail` is only a range word — "to", "up to", "down to
    verse" — so the verse after it has not arrived yet (SS-080)."""
    words = [tok.text for tok in _tokenize(tail)]
    if not words:
        return False
    if words and words[0] in RANGE_LEAD_WORDS:
        words = words[1:]
    if not words or words[0] not in RANGE_WORDS:
        return False
    rest = words[1:]
    return not rest or (len(rest) == 1 and rest[0] in VERSE_WORDS)


def _word(toks: list[_Tok], i: int) -> str | None:
    return toks[i].text if 0 <= i < len(toks) else None


def _sub100(toks: list[_Tok], i: int) -> tuple[int, int] | None:
    w = _word(toks, i)
    if w in TENS:
        value, j = TENS[w], i + 1
        if _word(toks, j) == "-":
            if _word(toks, j + 1) in UNITS and UNITS[toks[j + 1].text] > 0:
                return value + UNITS[toks[j + 1].text], j + 2
            return value, j
        if _word(toks, j) in UNITS and UNITS[toks[j].text] > 0:
            return value + UNITS[toks[j].text], j + 1
        return value, j
    if w in TEENS:
        return TEENS[w], i + 1
    if w in UNITS:
        return UNITS[w], i + 1
    return None


def _number(toks: list[_Tok], i: int) -> tuple[int, int, str | None] | None:
    """Parse one number at i -> (value, next_index, digit_string_or_None)."""
    w = _word(toks, i)
    if w is None:
        return None
    if toks[i].is_digits:
        return int(w), i + 1, w
    # Hundreds: "a hundred and nineteen", "one hundred nineteen", "hundred".
    hundreds, j = None, i
    if w in ("a", "one") and _word(toks, i + 1) == "hundred":
        hundreds, j = 100, i + 2
    elif w in UNITS and UNITS[w] > 0 and _word(toks, i + 1) == "hundred":
        hundreds, j = UNITS[w] * 100, i + 2
    elif w == "hundred":
        hundreds, j = 100, i + 1
    if hundreds is not None:
        k = j + 1 if _word(toks, j) == "and" else j
        rest = _sub100(toks, k)
        if rest is not None:
            return hundreds + rest[0], rest[1], None
        return hundreds, j, None
    sub = _sub100(toks, i)
    if sub is None:
        return None
    return sub[0], sub[1], None


# ---------------------------------------------------------------------------
# Grammar
# ---------------------------------------------------------------------------


def _match_book(toks: list[_Tok], i: int) -> tuple[list[_BookEntry], int] | None:
    node, best, j = _book_trie(), None, i
    while j < len(toks) and toks[j].text in node:
        node = node[toks[j].text]
        j += 1
        if None in node:
            best = (node[None], j)
    return best


def _verse_and_range(
    toks: list[_Tok], k: int
) -> tuple[int, int | None, int, str, str | None] | None:
    """After a chapter number at k:
    (verse, verse_end, next_index, separator, verse_digit_string_or_None)."""
    w = _word(toks, k)
    sep, j = None, k
    if w in (":", ".", "-"):
        # SS-080: a hyphen straight after the chapter is how ASR writes
        # "Luke eleven one" -> "Luke 11-1", so read it as the chapter/verse
        # separator. A hyphen after a *complete* chapter:verse is a range and
        # is handled below, which is why this only fires at the position
        # directly after the chapter number. Invalid readings still fall
        # through to the DB validity check in the caller, so "Psalm 28-22"
        # (Psalm 28 has 9 verses) resolves to nothing rather than a bad card.
        if k + 1 < len(toks) and toks[k + 1].is_digits:
            sep, j = "colon", k + 1
    elif w == ",":
        j = k + 1
        if _word(toks, j) in VERSE_WORDS:
            j += 1
        sep = "comma"
    elif w in VERSE_WORDS:
        sep, j = "verse", k + 1
    elif w in ("and", "from") and _word(toks, k + 1) in VERSE_WORDS:
        sep, j = "verse", k + 2
    elif w is not None and (toks[k].is_digits or _number(toks, k) is not None):
        sep, j = "bare", k
    if sep is None:
        return None
    num = _number(toks, j)
    if num is None:
        return None
    verse, j, verse_digits = num
    end = None
    w = _word(toks, j)
    # SS-080: "up to", "up till" and "down to" are how preachers actually say
    # a range ("Luke 6:13 up till 14", "Philippians two five down to verse
    # eleven" — both seen in the eval captions). RANGE_WORDS is single-token,
    # so step over the leading adverb and let the range word itself match.
    if w in RANGE_LEAD_WORDS and _word(toks, j + 1) in RANGE_WORDS:
        j += 1
        w = _word(toks, j)
    if w in RANGE_WORDS or w == "and":
        k2 = j + 1
        if _word(toks, k2) in VERSE_WORDS:
            k2 += 1
        nxt = _number(toks, k2)
        if nxt is not None and verse < nxt[0] <= verse + (2 if w == "and" else MAX_RANGE):
            end, j = nxt[0], nxt[1]
    return verse, end, j, sep, verse_digits


def _collapsed(
    book: str, digits: str, ctx: RefContext | None
) -> tuple[int, int, int | None, float] | None:
    """Split a run-together "316" into chapter/verse(/end) using DB validity."""
    if len(digits) < 3 or len(digits) > 7:
        return None
    two, three = [], []
    for i in range(1, len(digits)):
        a, b = digits[:i], digits[i:]
        if b.startswith("0"):
            continue
        if is_valid(book, int(a), int(b)):
            two.append((int(a), int(b), None))
        for j in range(i + 1, len(digits)):
            b, c = digits[i:j], digits[j:]
            if b.startswith("0") or c.startswith("0"):
                continue
            if is_valid(book, int(a), int(b), int(c)):
                three.append((int(a), int(b), int(c)))
    candidates = two or three
    if not candidates:
        return None
    if len(candidates) == 1:
        return (*candidates[0], CONF_COLLAPSED)
    if ctx is not None and ctx.book == book:
        in_ctx = [c for c in two + three if c[0] == ctx.chapter]
        if len(in_ctx) == 1:
            return (*in_ctx[0], CONF_COLLAPSED_CTX)
    return None


def _collapsed_verses(book: str, chapter: int, digits: str) -> tuple[int, int] | None:
    """Split run-together verse digits into a range ("2022" -> 20-22), if
    exactly one split is a valid range in this chapter."""
    found = []
    for i in range(1, len(digits)):
        a, b = digits[:i], digits[i:]
        if b.startswith("0"):
            continue
        if is_valid(book, chapter, int(a), int(b)):
            found.append((int(a), int(b)))
    return found[0] if len(found) == 1 else None


def _book_ref(toks: list[_Tok], i: int, ctx: RefContext | None) -> tuple[SpokenRef, int] | None:
    match = _match_book(toks, i)
    if match is None:
        return None
    entries, j = match
    entry = next((e for e in entries if not e.homophone), entries[0])
    chapter_word = _word(toks, j) in CHAPTER_WORDS
    if chapter_word:
        j += 1
    num = _number(toks, j)
    if num is None:
        return _book_then_verse(toks, i, j, entry)
    chapter, k, digits = num
    start, book = toks[i].start, entry.name
    kind = "homophone" if entry.homophone else "weak" if entry.weak else "explicit"
    conf = CONF_WEAK if entry.weak else CONF_EXPLICIT

    tail = _verse_and_range(toks, k)
    # "Mark 5 3" is a reference; "mark 5 3" or "the numbers 1 2 3" is not.
    # Whisper capitalises book names, so a lowercase everyday-word book needs
    # an explicit separator (":" or "verse") or the word "chapter".
    if (
        tail is not None
        and entry.weak
        and tail[3] == "bare"
        and not chapter_word
        and not toks[i].capitalized
    ):
        tail = None
    if tail is not None:
        verse, verse_end, end_i, _sep, verse_digits = tail
        if is_valid(book, chapter, verse, verse_end):
            return SpokenRef(
                book, chapter, verse, verse_end, start, toks[end_i - 1].end, conf, kind
            ), end_i
        if verse_end is not None and is_valid(book, chapter, verse):
            return SpokenRef(
                book, chapter, verse, None, start, toks[end_i - 1].end, conf, kind
            ), end_i
        # A run-together verse range: "Jeremiah eight 2022" -> 8:20-22.
        if verse_end is None and verse_digits is not None and len(verse_digits) >= 3:
            split = _collapsed_verses(book, chapter, verse_digits)
            if split is not None:
                return SpokenRef(
                    book, chapter, split[0], split[1], start, toks[end_i - 1].end,
                    min(conf, CONF_COLLAPSED), "collapsed",
                ), end_i

    if digits is not None and not chapter_word and not is_valid(book, chapter):
        split = _collapsed(book, digits, ctx)
        if split is not None:
            c, v, e, split_conf = split
            return SpokenRef(
                book, c, v, e, start, toks[k - 1].end, min(conf, split_conf), "collapsed"
            ), k
        return None

    # Chapter only ("turn to Romans 8"). Everyday-word books and homophones
    # need the word "chapter" before a bare number counts.
    if entry.weak and not chapter_word:
        return None
    if is_valid(book, chapter):
        return SpokenRef(book, chapter, None, None, start, toks[k - 1].end, conf, kind), k
    return None


def _book_then_verse(
    toks: list[_Tok], i: int, j: int, entry: _BookEntry
) -> tuple[SpokenRef, int] | None:
    """A book named with no chapter: either with a verse ("Jude verse 24",
    "John verse two") or with nothing usable after it at all ("... Matthew" |
    "and verse 11", where the chapter was lost at a chunk seam).

    Single-chapter books mean chapter 1. For any other book the chapter is
    unknown, so both cases return a context-only marker rather than a
    reference, which stops a following verse being carried over to whatever
    passage was being read before.
    """
    if entry.weak:
        return None
    if _word(toks, j) in VERSE_WORDS:
        hit = _book_verse_no_chapter(toks, i, j, entry)
        if hit is not None:
            return hit
    # SS-084: a book name with nothing after it still means the speaker has
    # moved, even though we cannot tell where to. The chapter can be lost
    # between fragments ("the mysteries of the kingdom, Matthew" | "13 and
    # verse 11" — with the "13" dropped by the ASR at the seam), and without
    # this the stranded name parsed to nothing at all, so the bare "verse 11"
    # that followed carried from the *previous* book's chapter and produced a
    # confident card for a passage nobody read. Reset the context to this book
    # instead: if the chapter arrives in the next fragment the rolling window
    # re-reads both together, and if it never arrives we emit nothing, which
    # is the right answer. Homophones ("Jude"/"Jew") and lowercase everyday
    # words are too weak to move the context on their own.
    if entry.homophone or not toks[i].capitalized:
        return None
    return SpokenRef(entry.name, 0, None, None, toks[i].start, toks[j - 1].end, 0.0), j


def _book_verse_no_chapter(
    toks: list[_Tok], i: int, j: int, entry: _BookEntry
) -> tuple[SpokenRef, int] | None:
    """"Jude verse 24": a verse named with no chapter."""
    tail = _verse_and_range(toks, j)
    if tail is None:
        return None
    verse, verse_end, end_i, _sep, _digits = tail
    chapters = verse_counts().get(entry.name, {})
    if len(chapters) == 1 and is_valid(entry.name, 1, verse, verse_end):
        return SpokenRef(
            entry.name, 1, verse, verse_end, toks[i].start, toks[end_i - 1].end, CONF_EXPLICIT
        ), end_i
    # Unknown chapter: a "chapter 0" marker resets the context to this book.
    return SpokenRef(entry.name, 0, None, None, toks[i].start, toks[end_i - 1].end, 0.0), end_i


def _carry_ref(toks: list[_Tok], i: int, ctx: RefContext | None) -> tuple[SpokenRef, int] | None:
    if ctx is None or ctx.book is None:
        return None
    w = _word(toks, i)
    start = toks[i].start
    # "the next verse" / "the following verse"
    if w in ("next", "following") and _word(toks, i + 1) == "verse":
        if ctx.chapter is not None and ctx.verse is not None:
            verse = ctx.verse + 1
            if is_valid(ctx.book, ctx.chapter, verse):
                return SpokenRef(
                    ctx.book, ctx.chapter, verse, None, start, toks[i + 1].end, CONF_CARRY, "next"
                ), i + 2
        return None
    # "chapter 4 verse 2" in the current book
    if w in CHAPTER_WORDS:
        num = _number(toks, i + 1)
        if num is None:
            return None
        chapter, k, _ = num
        tail = _verse_and_range(toks, k)
        if tail is not None and tail[3] != "bare":
            verse, verse_end, end_i, _, _ = tail
            if is_valid(ctx.book, chapter, verse, verse_end):
                return SpokenRef(
                    ctx.book,
                    chapter,
                    verse,
                    verse_end,
                    start,
                    toks[end_i - 1].end,
                    CONF_CARRY,
                    "carry",
                ), end_i
        if is_valid(ctx.book, chapter):
            return SpokenRef(
                ctx.book, chapter, None, None, start, toks[k - 1].end, CONF_CARRY, "carry"
            ), k
        return None
    # "verse 17", "verses 4 to 7" in the current chapter
    if w in VERSE_WORDS and ctx.chapter is not None:
        tail = _verse_and_range(toks, i)
        if tail is not None:
            verse, verse_end, end_i, _, _ = tail
            if is_valid(ctx.book, ctx.chapter, verse, verse_end):
                return SpokenRef(
                    ctx.book,
                    ctx.chapter,
                    verse,
                    verse_end,
                    start,
                    toks[end_i - 1].end,
                    CONF_CARRY,
                    "carry",
                ), end_i
    return None


def parse_references(
    text: str,
    context: RefContext | None = None,
    include_chapters: bool = False,
    include_markers: bool = False,
) -> list[SpokenRef]:
    """All references in `text`, left to right.

    `context` (mutated) supplies and receives the current passage for
    carry-over. Chapter-only references update the context and are returned
    only when `include_chapters` is set.
    """
    toks = _tokenize(text)
    ctx = context if context is not None else RefContext()
    found: list[SpokenRef] = []
    i = 0
    while i < len(toks):
        hit = _book_ref(toks, i, ctx) or _carry_ref(toks, i, ctx)
        if hit is None:
            i += 1
            continue
        ref, i = hit
        if ref.chapter == 0:  # book named, chapter unknown: break carry-over
            ctx.book, ctx.chapter, ctx.verse = ref.book, None, None
            if include_markers:
                found.append(ref)
            continue
        ctx.update(ref)
        if ref.verse is not None or include_chapters:
            found.append(ref)
    return found


# ---------------------------------------------------------------------------
# Rolling-window tracker for live text and caption streams
# ---------------------------------------------------------------------------


@dataclass
class _Segment:
    offset: int  # global char offset of the segment's first char
    text: str
    t_start: float
    t_end: float


class ReferenceTracker:
    """Feeds timed text, returns each spoken reference once.

    Re-parses the last `window_seconds` of text on every feed, so a reference
    split across chunks is found once its last part arrives. A reference is
    new unless one with the same book/chapter/verse was already returned for
    an overlapping span or within the last `window_seconds` (a range that
    grows — "13:4" then "13:4-7" — counts as the same reference). Carry-over
    context older than `context_ttl` seconds is forgotten.
    """

    def __init__(self, window_seconds: float = 15.0, context_ttl: float = 300.0) -> None:
        self.window_seconds = window_seconds
        self.context_ttl = context_ttl
        self._segments: list[_Segment] = []
        self._next_offset = 0
        # (global_start, global_end, time, context_after) for every reference seen.
        self._history: list[tuple[int, int, float, RefContext]] = []
        self._emitted: list[SpokenRef] = []  # global spans, with spoken time
        # SS-080: set once a stale chapter change shows the preacher has moved
        # to a passage whose book we never heard. Cleared by the next spoken
        # book. See _stale_chapter_change.
        self._carry_blocked = False
        self._last_feed_range: tuple[int, int] | None = None

    def reset(self) -> None:
        self.__init__(self.window_seconds, self.context_ttl)

    @property
    def context(self) -> RefContext | None:
        return self._history[-1][3].copy() if self._history else None

    def _time_at(self, offset: int) -> float:
        for seg in self._segments:
            if seg.offset <= offset <= seg.offset + len(seg.text):
                if not seg.text:
                    return seg.t_end
                frac = (offset - seg.offset) / len(seg.text)
                return seg.t_start + frac * (seg.t_end - seg.t_start)
        return self._segments[-1].t_end if self._segments else 0.0

    def feed(self, text: str, t_start: float, t_end: float | None = None) -> list[SpokenRef]:
        text = (text or "").strip()
        t_end = t_start if t_end is None else t_end
        if not text:
            return []
        # SS-080: the global range of the text just fed, so a caller can turn
        # an emitted reference's stream-wide span into one relative to its own
        # text. See span_within_last_feed.
        self._last_feed_range = (self._next_offset, self._next_offset + len(text))
        self._segments.append(_Segment(self._next_offset, text, t_start, t_end))
        self._next_offset += len(text) + 1
        # Drop segments older than the window, but never cut the window inside
        # a reference already seen ("John" | "verse two"): the orphaned tail
        # would be re-read as a carry-over from the previous passage.
        old = 0
        while old < len(self._segments) and t_end - self._segments[old].t_end > self.window_seconds:
            old += 1
        while old > 0:
            last = self._segments[old - 1]
            cut = last.offset + len(last.text)
            if not any(start <= cut < end for start, end, _, _ in self._history):
                break
            old -= 1
        del self._segments[:old]

        window_start = self._segments[0].offset
        base, base_t = next(
            (
                (ctx.copy(), t)
                for _, end, t, ctx in reversed(self._history)
                if end <= window_start and t_end - t <= self.context_ttl
            ),
            (RefContext(), None),
        )
        self._history = [h for h in self._history if h[1] <= window_start]
        joined = " ".join(seg.text for seg in self._segments)
        ctx = base
        new: list[SpokenRef] = []
        # SS-080: snapshot the carried chapter before parsing. `ctx` *is* `base`
        # and parse_references updates it in place as it walks the text, so by
        # the time the guard below runs the "previous" chapter has already been
        # overwritten by the one in this very window.
        base_chapter = base.chapter
        parsed = list(parse_references(joined, ctx, include_chapters=True, include_markers=True))
        # SS-080: was a book actually spoken in this window, or is every book
        # here inherited from `base`? See _stale_chapter_change.
        book_in_window = any(r.kind not in ("carry", "next") for r in parsed)
        if book_in_window:
            self._carry_blocked = False
        for ref in parsed:
            g_start, g_end = window_start + ref.start, window_start + ref.end
            spoken = self._time_at(g_end)
            # SS-080: a stale chapter change must not become context either.
            # The chapter-only marker is recorded before the verse is checked,
            # so dropping just the verse still left the wrong book/chapter in
            # history, and the *next* "verse N" carried from it as an ordinary
            # same-chapter carry — which is how Nehemiah 6:16, :17 and :18
            # followed the dropped Nehemiah 6:14 in the eval captions.
            if self._stale_chapter_change(ref, base_chapter, base_t, t_end, book_in_window):
                self._carry_blocked = True
                continue
            if self._carry_blocked and ref.kind in ("carry", "next"):
                # The book of the passage being read is unknown: carrying the
                # one from before the move only relabels the same wrong guess.
                continue
            self._history.append((g_start, g_end, spoken, self._context_after(ref)))
            if ref.verse is None:
                continue
            if self._may_continue(joined, ref):
                continue  # "thirteen fifty" may become "fifty four": wait
            ref = replace(
                ref,
                start=g_start,
                end=g_end,
                t=round(spoken, 3),
                t_start=round(self._time_at(g_start), 3),
            )
            if self._is_duplicate(ref):
                continue
            self._emitted.append(ref)
            new.append(ref)
        horizon = t_end - max(self.window_seconds, 60.0)
        self._emitted = [r for r in self._emitted if (r.t or 0) >= horizon]
        return new

    def span_within_last_feed(self, ref: SpokenRef) -> tuple[int, int] | None:
        """`ref`'s character span relative to the text last passed to feed().

        Emitted references carry spans measured across the whole stream,
        because the rolling window joins several fragments — and a reference
        can legitimately begin in an earlier one ("John" / "chapter three
        verse sixteen"). Clipped to the latest fragment, such a reference
        gives back only the part of itself that fragment holds, and None when
        it holds none of it (SS-080, for the span SS-081's UI underlines).
        """
        if self._last_feed_range is None or ref.start is None or ref.end is None:
            return None
        feed_start, feed_end = self._last_feed_range
        start, end = max(ref.start, feed_start), min(ref.end, feed_end)
        if start >= end:
            return None
        return start - feed_start, end - feed_start

    def _stale_chapter_change(
        self,
        ref: SpokenRef,
        base_chapter: int | None,
        base_t: float | None,
        t_end: float,
        book_in_window: bool,
    ) -> bool:
        """True when a carried book is too stale to name a *new* chapter.

        SS-080. Carry-over is what lets "verse 32" resolve after "Exodus
        12:31", and it has to reach a fair way back: in the eval captions a
        preacher read Ezekiel 36:25, :26 and :27 with gaps of 49 s and 130 s.
        But the same 300 s window let a stale book name a passage the preacher
        had already left, and every such case was a wrong card:

            Nehemiah 13 carried 245 s -> "chapter 6 ... verse 14"
                really 2 Corinthians 6:14, "be not unequally yoked"
            Joshua 5   carried 136 s -> "chapter 44 ... verse 9"
                really Ezekiel 44:9, "no stranger, uncircumcised in heart"
            John 1     carried 119 s -> "ten verse ten"
                really John 10:10, "the thief cometh"

        Time alone cannot separate those from the good ones — the worst
        legitimate gap (130 s) is longer than the shortest bad one (100 s).
        What does separate them, across all 13 carries checked against
        bible.db, is whether the carry *changes the chapter*: every good one
        kept it, every bad one moved. A preacher moving to a new chapter says
        its book; when the text names a new chapter and no book at all, the
        book was lost by ASR, so we do not know it and must not guess.

        Still allowed inside CHAPTER_CHANGE_CARRY_TTL, which covers "John
        chapter 3 verse 16 ... now chapter 4 verse 1" said in one breath. The
        shortest bad gap above is 100 s, so 30 s leaves a 3x margin either
        way. Only applies when no book was spoken in this window at all.
        """
        if ref.kind not in ("carry", "next") or book_in_window:
            return False
        if base_chapter is None or ref.chapter == base_chapter:
            return False
        return base_t is None or (t_end - base_t) > CHAPTER_CHANGE_CARRY_TTL

    @staticmethod
    def _may_continue(joined: str, ref: SpokenRef) -> bool:
        """A reference that ends the text on a tens word or "hundred" (no
        punctuation after it) may still be growing in the next chunk.

        SS-080: so may one followed by nothing but a range word. Captions and
        transcription chunks split mid-reference often — the eval set has
        "chapter nine from verse six to" / "seven." and "Philippians two five
        down to verse" / "eleven" — and emitting the start verse the moment it
        parses loses the range for good. Waiting only while the range word is
        the *last* thing in the text is self-healing: as soon as any other
        word arrives the reference is emitted as a single verse, so a stray
        trailing "to" costs one chunk of delay rather than the reference.
        """
        tail = joined[ref.end:].strip()
        if tail:
            return _trailing_range_word(tail)
        toks = _tokenize(joined[ref.start : ref.end])
        return bool(toks) and (toks[-1].text in TENS or toks[-1].text == "hundred")

    @staticmethod
    def _context_after(ref: SpokenRef) -> RefContext:
        if ref.chapter == 0:
            return RefContext(ref.book, None, None)
        ctx = RefContext()
        ctx.update(ref)
        return ctx

    def _is_duplicate(self, ref: SpokenRef) -> bool:
        for old in self._emitted:
            if (old.book, old.chapter, old.verse) != (ref.book, ref.chapter, ref.verse):
                continue
            overlaps = ref.start < old.end and old.start < ref.end
            if overlaps or abs((ref.t or 0) - (old.t or 0)) <= self.window_seconds:
                return True
        return False
