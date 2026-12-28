"""Scripture-matching pipeline orchestrator (SS-021).

Runs the stages in a cascade, short-circuiting as soon as a stage produces a
result at or above its confidence threshold (cheap stages first, expensive LLM/
semantic only as needed). Stage 0 — explicitly spoken references ("John 3:16",
"Romans chapter eight verse twenty-eight") — runs before the four matchers.
Results from the stages that ran are merged and deduplicated (same verse ->
highest confidence), tagged with their source stage, and sorted by confidence.

SS-075: `spoken_only` (on by default) stops after Stage 0. Stages 1-4 matched
any sentence that shared words with a verse and flooded the deck (about 0.5 %
precision against about 86 % for Stage 0), and their index builds compete with
Whisper for CPU. The persisted `matching.spoken_only` setting turns them back on.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from dataclasses import dataclass

from ws_hub import manager

from .version import set_active_version

logger = logging.getLogger("sermonsync.matching.orchestrator")


# Words that carry no scriptural signal on their own. A sentence made only of
# these is filler, not something to match.
_FILLER_WORDS = frozenset(
    {
        "a", "ah", "all", "am", "and", "are", "as", "at", "be", "but", "bye",
        "do", "for", "get", "go", "going", "good", "got", "he", "hello", "her",
        "hey", "hi", "him", "his", "i", "in", "is", "it", "its", "just", "know",
        "like", "me", "mhm", "my", "no", "not", "of", "off", "oh", "ok", "okay",
        "on", "one", "or", "our", "out", "right", "run", "said", "see", "she",
        "so", "thank", "thanks", "that", "the", "their", "them", "then",
        "there", "they", "this", "to", "uh", "um", "up", "us", "very", "was",
        "we", "well", "what", "when", "who", "why", "will", "with", "yeah",
        "yes", "you", "your",
    }
)

# Minimum words before a sentence is worth matching at all.
MIN_MATCH_WORDS = 3


def has_substance(sentence: str) -> bool:
    """Whether a transcript line carries enough signal to be worth matching."""
    words = re.findall(r"[a-z0-9']+", (sentence or "").lower())
    # A scripture reference ("John 3:16") is always worth matching, however short.
    if re.search(r"\d+\s*[:.]\s*\d+", sentence or ""):
        return True
    if len(words) < MIN_MATCH_WORDS:
        return False
    return any(w not in _FILLER_WORDS for w in words)


@dataclass
class PipelineThresholds:
    spoken: float = 0.85    # Stage 0 short-circuit
    trie: float = 0.95      # Stage 1 short-circuit
    keyword: float = 0.85   # Stage 2 short-circuit
    llm: float = 0.75       # Stage 3 short-circuit
    min_confidence: float = 0.35  # drop weaker-than-this suggestions


class PipelineOrchestrator:
    def __init__(
        self,
        thresholds: PipelineThresholds | None = None,
        trie=None,
        keyword=None,
        llm=None,
        semantic=None,
        spoken=None,
        spoken_only: bool = True,
        interim_stage0: bool = False,
    ) -> None:
        self.thresholds = thresholds or PipelineThresholds()
        self.spoken_only = spoken_only
        # SS-082: Stage 0 on interim text as well as finals. Off until the
        # harness says it clears the gates — a card raised from a draft is a
        # wrong-verse card if the draft was wrong.
        self.interim_stage0 = interim_stage0
        self._interim = None
        self._interim_retractions: list[dict] = []
        self._spoken = spoken
        self._trie = trie
        self._keyword = keyword
        self._llm = llm
        self._semantic = semantic
        self._async_match_lock = None
        self._semantic_disabled = False
        # SS-080: fragments already put through Stage 0 by
        # match_fragment_and_emit, so the sentence built from them is not
        # matched a second time. See _covered_by_fragments.
        self._fragments_fed: deque[str] = deque(maxlen=64)

    def set_version(self, version: str) -> str:
        """Switch all matcher stages to a new imported Bible version."""
        active = set_active_version(version)
        self._trie = None
        self._keyword = None
        self._semantic = None
        self._semantic_disabled = False
        return active

    # Lazy accessors so the (heavy) matchers build only when first used.
    def _spoken_m(self):
        if self._spoken is None:
            from .spoken_matcher import get_matcher
            self._spoken = get_matcher()
        return self._spoken

    def _interim_m(self):
        """SS-082: the interim gate, hydrating through Stage 0's own matcher so
        card text, version and confidence come from one place."""
        if self._interim is None:
            from .interim_stage0 import InterimStage0
            self._interim = InterimStage0(self._spoken_m()._hydrate)
        return self._interim

    def reset_spoken(self) -> None:
        """Forget Stage 0's rolling window, carry-over and dedupe (a new stream)."""
        self._spoken_m().reset()
        if self._interim is not None:
            self._interim.reset()

    def _trie_m(self):
        if self._trie is None:
            from .trie_matcher import get_matcher
            self._trie = get_matcher()
        return self._trie

    def _keyword_m(self):
        if self._keyword is None:
            from .keyword_matcher import get_matcher
            self._keyword = get_matcher()
        return self._keyword

    def _llm_m(self):
        if self._llm is None:
            from .llm_matcher import get_matcher
            self._llm = get_matcher()
        return self._llm

    def _semantic_m(self):
        if self._semantic is None:
            from .semantic_matcher import get_matcher
            self._semantic = get_matcher()
        return self._semantic

    @staticmethod
    def _max_conf(results: list[dict]) -> float:
        return max((r["confidence"] for r in results), default=0.0)

    def match(
        self, sentence: str, context: list[str] | None = None, spoken: list[dict] | None = None
    ) -> list[dict]:
        """Run the cascade and return merged, sorted suggestions.

        `spoken` carries Stage 0 results already computed by the live path
        (its rolling window); otherwise Stage 0 parses `sentence` with
        carry-over from `context`.
        """
        collected: list[dict] = []
        stages_run: list[int] = []

        # Stage 0 — explicitly spoken references
        s0 = spoken if spoken is not None else self._spoken_m().match(sentence, context)
        collected.extend(s0)
        stages_run.append(0)
        if self.spoken_only or self._max_conf(s0) >= self.thresholds.spoken:
            return self._finalize(collected, stages_run)

        # Stage 1 — Trie (explicit quotes)
        s1 = self._trie_m().match(sentence)
        collected.extend(s1)
        stages_run.append(1)
        if self._max_conf(s1) >= self.thresholds.trie:
            return self._finalize(collected, stages_run)

        # Stage 2 — Keyword / BM25
        s2 = self._keyword_m().match(sentence)
        collected.extend(s2)
        stages_run.append(2)
        if self._max_conf(s2) >= self.thresholds.keyword:
            return self._finalize(collected, stages_run)

        # Stage 3 — Contextual LLM
        s3 = self._llm_m().match(sentence, context)
        collected.extend(s3)
        stages_run.append(3)
        if self._max_conf(s3) >= self.thresholds.llm:
            return self._finalize(collected, stages_run)

        # Stage 4 — Neural / semantic (final fallback, low-confidence). A
        # broken vector store is disabled for the process after its first
        # failure, rather than retried for every sentence.
        if not self._semantic_disabled:
            try:
                s4 = self._semantic_m().match(sentence)
            except Exception:
                logger.exception("stage 4 (semantic) matcher failed; disabling it for this run")
                self._semantic_disabled = True
                s4 = []
            collected.extend(s4)
            stages_run.append(4)
        return self._finalize(collected, stages_run)

    def _finalize(self, results: list[dict], stages_run: list[int]) -> list[dict]:
        best: dict[tuple, dict] = {}
        sources: dict[tuple, set[int]] = {}
        for r in results:
            if r["confidence"] < self.thresholds.min_confidence:
                continue
            key = (r["book"], r["chapter"], r["verse"])
            sources.setdefault(key, set()).add(r["stage"])
            if key not in best or r["confidence"] > best[key]["confidence"]:
                best[key] = r

        merged = []
        for key, r in best.items():
            item = dict(r)
            item["source_stages"] = sorted(sources[key])
            item["confidence_pct"] = round(item["confidence"] * 100, 1)
            merged.append(item)
        merged.sort(key=lambda m: m["confidence"], reverse=True)
        logger.debug("pipeline ran stages %s -> %d suggestions", stages_run, len(merged))
        return merged

    def build_payload(
        self, sentence: str, context: list[str] | None = None, spoken: list[dict] | None = None
    ) -> dict:
        results = self.match(sentence, context, spoken)
        return {
            "type": "suggestions",
            "sentence": sentence,
            "results": self._payload_results(results),
        }

    @staticmethod
    def _payload_results(results: list[dict]) -> list[dict]:
        """The fields the UI is sent for each match.

        An explicit whitelist, so a matcher's internal bookkeeping does not
        leak onto the wire. That also means a new field has to be added here
        to exist for the UI at all: `verse_end` was produced by the spoken
        matcher and dropped here, so SS-081's range handling — the range title,
        the "+N more" hint, the span highlight and folding a single verse into
        a range that already covers it — never had the data to work from. A
        card for "Ephesians 2:5-6" arrived as a plain Ephesians 2:5.
        """
        return [
            {
                "reference": r["reference"],
                "book": r["book"],
                "chapter": r["chapter"],
                "verse": r["verse"],
                # None for a single verse; the last verse of a spoken range.
                "verse_end": r.get("verse_end"),
                "text": r["text"],
                "version": r["version"],
                "confidence": r["confidence"],
                "confidence_pct": r["confidence_pct"],
                "stage": r["stage"],
                "source_stages": r["source_stages"],
                # SS-082: raised from interim text and not yet confirmed by a
                # final. Always sent, never omitted: the deck merges an
                # incoming card over the one it already holds, so a final's
                # card has to carry `False` to clear an earlier `True`.
                "provisional": bool(r.get("provisional")),
            }
            for r in results
        ]

    async def match_fragment_and_emit(
        self, fragment: str, timestamp: float | None = None
    ) -> dict | None:
        """SS-078: Stage 0 on a final fragment, without waiting for a sentence.

        Sentence assembly waits for `. ? ! ;` or a silence gap, so "turn with
        me to John 3 16" with no punctuation could sit in the buffer until the
        speaker's next phrase — seconds of delay on the one stage that carries
        the whole pipeline's recall in spoken_only mode.

        Only an actual reference from the live window emits here. The window
        joins references split across fragments and yields each one once, so
        the sentence that arrives later feeds the same window, gets nothing
        back, and emits nothing — no duplicate card. Unlike the sentence path
        this does not consult `mentions_reference`: that heuristic is for
        deciding whether to spend the guessing stages, and on half a phrase it
        would fire on text that names no verse yet.
        """
        spoken = self.feed_fragment(fragment, timestamp)
        return await self.emit_fragment_results(fragment, spoken)

    def feed_fragment(self, fragment: str, timestamp: float | None = None) -> list[dict]:
        """Stage 0 over a final fragment, without emitting anything.

        SS-080: separate from the emit so the caller can put each reference's
        canonical form and character span into the transcription event before
        broadcasting it. Cheap enough to run on the hot path — tokenising,
        a regex walk and a verse lookup, no model — which is the reason the
        event can carry them at all.
        """
        try:
            spoken = self._spoken_m().feed(
                fragment, timestamp if timestamp is not None else time.time()
            )
        except Exception:
            logger.exception("stage 0 (spoken references) failed on fragment")
            return []
        self._fragments_fed.append(_normalize_for_coverage(fragment))
        # SS-082: every final ages the provisional cards, including the many
        # that name no verse at all — an interim reading that no final repeats
        # is exactly the case this has to catch.
        if self.interim_stage0 and self._interim is not None:
            try:
                self._interim_retractions.extend(self._interim.settle(spoken))
            except Exception:
                logger.exception("interim stage 0 failed to settle")
        return spoken

    def has_interim_retractions(self) -> bool:
        """SS-082: whether a provisional card is waiting to be taken back."""
        return bool(self._interim_retractions)

    async def emit_interim_results(self, text: str, trusted: bool = False) -> dict | None:
        """SS-082: Stage 0 over one interim hypothesis.

        Called from the interim pass itself, so it only ever runs when interims
        run at all — on a machine where they are off (CPU-only, by default
        since SS-082) this stage does not exist.
        """
        if not text:
            return None
        # SS-087: a cue decode is final-quality text, so it raises a card
        # whether or not interim Stage 0 is running on the tiny.en passes —
        # those are two separate settings answering to two separate costs.
        if not (self.interim_stage0 or trusted):
            return None
        try:
            cards = self._interim_m().feed(text, trusted=trusted)
        except Exception:
            logger.exception("interim stage 0 failed")
            return None
        if not cards:
            return None
        payload = {
            "type": "suggestions",
            "sentence": text,
            "results": self._payload_results(self._finalize(cards, [0])),
        }
        if not payload["results"]:
            return None
        await self._emit(payload)
        return payload

    async def emit_fragment_results(self, fragment: str, spoken: list[dict]) -> dict | None:
        """Broadcast the cards for references feed_fragment already found, and
        take back any provisional card the finals never confirmed (SS-082)."""
        while self._interim_retractions:
            # Broadcast, not _emit: a retraction is not a suggestion and has no
            # business in the session archive as one. What the archive should
            # hold is the reading that was made, and the card the provisional
            # one was taken back in favour of is recorded on its own.
            await manager.broadcast_json({
                "type": "suggestion_retracted",
                **self._interim_retractions.pop(0),
                "reason": "unconfirmed",
            })
        if not spoken:
            return None
        payload = {
            "type": "suggestions",
            "sentence": fragment,
            "results": self._payload_results(self._finalize(spoken, [0])),
        }
        if payload["results"]:
            await self._emit(payload)
        return payload

    async def match_and_emit(
        self, sentence: str, context: list[str] | None = None, timestamp: float | None = None
    ) -> dict | None:
        """Run the pipeline off-loop and broadcast suggestions over the WS hub."""
        import asyncio

        # Stage 0 first, before the substance filter: "verse 17" is two words
        # and still names a verse. The live window joins references split
        # across sentences and suggests each spoken reference once; a sentence
        # that names a verse already suggested yields nothing new, and it is
        # not handed to the guessing stages either.
        try:
            # SS-080: Stage 0 only sees the part of this sentence it has not
            # already matched as a fragment. Re-feeding matched text produces
            # the same references again — and does, because the tracker sees a
            # fresh span at a later time and its duplicate check only looks
            # back one window. In SS-079 run E a 38 s sentence still beginning
            # "verse 2 same scripture for sarah conceived" was flushed 32 s
            # after that fragment had already raised Genesis 21:2, and raised
            # it a second time. The captions hold no second mention there: the
            # duplicate was ours. Matching the remainder rather than skipping
            # the whole sentence keeps a reference that only the sentence
            # carries, which is what happens when the buffer predates fragment
            # matching or a final is re-transcribed differently.
            unseen = self._uncovered_by_fragments(sentence)
            if not unseen:
                spoken = []
            else:
                spoken = self._spoken_m().feed(
                    unseen, timestamp if timestamp is not None else time.time()
                )
            names_verse = bool(spoken) or self._spoken_m().mentions_reference(sentence, context)
        except Exception:
            logger.exception("stage 0 (spoken references) failed")
            spoken, names_verse = [], False
        if names_verse:
            payload = {
                "type": "suggestions",
                "sentence": sentence,
                "results": self._payload_results(self._finalize(spoken, [0])),
            }
            if payload["results"]:
                await self._emit(payload)
            return payload

        if not has_substance(sentence):
            # Filler ("Thank you.", "Yeah") matches thanksgiving/affirmation
            # verses perfectly well, which is how the deck fills with cards
            # nobody asked for. Cheaper and cleaner to never match it.
            logger.debug("skipping low-substance sentence: %r", sentence)
            return {"type": "suggestions", "sentence": sentence, "results": []}

        if self.spoken_only:
            logger.debug("spoken_only mode: skipping broad matching for: %r", sentence)
            return {"type": "suggestions", "sentence": sentence, "results": []}

        try:
            # Matchers build large in-memory indexes on first use. Keep one
            # sentence at a time in flight so those builds cannot race each
            # other and multiply CPU/IO pressure during live transcription.
            if self._async_match_lock is None:
                self._async_match_lock = asyncio.Lock()
            async with self._async_match_lock:
                payload = await asyncio.to_thread(self.build_payload, sentence, context, [])
        except Exception:
            # Fire-and-forget task — never let a matcher bug take down the
            # asyncio loop's exception logging for the whole session.
            logger.exception("scripture matching failed for sentence")
            return None
        if payload["results"]:
            await self._emit(payload)
        return payload

    def _uncovered_by_fragments(self, sentence: str) -> str:
        """The part of `sentence` Stage 0 has not already seen as a fragment.

        Sentences are assembled from the same finals that were matched as
        fragments, so this is usually empty. Whatever is left goes through
        Stage 0 on its own.
        """
        if not self._fragments_fed:
            return sentence
        remainder = _normalize_for_coverage(sentence)
        if not remainder:
            return sentence
        for fragment in self._fragments_fed:
            if fragment and fragment in remainder:
                remainder = remainder.replace(fragment, " ")
        return remainder.strip()

    async def _emit(self, payload: dict) -> None:
        await manager.broadcast_json(payload)
        # SS-044: tie generated suggestions to the active session.
        from ..session.manager import get_manager

        get_manager().record_event("suggestion", payload)


