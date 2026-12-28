"""SS-087: spotting a Bible book name in interim text, as a cue to decode.

A card cannot be raised before the final that carries the reference, and the
final cannot be emitted before the chunk closes. SS-082 measured what that
costs: the best spoken-to-card median anywhere in that suite was 4.04 s, and
the step responsible is the chunk boundary, not the model. Interim Stage 0 was
meant to get under it and did not, because `tiny.en` garbles exactly the part
that matters — "Macho 1354" for Mark 13:54 — so the parser has no numbers to
read.

What `tiny.en` does get right is the book name. "Ephesians" and "Matthew" are
long, distinctive words, where "thirteen fifty-four" is four syllables of
digits. So the interim is used here as a *trigger only*: when a canonical book
name appears, the chapter and verse are about to be said, and a final-quality
decode a couple of seconds later will have them — without waiting for the
chunk to close.

Only canonical spellings count. Homophones ("effusions" for Ephesians,
"corinth" for Corinthians) are the parser's own guesses at a misheard word,
and the everyday-word books — Numbers, Judges, Job, Song of Solomon, Mark,
Acts — are words a sermon says constantly without meaning the book at all
("the acts of the apostles", "your job", "the numbers tell us"). Triggering an
extra decode on those would spend inference on nothing most times it fired.
That is a deliberately narrower rule than Stage 0's own SAFE_KINDS, which
keeps the weak books because they are real references often enough once a
chapter and verse are attached. Here there is no number yet to vouch for them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from .reference_parser import BOOKS_PATH

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class BookCue:
    """A canonical book name found in interim text."""

    book: str
    # Index of the token the name ends on, so a caller can tell a name at the
    # very end of an interim (numbers still to come) from one already behind.
    end_token: int


@lru_cache(maxsize=1)
def _cue_trie() -> dict:
    """Token-sequence trie of canonical book forms: {token: {..., None: name}}.

    Built from the same `bible_books.json` the parser uses, so a book added
    there is spotted here without a second list to maintain — minus the
    homophones and the everyday-word books, for the reasons in the docstring.
    """
    doc = json.loads(BOOKS_PATH.read_text(encoding="utf-8"))
    ordinals = {int(k): v for k, v in doc["ordinals"].items()}
    trie: dict = {}

    def add(tokens: list[str], name: str) -> None:
        node = trie
        for token in tokens:
            node = node.setdefault(token, {})
        node[None] = name

    for book in doc["books"]:
        if book.get("weak"):
            continue
        for alias in book["aliases"]:
            tokens = _TOKEN_RE.findall(alias.lower())
            if not tokens:
                continue
            if "ordinal" in book:
                for ordinal in ordinals[book["ordinal"]]:
                    add([ordinal, *tokens], book["name"])
            else:
                add(tokens, book["name"])
    return trie


def find_book_cues(text: str) -> list[BookCue]:
    """Every canonical book name in `text`, in the order they appear."""
    tokens = _TOKEN_RE.findall((text or "").lower())
    trie = _cue_trie()
    cues: list[BookCue] = []
    index = 0
    while index < len(tokens):
        node = trie
        matched: tuple[str, int] | None = None
        offset = 0
        while index + offset < len(tokens):
            node = node.get(tokens[index + offset])
            if node is None:
                break
            offset += 1
            if None in node:
                # Longest match wins: "1 John" over "John" when the ordinal
                # is there, and "Song of Songs" over nothing.
                matched = (node[None], index + offset - 1)
        if matched is not None:
            cues.append(BookCue(book=matched[0], end_token=matched[1]))
            index = matched[1] + 1
        else:
            index += 1
    return cues


def new_book_cue(text: str, previous: str | None) -> BookCue | None:
    """The cue to act on in this interim, or None.

    Returns the last canonical book name in `text`, but only when it is not
    the one the previous interim already ended on. Interims are re-decodes of
    a growing buffer, so the same name reappears in pass after pass; acting
    every time would fire a decode per interim interval for one reference.
    """
    cues = find_book_cues(text)
    if not cues:
        return None
    last = cues[-1]
    if previous is not None and last.book == previous:
        return None
    return last
