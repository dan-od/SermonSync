"""Streaming transcription driver (SS-013).

Accumulates VAD-passed speech PCM (fed from the capture thread) and runs Whisper
inference at a configurable interval, emitting transcription events over the WS
hub. Inference runs in a worker thread so the event loop stays responsive.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from ws_hub import manager

from ..eval import tap
from ..matching.book_cue import new_book_cue
from ..monitoring import monitor
from . import whisper_engine
from .buffer import transcript_buffer
from .loops import clip_loop, find_loop

logger = logging.getLogger("sermonsync.transcription.streaming")
STALE_BUFFER_SECONDS = 3.0


def _hangover_seconds() -> float:
    """How long the VAD keeps calling it speech after the last loud frame.

    SS-078: those frames are still forwarded, so `_last_feed_ts` keeps moving
    for the whole hangover and the silence timer only starts once it expires.
    The real end of speech is that much earlier than the last fed frame, and
    the latency budget has to say so. Read, never changed, from the detector.
    """
    try:
        from ..audio import vad

        return max(0.0, float(vad.get_detector().hangover_ms) / 1000.0)
    except Exception:  # a detector without a hangover, or none built yet
        return 0.0
# Interim-pass modes: re-run the main model, skip interim passes, or run them
# on a small model so they stop competing with finals for compute.
PARTIAL_MODES = ("main", "off", "tiny.en", "base.en")

# SS-090: the interim default per backend, stated outright instead of derived
# from accelerated(). SS-082's rule was "tiny.en when a GPU carries inference",
# and it was measured on Metal, where an interim arrives while the sentence is
# still being spoken. That premise does not hold for every GPU backend, so the
# backends whose interim behaviour has actually been measured say so here and
# the rest fall through to the accelerated() rule.
#
#   mlx-whisper  "tiny.en"  SS-077/SS-082 on M-series: the interim pass was
#                           61-72% of all inference, and moving the anchor
#                           window from "main" to "off" took the realtime
#                           factor 0.869 -> 0.256 with the spoken-to-card
#                           median flat. A small interim model keeps the live
#                           word feed for a fraction of that.
#
#   whisper.cpp  "off"      SS-090 on a Radeon 680M, large-v3-turbo, the same
#                           420 s anchor window. With interims off the backend
#                           runs at realtime factor 0.424/0.426. Letting SS-082
#                           turn them on took it to 0.943 - per-chunk p95 1.225,
#                           over the line - with interim passes at 215.4 s of
#                           inference against the finals' 180.7 s, i.e. 54.4% of
#                           all inference and more than the finals themselves,
#                           and late frames 8-17 -> 64. Finals were unharmed
#                           (2.762 s vs 2.743/2.768 p50), so this is not a
#                           latency regression; it is three-quarters of the
#                           headroom the GPU just bought.
#
#                           And the interim does not arrive in time to be what
#                           an interim is for: first interim 6.049 s after
#                           speech start against SS-078's <= 1.0 s target, on a
#                           6.77 s median chunk - so it lands about when the
#                           chunk is cut, with the final 2.76 s behind it. The
#                           loop is single-threaded and each final holds it for
#                           ~2.4 s, so interim passes queue behind finals: 395
#                           ran, and every utterance's first one was late.
#
#                           If that queueing is ever fixed so an interim can
#                           pre-empt or run alongside a final, re-measure and
#                           revisit this entry - tiny.en may well be affordable
#                           here once it can actually land early.
PARTIAL_MODE_BY_BACKEND = {
    "mlx-whisper": "tiny.en",
    "whisper.cpp": "off",
}


def default_partial_mode() -> str:
    """The interim mode this machine should start in (SS-082).

    Measured both ways. On Metal (M-series, mlx-whisper, large-v3-turbo) the
    interim pass is 61-72% of all inference and buys nothing an operator can
    see: switching the anchor window from "main" to "off" took the realtime
    factor from 0.869 to 0.256 and left the spoken-reference-to-card median
    flat at 7.6 s. A small interim model keeps the live word feed for a
    fraction of that cost, so accelerated machines get "tiny.en".

    On CPU-only there is no such headroom. On a Ryzen 9 6900HS with
    faster-whisper cpu/int8 the realtime factor is around 1.0 and finals land
    7-9 s after the speech they cover: interims barely run at all, and the few
    that do are taken straight out of the finals' budget. The same window with
    interims off caught 3 of 3 spoken references against 2 of 3 with them on.
    So CPU-only starts "off" and the operator gets `latency_warning` telling
    them the machine cannot keep up with the speaker.

    SS-090: backends whose interim behaviour has been measured are named in
    PARTIAL_MODE_BY_BACKEND and answer from there. The accelerated() rule below
    is the fallback for the rest — today that is faster-whisper, on CUDA or on
    CPU, which SS-090 did not change.

    An explicit choice in Settings still wins; see apply_persisted_partials.
    """
    try:
        explicit = PARTIAL_MODE_BY_BACKEND.get(whisper_engine.selected_backend())
        if explicit is not None:
            return explicit
    except Exception:  # never let backend selection stop the sidecar starting
        logger.exception("could not tell which backend will carry inference")
        return "off"
    try:
        return "tiny.en" if whisper_engine.accelerated() else "off"
    except Exception:  # never let a backend probe stop the sidecar starting
        logger.exception("could not tell whether inference is accelerated")
        return "off"

# Whisper copies a prompt's style and spelling: written references and local
# names, not instructions. Well under the 224-token prompt limit.
STYLE_PROMPT = (
    "Turn with me to John 3:16, 1 Corinthians 13:4-7 and Philippians 4:13. "
    "Foursquare Gospel Church."
)
FINAL_TAIL_CHARS = 200

# Text Whisper produces from silence, music and noise (its training data's
# subtitle credits). Dropped only when a chunk yields nothing else.
HALLUCINATION_PHRASES = frozenset({
    "thank you", "thank you very much", "thanks", "thanks for watching",
    "thank you for watching", "thank you so much for watching", "please subscribe",
    "like and subscribe", "you", "bye", "bye bye", "music", "applause",
})
HALLUCINATION_PREFIXES = ("subtitles by", "captions by", "transcription by", "translated by")
# A chunk this short that decodes to one or two words is almost always noise
# or music read as speech ("Three", "Zoom!", "haha"). Measured on six sermon
# runs with the VAD fix: catches 13 of 28 caption-free finals and drops 12 of
# 13,435 real words. A no_speech_prob/avg_logprob rule did far worse
# (3 caught, 2.2% of real words lost): most hallucinations score as speech.
# faster-whisper already skips segments with no_speech > 0.6 and logprob < -1.
# SS-084: seconds of the previous chunk carried into the next. 0.75 s on
# measurement: over five paired runs on three clips (the SS-083 anchor, the
# Christmas and Monday reference clips) reference recall was higher with it on
# in every pair — 38/60 to 46/60 on the two clips run twice — and wrong verses
# halved, 8 to 4. It is close to free on Metal: 13-16% more audio per chunk
# cost no measurable extra inference time, because per-call overhead dominates
# at this chunk size. Unmeasured on the faster-whisper CPU int8 fallback, where
# it may not be; SERMONSYNC_CHUNK_OVERLAP=0 turns it off.
DEFAULT_CHUNK_OVERLAP = 0.75
# How many of the previous chunk's trailing words to keep for the
# overlap de-duplicator. One second of speech is ~3 words; 16 is generous
# headroom and bounds the comparison.
OVERLAP_TAIL_WORDS = 16
# SS-084 fix: how many of the tail's trailing words the match may ignore.
# A chunk's last word IS the overlap's leading edge, and the two passes
# routinely render it differently — "...of the apocalypse" against "acts of
# the apostles...", "...headquarters of which" against "headquarters of
# witches...". An exact suffix/prefix test then matches nothing at all and the
# whole overlap is duplicated into the transcript. Measured over the SS-087
# part-3 runs, 40% of Christmas and 67% of Monday mid-speech seams stripped
# nothing. Dropping one trailing word recovers every seam recorded there.
OVERLAP_SKIP_TAIL_WORDS = 2
# Having skipped, the evidence is weaker, so a single matching word no longer
# counts. The asymmetry is deliberate and runs through all of this: a
# duplicate left in is untidy, a word wrongly deleted can take a verse
# reference with it, so every doubtful case keeps the words.
OVERLAP_MIN_MATCH_AFTER_SKIP = 2
# Fast English preaching runs about 4 words/second (see loops.py); 6 leaves
# headroom. The overlap cannot have duplicated more words than fit in its own
# duration, so a longer repeat is the speaker repeating themselves — "holy,
# holy, holy", a verse read twice — and must survive. Floored, not rounded up,
# because the conservative direction is to strip less.
OVERLAP_MAX_WORDS_PER_SECOND = 6.0
SHORT_CHUNK_SECONDS = 1.2
SHORT_CHUNK_MAX_WORDS = 2
# SS-087: the temperatures a looping chunk is re-decoded at. Above the live
# ladder's [0.0, 0.4] — the point is to shake the decoder out of the groove it
# is stuck in, and a loop that survived 0.4 will survive it again.
LOOP_RETRY_TEMPERATURES = (0.6, 1.0)
# SS-087: how long after a book name is heard the cue decode runs. "Ephesians
# chapter one verse twenty-one" takes about two seconds to say after the book
# name, so this is the wait for the numbers to be in the audio at all. Too
# early and the decode has a book and no verse; too late and the chunk has
# closed and its own final got there first.
CUE_DECODE_DELAY_SECONDS = 2.0
# Below this there is not enough audio for a final-quality pass to beat the
# interim that armed it.
CUE_DECODE_MIN_SECONDS = 1.0
# How far ahead to look for a cut before starting a cue decode. Once the decode
# holds the engine guard, a cut that falls due has to wait for it — the same
# exposure a main-engine interim has. Checking only the present leaves that
# window wide open, so a cut due within roughly one decode's time stands the
# cue down instead. It costs nothing worth having: a cue this close to the end
# of a chunk would be overtaken by that chunk's own final anyway.
CUE_DECODE_LOOKAHEAD_SECONDS = 1.5


def _bare(text: str) -> str:
    return " ".join("".join(c if c.isalnum() or c == " " else " " for c in text.lower()).split())


def hallucination_reason(
    segment: dict, alone: bool, chunk_seconds: float | None = None
) -> str | None:
    """Why a segment should be dropped, or None to keep it."""
    bare = _bare(segment.get("text") or "")
    if (
        alone
        and chunk_seconds is not None
        and chunk_seconds < SHORT_CHUNK_SECONDS
        and len(bare.split()) <= SHORT_CHUNK_MAX_WORDS
    ):
        return "short_chunk"
    if alone and (bare in HALLUCINATION_PHRASES or bare.startswith(HALLUCINATION_PREFIXES)):
        return "blocklist"
    return None

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None


def _env_overlap_seconds() -> float:
    """SS-084: `SERMONSYNC_CHUNK_OVERLAP`, the chunk-seam overlap in seconds.

    DEFAULT_CHUNK_OVERLAP unless set; `0` turns the overlap off.
    """
    raw = os.environ.get("SERMONSYNC_CHUNK_OVERLAP", "").strip()
    if not raw:
        return DEFAULT_CHUNK_OVERLAP
    try:
        return max(0.0, min(float(raw), 3.0))
    except ValueError:
        logger.warning("ignoring SERMONSYNC_CHUNK_OVERLAP=%r: not a number", raw)
        return DEFAULT_CHUNK_OVERLAP


def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.lower())


def overlap_strip_cap(overlap_seconds: float) -> int:
    """The most words an overlap of this length could itself have duplicated.

    Anything longer is the speaker repeating themselves, not the decoder
    reading the same audio twice, so it is out of this function's reach.
    """
    return max(1, int(overlap_seconds * OVERLAP_MAX_WORDS_PER_SECOND))


def overlap_repeat_words(
    prev_tail: str,
    text: str,
    max_strip_words: int | None = None,
    max_words: int = OVERLAP_TAIL_WORDS,
) -> int:
    """How many of `text`'s leading words repeat the end of `prev_tail`.

    SS-084: with a chunk overlap the next chunk re-transcribes the last
    fraction of a second of the previous one, so its first words are usually
    ones already shown. Matching is on words with punctuation and case
    stripped, because the two passes see different amounts of context and
    rarely punctuate the seam the same way.

    The exact suffix/prefix test this started as failed on most real seams,
    because the previous chunk's final word is the overlap's own leading edge
    and is often the one word the two passes disagree about. So the match is
    retried with up to OVERLAP_SKIP_TAIL_WORDS of the tail's trailing words
    ignored.

    Caution is asymmetric by design. An exact match is tried first and the
    longest one wins; a match found only after skipping must be at least
    OVERLAP_MIN_MATCH_AFTER_SKIP words; and nothing beyond `max_strip_words`
    is ever touched, so deliberate repetition outlives this function. Returns
    0 whenever the evidence is thin — a duplicate on screen costs the operator
    far less than a deleted verse reference.
    """
    tail_words = _words(prev_tail)[-max_words:]
    new_words = _words(text)
    if not tail_words or not new_words:
        return 0
    if max_strip_words is None:
        max_strip_words = overlap_strip_cap(DEFAULT_CHUNK_OVERLAP)
    cap = min(max_strip_words, len(new_words), max_words)
    if cap <= 0:
        return 0
    for skip in range(OVERLAP_SKIP_TAIL_WORDS + 1):
        available = tail_words[: len(tail_words) - skip] if skip else tail_words
        if not available:
            break
        floor = 1 if skip == 0 else OVERLAP_MIN_MATCH_AFTER_SKIP
        for k in range(min(len(available), cap), floor - 1, -1):
            if available[-k:] == new_words[:k]:
                return k
    return 0


def text_after_words(text: str, n: int) -> str:
    """`text` with its first `n` words removed, keeping its own spacing."""
    if n <= 0:
        return text
    cut = 0
    for seen, m in enumerate(re.finditer(r"[\w']+", text), start=1):
        cut = m.end()
        if seen == n:
            break
    return text[cut:].lstrip(" ,.;:-\u2014")


def strip_overlap_repeat(
    prev_tail: str,
    text: str,
    max_words: int = OVERLAP_TAIL_WORDS,
    max_strip_words: int | None = None,
) -> str:
    """Drop from `text` the leading words it repeats from `prev_tail`."""
    return text_after_words(
        text, overlap_repeat_words(prev_tail, text, max_strip_words, max_words)
    )


def pcm16_to_float(data: bytes):
    """Convert little-endian 16-bit PCM bytes to a float32 array in [-1, 1]."""
    if np is None:  # pragma: no cover
        raise RuntimeError("numpy required")
    return np.frombuffer(data, dtype="<i2").astype("float32") / 32768.0


class StreamingTranscriber:
    def __init__(
        self,
        sample_rate: int = 16000,
        max_chunk_seconds: float = 6.0,
        max_buffer_seconds: float = 15.0,
        poll_interval: float = 0.12,  # was 0.25; quicker silence detection
        language: str | None = "en",
        matching_enabled: bool = True,
        min_flush_seconds: float = 0.4,
        silence_flush_seconds: float = 0.5,  # was 0.8 (SS-078)
        partial_interval: float = 0.6,  # was 1.0; faster visual feedback
        partial_min_seconds: float = 0.8,
        partial_max_seconds: float = 3.0,
        chunk_overlap_seconds: float | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        # Cut where the speaker pauses, never on a blind timer. Capture feeds
        # only VAD-passed audio, so the buffer is gapless speech and a timer cut
        # always lands mid-word — that is what turned "For God sent not his Son"
        # into "For God's... sent not his son". max_chunk_seconds is only a
        # ceiling for someone who never pauses.
        self.max_chunk_seconds = max_chunk_seconds
        self.max_buffer_seconds = max_buffer_seconds
        self.poll_interval = poll_interval
        # A pause this long ends the utterance. Also the latency floor: text
        # lands this soon after you stop speaking. 0.8 s (was 0.45) stops
        # cutting at breaths mid-sentence: WER −0.01 to −0.04 for +0.05 to
        # +0.2 s word delay in the SS-072 sweep (eval/results/utterance-segmentation).
        # SS-078: 0.8 -> 0.5. This timer does not start when the speaker stops;
        # it starts when the VAD stops calling it speech, which is one hangover
        # (300 ms) later, because those frames are still forwarded and keep
        # _last_feed_ts moving. The pause the speaker actually has to leave is
        # the sum, so 0.5 here is an effective 0.8 s — still longer than a
        # breath between words, and the 0.8 s that the SS-072 sweep found safe.
        self.min_flush_seconds = min_flush_seconds
        self.silence_flush_seconds = silence_flush_seconds
        # Interim hypotheses while the speaker is still going, so the UI shows
        # words as they are said instead of only at phrase boundaries.
        self.partial_interval = partial_interval
        self.partial_min_seconds = partial_min_seconds
        # Interim passes re-read the buffer without consuming it, so an
        # uncapped window re-transcribes up to max_chunk_seconds every second —
        # ~78% of a core sustained. The interim line only needs recent words.
        self.partial_max_seconds = partial_max_seconds
        # SS-084: carry this much of the end of each chunk into the next, so a
        # word cut in half at a ceiling cut is transcribed whole by the second
        # pass, and strip the words the second pass repeats. See
        # DEFAULT_CHUNK_OVERLAP for the measurement that set the default.
        self.chunk_overlap_seconds = (
            _env_overlap_seconds() if chunk_overlap_seconds is None else chunk_overlap_seconds
        )
        # Bytes at the FRONT of _buf already transcribed by the previous chunk:
        # inference reads them again, the readiness checks do not count them.
        self._overlap_bytes = 0
        self._overlap_tail = ""  # the previous chunk's last words, for dedupe
        self._last_partial_ts = 0.0
        # SS-077: interims run on a small dedicated model, not the main one.
        # Measured on the Selman sermon (420 s, large-v3-turbo, faster-whisper
        # CPU int8, eval_runs/20261105-01*): "main" costs ~5 s a pass, which
        # leaves no headroom under max_chunk_seconds, so _ready_for_partial
        # yields and interims all but stop — 1 pass in 7 minutes. "tiny.en"
        # gives 135 passes over the same window for 9.6% of inference time
        # (against 44 passes for 47.7% before the headroom gate existed), with
        # WER 0.0431 vs 0.0372 — inside the ±0.01–0.02 run-to-run band.
        #
        # SS-082: the shipped default is per machine and is applied at startup
        # by apply_persisted_partials(), not here — resolving it needs a probe
        # of the CUDA libraries, and this constructor runs at import time,
        # before uvicorn has bound its port. See default_partial_mode().
        self.partial_mode = "tiny.en"
        # Pin the language (default English) so short/quiet clips aren't
        # mis-detected as another language. Set None to auto-detect.
        self.language = language
        self.matching_enabled = matching_enabled
        # Decoding hints (fix C): "none", "final_tail" (last ~200 chars of
        # final text) or "style" (STYLE_PROMPT); optionally passed as
        # faster-whisper hotwords instead of initial_prompt.
        self.prompt_mode = "none"
        self.style_prompt = STYLE_PROMPT
        self.prompt_as_hotwords = False
        self.hallucination_filter = True
        # SS-087: repetition-loop detection, re-decode and clipping. On by
        # default — a loop puts 130-150 junk words on the operator's screen
        # and loses whatever was really said in that chunk.
        self.loop_filter = True
        self.loops_detected = 0
        self.loops_recovered = 0
        # SS-087: the book-name cue decode. Off until measured — it spends an
        # extra final-quality pass per reference. See `matching.cue_decode`.
        self.cue_decode = False
        self.cue_decodes = 0
        self._cue_book: str | None = None
        self._cue_due_at: float | None = None
        self._cue_task: asyncio.Task | None = None
        self._final_tail = ""
        self._buf = bytearray()
        self._lock = None  # created lazily on the loop's thread
        self._running = False
        self._task: asyncio.Task | None = None
        self._first_chunk_ts: float | None = None
        self._last_feed_ts: float | None = None
        # Cumulative byte offsets into the fed stream: total bytes ever fed,
        # and the offset of _buf[0]. Lets the eval harness (SS-072) map every
        # chunk, drop and trim back to the audio it came from.
        self._fed_bytes = 0
        self._buf_offset = 0
        self._chunk_seq = 0
        # Bumped by reset(): inference started before a reset (a test-feed
        # seek, a new stream) is discarded instead of gluing old words onto
        # the new stream's sentences.
        self._epoch = 0
        # SS-077: rolling estimate of what one interim pass costs in wall time.
        # The poll loop is single-threaded, so a partial that takes longer than
        # the headroom left under max_chunk_seconds guarantees a ceiling cut.
        # Measured rather than assumed, because the cost depends entirely on
        # partial_mode ("main" on large-v3-turbo measured ~4.5 s; "tiny.en" is
        # a fraction of that). Starts at 0 so the first pass runs and measures.
        self._partial_cost = 0.0
        # SS-078: interims run as a background task the poll loop never awaits,
        # so a pause can cut a final the instant it is due. One at a time, and
        # the final always wins: _final_pending makes the next interim stand
        # down, and _engine_lock serialises the two only when they share one
        # model instance (partial_mode "main"). A small partial model is a
        # separate instance, so it never takes the lock at all.
        self._partial_task: asyncio.Task | None = None
        self._engine_lock: asyncio.Lock | None = None
        self._final_pending = False
        # Optional callback(segment: dict) for downstream (buffer/matching).
        self.on_segment = None

    # --- called from the audio capture thread -----------------------------
    def feed(self, pcm: bytes) -> None:
        if not self._running:
            return
        # bytearray.extend is atomic enough for CPython's GIL for our purposes.
        now = time.time()
        if self._first_chunk_ts is None:
            self._first_chunk_ts = now
        self._last_feed_ts = now
        self._buf.extend(pcm)
        self._fed_bytes += len(pcm)
        # Keep only a short recent window while inference is busy.
        max_bytes = int(self.max_buffer_seconds * self.sample_rate * 2)
        if len(self._buf) > max_bytes:
            dropped = len(self._buf) - max_bytes
            del self._buf[:dropped]
            self._overlap_bytes = max(0, self._overlap_bytes - dropped)
            start = self._buf_offset
            self._buf_offset += dropped
            tap.emit("chunk_drop", reason="trim", byte_start=start, byte_end=start + dropped)

    # --- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run())
        # Pay model-load cost during sidecar startup so the first spoken word
        # is not delayed by lazy initialization.
        try:
            await asyncio.to_thread(whisper_engine.get_engine)
        except Exception as exc:
            logger.error("streaming without a transcription engine: %s", exc)
            monitor.flag_error("transcription")
        logger.info("streaming transcriber started")

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            self._task = None
        # SS-078: an interim runs detached, so stop it explicitly or it
        # outlives the transcriber and broadcasts into the next stream.
        if self._partial_task is not None:
            self._partial_task.cancel()
            self._partial_task = None
        self._final_pending = False
        if self._cue_task is not None:
            self._cue_task.cancel()
            self._cue_task = None
        self._cue_book = None
        self._cue_due_at = None
        self._buf.clear()
        self._buf_offset = self._fed_bytes
        self._overlap_bytes = 0
        self._overlap_tail = ""
        self._first_chunk_ts = None
        self._last_feed_ts = None
        logger.info("streaming transcriber stopped")

    def reset(self) -> None:
        """Drop buffered audio without stopping (a new, unrelated stream).
        Results of inference already running are discarded when they land."""
        self._epoch += 1
        self._final_tail = ""
        # SS-087: a seek or a new stream invalidates an armed cue — the book
        # name it was armed on belongs to audio that is no longer playing.
        self._cue_book = None
        self._cue_due_at = None
        self._buf.clear()
        self._buf_offset = self._fed_bytes
        self._overlap_bytes = 0
        self._overlap_tail = ""
        self._first_chunk_ts = None
        self._last_feed_ts = None
        self._last_partial_ts = 0.0

    @property
    def fed_bytes(self) -> int:
        return self._fed_bytes

    def _buffered_seconds(self) -> float:
        """Seconds of *new* speech buffered.

        SS-084: the overlap carried over from the previous chunk is already
        transcribed, so it must not count towards min_flush_seconds or the
        ceiling — otherwise every cut would arrive an overlap early and, worse,
        a buffer holding nothing but the overlap would look flushable.
        """
        return max(0, len(self._buf) - self._overlap_bytes) / (self.sample_rate * 2)

    def _expire_stale_buffer(self, now: float | None = None) -> None:
        if self._last_feed_ts is None:
            return
        current_time = now if now is not None else time.time()
        # Sub-threshold fragments cannot be flushed. Drop them after a long
        # pause so the next utterance does not inherit stale audio.
        if current_time - self._last_feed_ts >= STALE_BUFFER_SECONDS:
            start, n = self._buf_offset, len(self._buf)
            self._buf.clear()
            self._buf_offset = self._fed_bytes
            self._overlap_bytes = 0
            self._overlap_tail = ""
            if n:
                tap.emit("chunk_drop", reason="stale_drop", byte_start=start, byte_end=start + n)
            self._first_chunk_ts = None
            self._last_feed_ts = None

    def _ready_to_infer(self, now: float | None = None) -> bool:
        """True when the speaker has paused, or the chunk ceiling is reached."""
        buffered = self._buffered_seconds()
        if buffered <= 0:
            return False
        if buffered >= self.max_chunk_seconds:
            return True
        if buffered < self.min_flush_seconds or self._last_feed_ts is None:
            return False
        now = now if now is not None else time.time()
        return (now - self._last_feed_ts) >= self.silence_flush_seconds

    def _decode_hints(self) -> dict:
        """Keyword arguments for engine.transcribe (only when set, so engines
        without prompt support keep working)."""
        text = None
        if self.prompt_mode == "final_tail":
            text = self._final_tail[-FINAL_TAIL_CHARS:].strip() or None
        elif self.prompt_mode == "style":
            text = self.style_prompt
        if not text:
            return {}
        return {"hotwords": text} if self.prompt_as_hotwords else {"prompt": text}

    def _cut_timing(
        self, reason: str, nbytes: int, cut_ts: float, last_feed_ts: float | None
    ) -> dict:
        """SS-078: where the time before inference went, for one cut.

        `speech_end_ago_ms` is how long before the cut the speaker actually
        stopped — the silence the cut waited out, plus the VAD hangover in
        front of it, which is spent while frames are still being forwarded.

        `waited_ms` is the part of that which was *not* the designed wait: the
        cut was due and the loop was busy elsewhere (an interim pass, a final
        still running). It is derived rather than clocked, because the loop
        cannot timestamp a moment it was blocked through:
          - a pause cut was due at `last_feed_ts + silence_flush_seconds`;
          - a ceiling cut was due when the buffer first reached the ceiling,
            and the excess over it arrived in real time, so the overshoot in
            seconds is the delay in seconds. True for a live or 1.0x feed.
        """
        buffered = nbytes / (self.sample_rate * 2)
        if reason == "ceiling":
            ready_ts = cut_ts - max(0.0, buffered - self.max_chunk_seconds)
        elif last_feed_ts is not None:
            ready_ts = last_feed_ts + self.silence_flush_seconds
        else:
            ready_ts = cut_ts
        silence_ms = ((cut_ts - last_feed_ts) * 1000) if last_feed_ts is not None else 0.0
        return {
            "cut_ts": round(cut_ts, 6),
            "buffered": round(buffered, 3),
            "waited_ms": round(max(0.0, (cut_ts - ready_ts) * 1000), 1),
            "speech_end_ago_ms": round(max(0.0, silence_ms) + _hangover_seconds() * 1000, 1),
        }

    def _cut_reason(self) -> str:
        """Why the buffer is being cut: the ceiling, or a speaker pause."""
        return "ceiling" if self._buffered_seconds() >= self.max_chunk_seconds else "pause"

    def set_partial_mode(self, mode: str) -> None:
        if mode not in PARTIAL_MODES:
            raise ValueError(f"partial mode must be one of {PARTIAL_MODES}")
        self.partial_mode = mode
        # SS-077: the headroom gate is driven by a measured cost, and that cost
        # belongs to the engine that produced it — a "main" pass measures ~5.8 s
        # where "tiny.en" is a fraction of that. Carrying it across a mode
        # switch leaves a stale figure wide enough to block every pass on the
        # new engine, silently and permanently. Re-measure instead.
        self._partial_cost = 0.0
        logger.info("interim transcription: %s", mode)

    def _engine_guard(self) -> asyncio.Lock:
        """Lazily built on the loop's thread, like _lock."""
        if self._engine_lock is None:
            self._engine_lock = asyncio.Lock()
        return self._engine_lock

    def _partial_shares_main_engine(self) -> bool:
        """True when interims re-run the main model rather than a small one.

        SS-078: this, not the poll loop, is the reason an interim can still
        hold up a final — one model instance cannot decode two buffers at
        once. With "tiny.en"/"base.en" the interim has its own instance and
        the two never block each other.
        """
        return self.partial_mode == "main"

    def _partial_engine(self):
        if self.partial_mode in ("main", "off"):
            return whisper_engine.get_engine()
        return whisper_engine.get_partial_engine(self.partial_mode)

    def _ready_for_partial(self, now: float | None = None) -> bool:
        """True when an interim hypothesis is worth emitting mid-utterance."""
        if self.partial_mode == "off":
            return False
        # One interim in flight at a time.
        if self._partial_task is not None and not self._partial_task.done():
            return False
        buffered = self._buffered_seconds()
        if buffered < self.partial_min_seconds:
            return False
        now = now if now is not None else time.time()
        # SS-078: a final is due, or already being cut. Never spend the engine
        # on throwaway text when the real thing is about to run.
        if self._final_pending or self._ready_to_infer(now):
            return False
        # SS-077's headroom gate, now scoped to the case that still needs it.
        # An interim no longer blocks the loop, so it cannot inflate a chunk by
        # being awaited — but when it re-runs the *main* model it holds the one
        # instance the final needs, and a pass started with less headroom than
        # it costs still delays that final. With a small partial model there
        # are two instances and no such contention, so no gate.
        if (
            self._partial_shares_main_engine()
            and buffered + self._partial_cost >= self.max_chunk_seconds
        ):
            return False
        return (now - self._last_partial_ts) >= self.partial_interval

    async def _run(self) -> None:
        try:
            while self._running:
                # SS-077: re-check before sleeping, not after. Inference blocks
                # this loop for seconds and capture keeps feeding throughout,
                # so by the time a pass returns the buffer is often already at
                # or past the ceiling. Sleeping first spent another poll
                # interval on a cut that was already due.
                if self._ready_to_infer():
                    # Claim the engine before anything else can: a pending
                    # final makes the next interim stand down.
                    self._final_pending = True
                    # Captured before the buffer is cleared: the timing fields
                    # below are derived from how full it was at the cut.
                    cut_ts = time.time()
                    start = self._buf_offset
                    reason = self._cut_reason()
                    last_feed_ts = self._last_feed_ts
                    chunk = bytes(self._buf)
                    overlap_in = self._overlap_bytes
                    # SS-084: keep the tail of this chunk as the head of the
                    # next one instead of clearing outright, so a word the cut
                    # split is whole in the following pass.
                    keep = int(self.chunk_overlap_seconds * self.sample_rate * 2) & ~1
                    keep = min(keep, len(chunk))
                    if keep:
                        self._buf[:] = chunk[-keep:]
                        self._buf_offset = self._fed_bytes - keep
                    else:
                        self._buf.clear()
                        self._buf_offset = self._fed_bytes
                    self._overlap_bytes = keep
                    received_ts = self._first_chunk_ts or cut_ts
                    self._first_chunk_ts = None
                    self._chunk_seq += 1
                    if tap.active():
                        tap.emit(
                            "chunk", seq=self._chunk_seq, reason=reason,
                            byte_start=start, byte_end=start + len(chunk),
                            duration=round(len(chunk) / (self.sample_rate * 2), 3),
                            **self._cut_timing(reason, len(chunk), cut_ts, last_feed_ts),
                        )
                    self._last_partial_ts = time.time()
                    # SS-080: where the speech actually ended, which is the
                    # VAD hangover before the last forwarded frame — the same
                    # reasoning as _cut_timing's speech_end_ago_ms, computed
                    # here because the status figure must not depend on the
                    # eval tap being switched on.
                    speech_end_ts = (
                        last_feed_ts if last_feed_ts is not None else cut_ts
                    ) - _hangover_seconds()
                    try:
                        await self._infer_and_emit(
                            chunk, received_ts, self._chunk_seq, cut_ts, speech_end_ts,
                            overlap_bytes=overlap_in,
                        )
                    finally:
                        self._final_pending = False
                    continue
                self._expire_stale_buffer()
                # SS-078: close off a sentence the speaker simply stopped
                # mid-way, instead of holding it until they start again.
                for sentence in transcript_buffer.flush_if_idle():
                    await self._emit_sentence(sentence, self._epoch)
                # SS-087: between a final and an interim, never in front of
                # either. A cut that is already due wins, because a real final
                # must not wait behind a speculative pass.
                if self._ready_for_cue():
                    self._cue_due_at = None
                    self._cue_task = asyncio.create_task(
                        self._cue_decode(bytes(self._buf), self._chunk_seq)
                    )
                if self._ready_for_partial():
                    # Transcribe what is buffered WITHOUT consuming it; the
                    # final pass over the complete phrase supersedes this.
                    # SS-078: launched, never awaited — the loop goes straight
                    # back to watching for the pause that ends the utterance.
                    self._last_partial_ts = time.time()
                    tail = int(self.partial_max_seconds * self.sample_rate * 2)
                    self._partial_task = asyncio.create_task(
                        self._emit_partial(bytes(self._buf[-tail:]), self._chunk_seq)
                    )
                await asyncio.sleep(self.poll_interval)
        except asyncio.CancelledError:  # pragma: no cover
            pass

    async def _emit_partial(self, pcm: bytes, seq: int | None = None) -> None:
        """Broadcast an interim hypothesis (is_final=False). Never assembled
        into sentences and never matched — it will be revised.

        SS-078: runs as a background task. `seq` is the chunk counter when it
        was launched; if a cut has happened since, a final now covers this
        audio and the interim is thrown away rather than drawn over it.
        """
        epoch = self._epoch
        speech_start = self._first_chunk_ts
        infer_start = time.time()
        try:
            # Loading a small partial model can take seconds: never on the loop.
            engine = await asyncio.to_thread(self._partial_engine)
            if self._final_pending:
                return  # a final claimed the engine while the model loaded
            if self._partial_shares_main_engine():
                async with self._engine_guard():
                    if self._final_pending:
                        return
                    segments = await asyncio.to_thread(
                        engine.transcribe, pcm16_to_float(pcm), self.language,
                        **self._decode_hints(),
                    )
            else:
                segments = await asyncio.to_thread(
                    engine.transcribe, pcm16_to_float(pcm), self.language,
                    **self._decode_hints(),
                )
        except Exception as exc:  # pragma: no cover
            logger.debug("partial transcription failed: %s", exc)
            return
        if self.hallucination_filter:
            alone = len([s for s in segments if s["text"]]) == 1
            segments = [s for s in segments if hallucination_reason(s, alone) is None]
        text = " ".join(seg["text"] for seg in segments if seg["text"]).strip()
        superseded = seq is not None and seq != self._chunk_seq
        stale = epoch != self._epoch or superseded
        # SS-077: feed the measured cost back into _ready_for_partial's headroom
        # check. Smoothed so one slow pass (a cold partial model load) does not
        # silence interims for the rest of the service.
        elapsed = time.time() - infer_start
        self._partial_cost = elapsed if self._partial_cost == 0.0 else (
            0.7 * self._partial_cost + 0.3 * elapsed
        )
        tap.emit(
            "partial", text=text, infer_ms=round((time.time() - infer_start) * 1000, 1),
            duration=round(len(pcm) / (self.sample_rate * 2), 3),
            # SS-078: how long after this utterance's first audio the interim
            # became visible — the "first words on screen" number.
            since_speech_start_ms=(
                round((time.time() - speech_start) * 1000, 1) if speech_start else None
            ),
            **(
                {"discarded": "superseded" if superseded else "reset"} if stale else {}
            ),
        )
        if not text or stale:
            return
        transcript_buffer.add_fragment(text, is_final=False, timestamp=time.time())
        # SS-087: arm a cue decode when a canonical book name turns up that
        # the last interim did not end on. Arming is all that happens here —
        # the chapter and verse have not been spoken yet, which is the whole
        # reason for the delay in _ready_for_cue.
        if self.cue_decode:
            cue = new_book_cue(text, self._cue_book)
            if cue is not None:
                self._cue_book = cue.book
                self._cue_due_at = time.time() + CUE_DECODE_DELAY_SECONDS
                logger.debug("cue armed on %s", cue.book)
        # SS-082: Stage 0 over the interim itself. Gated inside the
        # orchestrator (`matching.interim_stage0`) and reached only from here,
        # so a machine running no interims runs no interim matching either.
        if self.matching_enabled:
            from ..matching.orchestrator import get_orchestrator

            try:
                await get_orchestrator().emit_interim_results(text)
            except Exception:  # pragma: no cover - never kill the interim feed
                logger.exception("interim stage 0 failed")
        await manager.broadcast_json(
            {
                "type": "transcription",
                "text": text,
                "timestamp": time.time(),
                "is_final": False,
                "confidence": 0.0,
                "language": self.language or "en",
                "latency_ms": 0,
            }
        )

    async def _emit_sentence(self, sentence: dict, epoch: int) -> bool:
        """Broadcast an assembled sentence and run everything that hangs off
        it. Returns False when a reset landed and the caller should stop."""
        await manager.broadcast_json(sentence)
        if epoch != self._epoch:
            return False
        # SS-044: tie the transcript to the active session for archival.
        from ..session.manager import get_manager

        get_manager().record_event("sentence", sentence)
        # SS-021: run the 4-stage matcher on each assembled sentence and
        # broadcast suggestions (off-loop, fire-and-forget), unless disabled
        # (e.g. by tests that don't stub the matcher chain). Stage 0 has
        # usually already fired on the fragments (SS-078); its live window
        # returns nothing for a reference it has already suggested, so this
        # emits no duplicate and still feeds the guessing stages when they
        # are enabled.
        if self.matching_enabled:
            from ..matching.orchestrator import get_orchestrator

            asyncio.create_task(
                get_orchestrator().match_and_emit(
                    sentence["text"], sentence.get("context")
                )
            )
        # SS-022: refresh sermon themes periodically / on topic shift.
        from ..context_detector import get_detector

        theme_update = get_detector().feed(sentence["text"])
        if theme_update is not None:
            await manager.broadcast_json(theme_update)
        if self.on_segment is not None:
            try:
                self.on_segment(sentence)
            except Exception as exc:  # pragma: no cover
                logger.error("on_segment callback error: %s", exc)
        return True

    def _cut_due_soon(self) -> bool:
        """SS-087: is a final due now, or close enough not to get in front of?

        Two ways a cut arrives. The ceiling is predictable, so the cue stands
        down with a decode's worth of headroom left.

        The pause is not. Projecting the lookahead onto the silence timer does
        not work: with silence_flush_seconds at 0.5 and a 1.5 s lookahead,
        "silence might accrue for 1.5 s" is true at every moment the buffer is
        flushable at all, which would stop the cue decode ever running. What
        can be read is whether the speaker has *already* stopped — silence
        past halfway to the flush means a cut is genuinely imminent. A pause
        that begins after the decode starts cannot be foreseen, and that
        residual window is the same one a main-engine interim has.
        """
        if self._ready_to_infer():
            return True
        if (
            self._buffered_seconds() + CUE_DECODE_LOOKAHEAD_SECONDS
            >= self.max_chunk_seconds
        ):
            return True
        if self._last_feed_ts is None:
            return False
        return (time.time() - self._last_feed_ts) >= self.silence_flush_seconds / 2

    def _ready_for_cue(self) -> bool:
        """SS-087: is an armed cue decode due, and is the engine free for it?"""
        if not self.cue_decode or self._cue_due_at is None:
            return False
        # Finals have priority, absolutely. A cut already claimed the engine,
        # or one is due now or shortly: in every case the cue waits, and
        # because the chunk's own final will carry the reference anyway, a cue
        # dropped here costs nothing but the speed-up.
        if self._final_pending or self._cut_due_soon():
            return False
        # At most one in flight, as agreed.
        if self._cue_task is not None and not self._cue_task.done():
            return False
        if time.time() < self._cue_due_at:
            return False
        # Nothing to decode yet.
        return len(self._buf) >= int(CUE_DECODE_MIN_SECONDS * self.sample_rate * 2)

    async def _cue_decode(self, pcm: bytes, seq: int) -> None:
        """SS-087: a final-quality pass on the buffer, because a book name was
        heard and its chapter and verse have just been spoken.

        The chunk still closes normally and its real final still runs Stage 0;
        this only gets the card up sooner. Everything raised from here is
        provisional, so the final either confirms it or it is retracted — the
        same contract interim Stage 0 works under, and the reason a wrong
        verse cannot be left on screen.
        """
        epoch = self._epoch
        started = time.time()
        try:
            engine = whisper_engine.get_engine()
            async with self._engine_guard():
                # Re-checked with the engine in hand: a cut may have become
                # due while this was queued behind an interim.
                if self._final_pending or epoch != self._epoch:
                    return
                segments = await asyncio.to_thread(
                    engine.transcribe, pcm16_to_float(pcm), self.language,
                    **self._decode_hints(),
                )
        except Exception as exc:  # pragma: no cover - engine already degraded
            logger.warning("cue decode failed: %s", exc)
            return
        infer_ms = (time.time() - started) * 1000
        if epoch != self._epoch or seq != self._chunk_seq:
            # The chunk closed while this ran. Its own final has the words.
            if tap.active():
                tap.emit("cue_decode", seq=seq, infer_ms=round(infer_ms, 1),
                         discarded="superseded")
            return
        text = " ".join((s.get("text") or "").strip() for s in segments).strip()
        self.cue_decodes += 1
        if tap.active():
            tap.emit(
                "cue_decode", seq=seq, book=self._cue_book, text=text,
                infer_ms=round(infer_ms, 1),
                duration=round(len(pcm) / (self.sample_rate * 2), 3),
            )
        if not text or not self.matching_enabled:
            return
        from ..matching.orchestrator import get_orchestrator

        try:
            await get_orchestrator().emit_interim_results(text, trusted=True)
        except Exception:  # pragma: no cover - never kill the feed
            logger.exception("cue decode stage 0 failed")

    async def _handle_loop(
        self, audio, segments: list[dict], seq: int
    ) -> tuple[list[dict], float]:
        """SS-087: recover a chunk Whisper looped on. Returns (segments, ms).

        One re-decode, as agreed: at a higher temperature and with no prompt,
        since the style prompt is itself a phrase the decoder can latch onto.
        If that comes back clean it replaces the loop outright; if it loops
        too, whichever of the two carries more real words before its loop is
        clipped and the repeats are dropped. The repeated block is never
        shown either way.

        A failure here returns the clipped original rather than raising: a
        matcher or decoder bug must not take down a live service.
        """
        chunk_seconds = len(audio) / self.sample_rate
        finding = find_loop(segments, chunk_seconds)
        if finding is None:
            return segments, 0.0
        logger.info(
            "repetition loop in seq=%s (%s): %s", seq, finding.kind, finding.detail
        )
        self.loops_detected += 1
        started = time.time()
        retry: list[dict] | None = None
        try:
            engine = whisper_engine.get_engine()
            async with self._engine_guard():
                retry = await asyncio.to_thread(
                    engine.transcribe,
                    audio,
                    self.language,
                    temperature=LOOP_RETRY_TEMPERATURES,
                )
        except Exception as exc:  # pragma: no cover - engine already degraded
            logger.warning("loop re-decode failed, clipping instead: %s", exc)
        loop_ms = (time.time() - started) * 1000

        retry_finding = find_loop(retry, chunk_seconds) if retry else None
        if retry and retry_finding is None:
            self.loops_recovered += 1
            logger.info("loop in seq=%s recovered by re-decode", seq)
            if tap.active():
                tap.emit(
                    "loop", seq=seq, kind=finding.kind, detail=finding.detail,
                    repeats=finding.repeats, recovered=True,
                    loop_ms=round(loop_ms, 1),
                )
            return retry, loop_ms

        # Still looping. Clip whichever decode kept more real words.
        original = [dict(s) for s in segments]
        kept_original = clip_loop(original, finding)
        kept_retry = -1
        clipped_retry: list[dict] = []
        if retry and retry_finding is not None:
            clipped_retry = [dict(s) for s in retry]
            kept_retry = clip_loop(clipped_retry, retry_finding)
        chosen, kept = (
            (clipped_retry, kept_retry) if kept_retry > kept_original
            else (original, kept_original)
        )
        logger.info("loop in seq=%s clipped to %d word(s)", seq, kept)
        if tap.active():
            tap.emit(
                "loop", seq=seq, kind=finding.kind, detail=finding.detail,
                repeats=finding.repeats, recovered=False, kept_words=kept,
                loop_ms=round(loop_ms, 1),
            )
        return chosen, loop_ms

    async def _infer_and_emit(
        self,
        pcm: bytes,
        received_ts: float,
        seq: int = 0,
        cut_ts: float | None = None,
        speech_end_ts: float | None = None,
        overlap_bytes: int = 0,
    ) -> None:
        epoch = self._epoch
        audio = pcm16_to_float(pcm)
        infer_start = time.time()
        try:
            engine = whisper_engine.get_engine()
            # SS-078: uncontended unless interims share this instance.
            async with self._engine_guard():
                # Inference proper starts here. Anything before this was spent
                # waiting for the engine, and belongs in cut_to_infer_ms, not
                # in infer_ms — otherwise a queue behind an interim reads as a
                # slow model.
                infer_start = time.time()
                segments = await asyncio.to_thread(
                    engine.transcribe, audio, self.language, **self._decode_hints()
                )
        except Exception as exc:  # pragma: no cover
            logger.error("transcription failed: %s", exc)
            monitor.flag_error("transcription")
            return
        emit_ts = time.time()
        latency_ms = int((emit_ts - received_ts) * 1000)
        # SS-015: record transcription-stage latency and end-to-end latency.
        monitor.record_stage("transcription", (emit_ts - infer_start) * 1000)
        # SS-078: feed the realtime factor so the sidecar can warn when the
        # chosen model cannot keep up with the speaker on this machine.
        whisper_engine.note_inference(
            (emit_ts - infer_start) * 1000, len(audio) / self.sample_rate
        )
        monitor.record_end_to_end(latency_ms)
        if speech_end_ts is not None:
            monitor.record_speech_to_text((emit_ts - speech_end_ts) * 1000)
        monitor.clear_error("transcription")
        if self.hallucination_filter:
            alone = len([s for s in segments if s["text"]]) == 1
            for seg in segments:
                reason = hallucination_reason(seg, alone, len(audio) / self.sample_rate)
                if reason:
                    seg["dropped"] = reason
                    logger.info("dropped likely hallucination (%s): %r", reason, seg["text"])
        # SS-087: a repetition loop gets one re-decode and then a clip. This
        # runs after the hallucination filter so the two cannot fight over the
        # same segment, and before the tap, so what the tap records is what
        # the operator is about to see.
        loop_ms = 0.0
        if self.loop_filter:
            segments, loop_ms = await self._handle_loop(audio, segments, seq)
        stale = epoch != self._epoch
        if tap.active():
            temps = [s.get("temperature") for s in segments if s.get("temperature") is not None]
            tap.emit(
                "inference", seq=seq, infer_ms=round((emit_ts - infer_start) * 1000, 1),
                latency_ms=latency_ms, duration=round(len(audio) / self.sample_rate, 3),
                # SS-078: the gap between the cut and inference actually
                # starting, and how far up the temperature ladder the decode
                # had to climb — each retry is another full pass on the clock.
                cut_to_infer_ms=(
                    round((infer_start - cut_ts) * 1000, 1) if cut_ts is not None else None
                ),
                temps_used=(max(temps) if temps else None),
                # SS-087: inference spent re-decoding a loop, which is on the
                # latency path like any other pass.
                **({"loop_ms": round(loop_ms, 1)} if loop_ms else {}),
                **({"discarded": "reset"} if stale else {}),
                segments=[
                    {k: seg.get(k) for k in (
                        "text", "start", "end", "confidence", "no_speech_prob",
                        "avg_logprob", "compression_ratio", "dropped",
                    )}
                    for seg in segments
                ],
            )
        # SS-084: when this chunk opened with audio the previous one already
        # transcribed, its first words are usually a repeat.
        #
        # SS-084 fix: the repeat is counted once, over the chunk's surviving
        # text as a whole, and then spent across the segments in order. It used
        # to be charged to the first surviving segment alone, so a repeat that
        # ran past the end of a short leading segment ("Yeah.") left the rest of
        # itself on screen.
        prev_tail = self._overlap_tail
        overlap_budget = 0
        if (
            self.chunk_overlap_seconds > 0
            and not stale
            and overlap_bytes > 0
            and prev_tail
        ):
            overlap_budget = overlap_repeat_words(
                prev_tail,
                " ".join(
                    seg["text"] for seg in segments
                    if seg["text"] and not seg.get("dropped")
                ),
                overlap_strip_cap(self.chunk_overlap_seconds),
            )
        # SS-084 fix: what the next seam matches against is what was actually
        # broadcast, collected below. It used to be assigned here, from the
        # pre-dedupe text, so every seam was compared with a transcript that
        # included words already stripped out of the one the operator saw.
        shown: list[str] = []
        for seg in segments:
            # Re-checked per segment: a reset can land during any await below.
            if epoch != self._epoch:
                return
            if not seg["text"] or seg.get("dropped"):
                continue
            if overlap_budget > 0:
                before = len(_words(seg["text"]))
                seg["text"] = text_after_words(seg["text"], overlap_budget)
                overlap_budget -= before - len(_words(seg["text"]))
                if not seg["text"]:
                    # Wholly a repeat; what is left of the budget carries on
                    # into the next segment.
                    continue
                # The repeat ended inside this segment, so the rest is speech.
                overlap_budget = 0
            shown.append(seg["text"])
            self._final_tail = (self._final_tail + " " + seg["text"])[-FINAL_TAIL_CHARS * 2:]
            payload = {
                "type": "transcription",
                "text": seg["text"],
                "timestamp": emit_ts,
                "is_final": True,
                "confidence": seg["confidence"],
                "language": seg.get("language", "en"),
                "latency_ms": latency_ms,
            }

            # SS-078: Stage 0 on the fragment itself, before sentence
            # assembly. The spoken-reference window dedupes, so the sentence
            # that follows adds no second card — it just no longer has to wait
            # for punctuation or for the speaker's next phrase.
            #
            # SS-080: the matching itself runs here, before the broadcast,
            # rather than in the task below. It costs a tokenise, a regex walk
            # and a verse lookup — no model — and in exchange the transcription
            # event can carry each reference's canonical form and the span it
            # occupies, which is what SS-081 needs to mark up the transcript
            # without re-parsing it or rewriting the raw text. Only the
            # broadcast and the session write stay in the task.
            spoken: list[dict] = []
            if self.matching_enabled:
                from ..matching.orchestrator import get_orchestrator

                orchestrator = get_orchestrator()
                spoken = orchestrator.feed_fragment(seg["text"], emit_ts)
                references = [
                    {
                        "reference": ref["reference"],
                        "start": ref["text_span"][0],
                        "end": ref["text_span"][1],
                    }
                    for ref in spoken
                    if ref.get("text_span")
                ]
                if references:
                    payload["references"] = references

            await manager.broadcast_json(payload)
            if epoch != self._epoch:
                return

            # SS-082: also when there is nothing to suggest — a provisional
            # card that no final confirms is taken back here.
            if spoken or (self.matching_enabled and orchestrator.has_interim_retractions()):
                asyncio.create_task(
                    orchestrator.emit_fragment_results(seg["text"], spoken)
                )

            # SS-016: assemble fragments into complete sentences and broadcast
            # them (with rolling context) for the scripture-matching pipeline.
            for sentence in transcript_buffer.add_fragment(
                seg["text"], is_final=True, timestamp=emit_ts
            ):
                if not await self._emit_sentence(sentence, epoch):
                    return
        if self.chunk_overlap_seconds > 0 and not stale:
            self._overlap_tail = " ".join(shown) or self._overlap_tail


streaming_transcriber = StreamingTranscriber()


def apply_persisted_cue_decode() -> None:
    """SS-087: restore `matching.cue_decode` (default off).

    Off on any store failure, which is the cheap direction: without it the
    cards simply arrive at the chunk boundary, as they do today.
    """
    from ..matching.orchestrator import CUE_DECODE_SETTING, setting_as_bool

    try:
        from ..config.store import get_store

        saved = get_store().get_setting(CUE_DECODE_SETTING, False)
        streaming_transcriber.cue_decode = setting_as_bool(saved)
    except Exception:
        logger.exception(
            "could not restore %s; leaving the cue decode off", "matching.cue_decode"
        )
        streaming_transcriber.cue_decode = False