def _normalize_for_coverage(text: str) -> str:
    """Letters, digits and single spaces only — what two renderings of the
    same speech have in common once punctuation and case are set aside."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


SPOKEN_ONLY_SETTING = "matching.spoken_only"


def setting_as_bool(value) -> bool:
    """Read a settings value as a flag; "false"/"0"/"off" strings are False."""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "off", "no")
    return bool(value)

_orchestrator = PipelineOrchestrator()


def get_orchestrator() -> PipelineOrchestrator:
    return _orchestrator


INTERIM_STAGE0_SETTING = "matching.interim_stage0"
# SS-087: the book-name cue decode. Off until it is measured — it spends an
# extra final-quality pass per reference, and the gates it has to clear
# (spoken-to-card median under 3 s on Christmas, no added wrong-verse cards,
# recall no worse) have not been run yet.
CUE_DECODE_SETTING = "matching.cue_decode"


def apply_persisted_interim_stage0() -> None:
    """Restore the persisted `matching.interim_stage0` setting (default off)."""
    from ..config.store import get_store

    try:
        saved = get_store().get_setting(INTERIM_STAGE0_SETTING, False)
        _orchestrator.interim_stage0 = setting_as_bool(saved)
    except Exception:
        logger.exception(
            "could not restore %s; keeping interim matching off", INTERIM_STAGE0_SETTING
        )
        _orchestrator.interim_stage0 = False


def apply_persisted_spoken_only() -> None:
    """Restore the persisted `matching.spoken_only` setting (default on)."""
    from ..config.store import get_store

    try:
        saved = get_store().get_setting(SPOKEN_ONLY_SETTING, True)
        _orchestrator.spoken_only = setting_as_bool(saved)
    except Exception:
        logger.exception("could not restore %s; keeping spoken-only matching", SPOKEN_ONLY_SETTING)
        _orchestrator.spoken_only = True
