"""Stage 0 on interim transcription text (SS-082).

A final lands only once the speaker pauses or the chunk ceiling is reached, so
a reference spoken at the start of a phrase waits out the rest of it before
Stage 0 ever sees the words. The interim passes have already read that audio —
they just produce text nobody matches, because interim text gets revised and a
card raised from a draft can be wrong.

Three conditions make it safe enough to raise one anyway:

* **Complete.** At least one more word after the verse number. An interim is a
  prefix of a phrase that is still growing, so "John 3:1" is what "John 3:16"
  looks like a moment before it is finished. A word after the number is the
  cheapest proof the number is done.
* **Stable.** The same reference in two consecutive interims. One pass is a
  hypothesis; two passes that agree is a reading.
* **Named outright.** Explicit (and run-together, "Jeremiah eight 2022") book
  names only, parsed with no carry-over context. A homophone or everyday-word
  book is a guess the parser itself has flagged, and carry-over ("verse 17")
  resolves against a passage the interim does not own.

Everything raised here is provisional until a final says otherwise. The final's
own Stage 0 re-raises the same reference, which merges into the card already on
the deck; a provisional reference that no final confirms is retracted.
"""

from __future__ import annotations

import logging
import re

from .reference_parser import RefContext, SpokenRef, parse_references

logger = logging.getLogger("sermonsync.matching.interim")

# Kinds a provisional card may be built from. Everything but "homophone":
# "Michael 7:18" for Micah, "June 24" for Jude, "axe 2:38" for Acts are the
# parser's own guesses at what a misheard word meant, and a card raised from
# interim text is uncertain enough already. "weak" stays in — it labels the
# everyday-word books (Numbers, Judges, Job, Song of Solomon, Mark, Acts),
# which the parser already guards by demanding a capital letter or an explicit
# "chapter"/":" separator, and dropping them would cost Mark and Acts the
# whole of this stage. Carry-over kinds cannot arise: the parse runs with no
# context, so "verse 17" resolves against nothing.
SAFE_KINDS = frozenset({"explicit", "collapsed", "weak"})

# How many finals may pass without confirming a provisional reference before it
# is retracted. Two, not one: a reference can straddle a cut, in which case the
# first final holds only half of it and the live window joins the rest on the
# next one. One final would retract a card that was about to be confirmed.
CONFIRM_GRACE_FINALS = 2

_WORD = re.compile(r"[A-Za-z0-9]+")


def _complete_in(text: str, ref: SpokenRef) -> bool:
    """Is there at least one more word after this reference in `text`?"""
    return bool(_WORD.search(text[ref.end:]))


def _key(book: str, chapter: int, verse: int) -> str:
    """One reference, ignoring the range end.

    A range that grows ("13:4" then "13:4-7") is the same reference, the same
    way the live window and the operator's deck both treat it.
    """
    return f"{book} {chapter}:{verse}"


def card_key(card: dict) -> str:
    return _key(card["book"], card["chapter"], card["verse"])


class InterimStage0:
    """The gate between interim text and the suggestion deck.

    `hydrate` turns a parsed reference into a card (the Stage 0 matcher's own
    `_hydrate`, so the text, version and confidence come from one place).
    """

    def __init__(self, hydrate) -> None:
        self._hydrate = hydrate
        # Reference keys seen in the previous interim, for the stability check.
        self._previous: set[str] = set()
        # Raised and not yet confirmed: key -> [card, finals seen since].
        self._provisional: dict[str, list] = {}

    def reset(self) -> None:
        """A new stream: forget what the last one was in the middle of saying."""
        self._previous.clear()
        self._provisional.clear()

    def feed(self, text: str, trusted: bool = False) -> list[dict]:
        """Cards for references this interim and the one before it agree on.

        SS-087: `trusted` text is a cue decode — the same model the finals use,
        run early on the buffered audio because a book name was heard. The
        stability check exists because `tiny.en` text is a draft that gets
        revised, and that reasoning does not apply to a final-quality read, so
        one pass is enough. Completeness and SAFE_KINDS still hold, and the
        card is still provisional: only a final confirms it. A trusted pass
        also leaves `_previous` alone, so it neither satisfies nor breaks the
        interim chain running alongside it.
        """
        try:
            refs = parse_references(text, RefContext())
        except Exception:
            logger.exception("interim stage 0 failed to parse: %r", text)
            self._previous.clear()
            return []
        # Stability and completeness are separate questions. A reference the
        # last interim also read is stable even if the speaker had not yet got
        # past the number then — "John 3 1" into "John 3 16" is one reading
        # growing, and holding the stability check to finished references too
        # would cost a whole interim interval on every reference.
        current = {
            _key(r.book, r.chapter, r.verse): r
            for r in refs
            if r.verse is not None and r.kind in SAFE_KINDS
        }
        stable = [
            (key, ref)
            for key, ref in current.items()
            if (trusted or key in self._previous)
            and key not in self._provisional
            and _complete_in(text, ref)
        ]
        if not trusted:
            self._previous = set(current)

        cards = []
        for key, ref in stable:
            try:
                card = self._hydrate(ref)
            except Exception:
                logger.exception("interim stage 0 failed to hydrate: %s", ref.reference)
                continue
            if card is None:
                continue
            # Marked all the way to the operator's deck, so a card the finals
            # never confirm can be taken back without touching one they did.
            card = {**card, "provisional": True}
            self._provisional[key] = [card, 0]
            cards.append(card)
        return cards

    def settle(self, final_cards: list[dict]) -> list[dict]:
        """Age the provisional cards against one final. Returns the retractions.

        A final that names a provisional reference confirms it: the card it
        raises carries no provisional flag, so merging it into the deck clears
        the mark. A reference still unconfirmed after CONFIRM_GRACE_FINALS is
        one this stage got wrong, and the card goes.
        """
        confirmed = {card_key(c) for c in final_cards}
        retracted = []
        for key in list(self._provisional):
            entry = self._provisional[key]
            if key in confirmed or self._covers_a_confirmed_verse(entry[0], final_cards):
                del self._provisional[key]
                continue
            entry[1] += 1
            if entry[1] >= CONFIRM_GRACE_FINALS:
                card = entry[0]
                del self._provisional[key]
                logger.info("retracting unconfirmed interim suggestion: %s", card["reference"])
                retracted.append({
                    "reference": card["reference"],
                    "book": card["book"],
                    "chapter": card["chapter"],
                    "verse": card["verse"],
                })
        return retracted

    @staticmethod
    def _covers_a_confirmed_verse(card: dict, final_cards: list[dict]) -> bool:
        """Does a provisional *range* contain a verse a final named?

        "Luke 6:13 to 24" raised from an interim, and the final that follows
        naming only verse 17 out of it, is the same reading — the deck folds
        that single verse into the range card rather than showing both, so
        taking the range back would discard the card the operator is looking
        at. Only this direction: a confirmed verse outside the range confirms
        nothing.
        """
        end = card.get("verse_end")
        if not end or end <= card["verse"]:
            return False
        return any(
            c["book"] == card["book"]
            and c["chapter"] == card["chapter"]
            and card["verse"] <= c["verse"] <= end
            for c in final_cards
        )

    @property
    def pending(self) -> int:
        return len(self._provisional)
