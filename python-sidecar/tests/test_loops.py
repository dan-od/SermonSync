"""SS-087: the repetition-loop detector, against the loops that happened.

Every fixture here is lifted from the SS-082 run logs
(`python-sidecar/eval_runs/20261213-*/events.jsonl`), because the point of
the detector is these three chunks and the 130-150 junk words each one put
into a 10-minute run. The compression ratios are the ones mlx-whisper
reported, which is how we know the 2.4 threshold saw them and passed them.
"""

from __future__ import annotations

from engine.transcription.loops import (
    LOOP_MIN_NGRAM_REPEATS,
    LOOP_MIN_SEGMENT_REPEATS,
    clip_loop,
    find_loop,
    repeated_ngram_cut,
    repeated_segment_run,
    tokens,
    truncate_to_tokens,
)

# xmas-off seq=101: a 0.8 s chunk that decoded to 27 segments. The first is
# real speech; the 26 after it are the loop.
XMAS_SEGMENTS = [{"text": "This is the end of the day.", "compression_ratio": 14.895}] + [
    {"text": "The end of the day.", "compression_ratio": 14.895} for _ in range(26)
]
XMAS_CHUNK_SECONDS = 0.8

# monday-off seq=324: one 149-word segment. John 8:44 starts it, then "yea,
# of your father" over and over to the end of the chunk.
MONDAY_LOOP_TEXT = (
    "yea, of your father the devil, and the deeds of your father, "
    + "yea, of your father, " * 11
    + "yea, of your father"
)
MONDAY_SEGMENTS = [{"text": MONDAY_LOOP_TEXT, "compression_ratio": 12.754}]
MONDAY_CHUNK_SECONDS = 6.04

# monday-on seq=424: the mildest of the three, and the reason the
# compression ratio cannot be a trigger on its own — 2.607 is barely over 2.4.
BE_TRUE_SEGMENTS = [{"text": "our heart.", "compression_ratio": 2.607}] + [
    {"text": "Be true.", "compression_ratio": 2.607} for _ in range(7)
]
BE_TRUE_CHUNK_SECONDS = 6.08


class TestRepeatedSegments:
    def test_xmas_loop_is_found_and_real_speech_survives(self):
        finding = find_loop(XMAS_SEGMENTS, XMAS_CHUNK_SECONDS)
        assert finding is not None
        assert finding.kind == "repeated_segments"
        assert finding.repeats == 26
        # The loop starts at segment 1; "This is the end of the day." is real.
        assert finding.segment_index == 1

    def test_xmas_loop_clips_to_the_one_real_segment(self):
        segments = [dict(s) for s in XMAS_SEGMENTS]
        kept = clip_loop(segments, find_loop(segments, XMAS_CHUNK_SECONDS))
        shown = [s["text"] for s in segments if not s.get("dropped")]
        assert shown == ["This is the end of the day."]
        assert kept == 7
        assert all(s.get("dropped") == "loop" for s in segments[1:])

    def test_be_true_loop_is_found_despite_a_mild_ratio(self):
        finding = find_loop(BE_TRUE_SEGMENTS, BE_TRUE_CHUNK_SECONDS)
        assert finding is not None
        assert finding.kind == "repeated_segments"
        assert finding.repeats == 7
        assert finding.segment_index == 1

    def test_be_true_keeps_the_words_before_the_loop(self):
        segments = [dict(s) for s in BE_TRUE_SEGMENTS]
        clip_loop(segments, find_loop(segments, BE_TRUE_CHUNK_SECONDS))
        assert [s["text"] for s in segments if not s.get("dropped")] == ["our heart."]

    def test_a_repeat_under_the_bar_is_left_alone(self):
        texts = ["Amen."] * (LOOP_MIN_SEGMENT_REPEATS - 1)
        assert repeated_segment_run(texts) is None

    def test_the_same_phrase_spaced_out_is_rhetoric_not_a_loop(self):
        texts = ["I will bless you.", "Say it.", "I will bless you.", "Say it.",
                 "I will bless you.", "Say it."]
        assert repeated_segment_run(texts) is None
        assert find_loop([{"text": t} for t in texts], 9.0) is None

    def test_punctuation_and_case_do_not_hide_a_loop(self):
        texts = ["Be true!", "be true.", "BE TRUE", "Be true,"]
        run = repeated_segment_run(texts)
        assert run is not None
        assert run[0] == 0 and run[2] == 4


class TestRepeatedNgram:
    def test_monday_loop_is_found_inside_one_segment(self):
        finding = find_loop(MONDAY_SEGMENTS, MONDAY_CHUNK_SECONDS)
        assert finding is not None
        assert finding.kind == "repeated_ngram"
        assert finding.repeats >= LOOP_MIN_NGRAM_REPEATS

    def test_monday_loop_keeps_the_scripture_and_drops_the_repeats(self):
        segments = [dict(s) for s in MONDAY_SEGMENTS]
        kept = clip_loop(segments, find_loop(segments, MONDAY_CHUNK_SECONDS))
        shown = [s["text"] for s in segments if not s.get("dropped")]
        assert len(shown) == 1
        text = shown[0]
        # The real clause survives; the repetition does not.
        assert text.startswith("yea, of your father the devil, and the deeds")
        assert "father, yea, of your father" not in text
        assert len(tokens(text)) == kept
        # 149 words in, a dozen or so out.
        assert kept < 20

    def test_the_shortest_repeating_unit_wins(self):
        words = [
            "so", "we", "pray", "and", "we", "pray", "and",
            "we", "pray", "and", "we", "pray", "and",
        ]
        cut = repeated_ngram_cut(words)
        assert cut is not None
        start, size, repeats = cut
        assert size == 3  # "we pray and", not a multiple of it
        assert repeats >= LOOP_MIN_NGRAM_REPEATS

    def test_a_short_segment_is_never_an_ngram_loop(self):
        assert repeated_ngram_cut(["yes", "yes", "yes", "yes"]) is None

    def test_ordinary_scripture_is_not_a_loop(self):
        text = (
            "For God so loved the world that he gave his only begotten Son, "
            "that whosoever believeth in him should not perish but have "
            "everlasting life."
        )
        assert find_loop([{"text": text, "compression_ratio": 1.6}], 8.0) is None


class TestImpossibleRate:
    def test_a_chunk_claiming_more_words_than_time_is_rejected(self):
        # No repeat structure at all, so only the rate can catch it.
        text = " ".join(f"word{n}" for n in range(60))
        finding = find_loop([{"text": text}], 1.0)
        assert finding is not None
        assert finding.kind == "impossible_rate"
        assert finding.keep_words == 0

    def test_a_plausible_rate_is_left_alone(self):
        text = " ".join(f"word{n}" for n in range(20))
        assert find_loop([{"text": text}], 6.0) is None

    def test_rate_is_not_judged_without_a_duration(self):
        text = " ".join(f"word{n}" for n in range(60))
        assert find_loop([{"text": text}], None) is None


class TestClipping:
    def test_already_dropped_segments_are_not_reconsidered(self):
        segments = [{"text": "Thank you.", "dropped": "blocklist"}] + [
            {"text": "Be true."} for _ in range(7)
        ]
        finding = find_loop(segments, 6.0)
        assert finding is not None
        # The blocklisted segment keeps its own verdict, and the loop is found
        # among the segments that were still live.
        assert finding.segment_index == 1
        clip_loop(segments, finding)
        assert segments[0]["dropped"] == "blocklist"

    def test_truncation_keeps_original_punctuation(self):
        assert truncate_to_tokens("yea, of your father, the devil", 4) == "yea, of your father"

    def test_truncating_to_nothing_yields_nothing(self):
        assert truncate_to_tokens("anything at all", 0) == ""

    def test_an_empty_chunk_has_no_loop(self):
        assert find_loop([], 6.0) is None
        assert find_loop([{"text": "   "}], 6.0) is None


# ---------------------------------------------------------------------------
# Through the final path: detection, the one re-decode, and the clip.
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402

from engine.transcription import streaming, whisper_engine  # noqa: E402
from engine.transcription.streaming import StreamingTranscriber  # noqa: E402


def _segment(text: str, ratio: float = 14.9) -> dict:
    return {
        "text": text, "start": 0.0, "end": 1.0, "confidence": 0.9,
        "no_speech_prob": 0.01, "avg_logprob": -0.2, "compression_ratio": ratio,
        "language": "en",
    }


class _LoopingEngine:
    """Loops on the first pass; what the retry returns is configurable."""

    is_mock = False
    backend = "fake"
    model_size = "fake"
    device = "cpu"
    compute_type = "n/a"

    def __init__(self, retry_segments):
        self._retry = retry_segments
        self.calls: list[dict] = []

    def transcribe(self, audio, language=None, **hints):
        self.calls.append(hints)
        if len(self.calls) == 1:
            return [_segment("This is the end of the day.")] + [
                _segment("The end of the day.") for _ in range(26)
            ]
        return list(self._retry)


def _run_final(engine, matching=False):
    sent: list[dict] = []
    original = streaming.manager.broadcast_json

    async def capture(payload):
        sent.append(payload)

    streaming.manager.broadcast_json = capture
    whisper_engine.set_engine(engine)
    try:
        st = StreamingTranscriber(matching_enabled=matching)
        # 0.8 s of audio, the duration of the chunk this loop came from.
        asyncio.run(st._infer_and_emit(b"\x00\x00" * 12800, 0.0, 1))
    finally:
        whisper_engine.set_engine(None)
        streaming.manager.broadcast_json = original
    return st, sent, [p["text"] for p in sent if p.get("type") == "transcription"]


def test_a_clean_re_decode_replaces_the_loop():
    engine = _LoopingEngine([_segment("This is the end of the day.", ratio=1.5)])
    st, _sent, texts = _run_final(engine)
    assert texts == ["This is the end of the day."]
    assert st.loops_detected == 1
    assert st.loops_recovered == 1
    # Exactly one retry, and it carries no prompt — the style prompt is itself
    # a phrase the decoder can latch onto.
    assert len(engine.calls) == 2
    assert "prompt" not in engine.calls[1]
    assert engine.calls[1]["temperature"] == streaming.LOOP_RETRY_TEMPERATURES


def test_a_retry_that_loops_too_is_clipped_not_shown():
    engine = _LoopingEngine(
        [_segment("Be true.") for _ in range(8)]
    )
    st, _sent, texts = _run_final(engine)
    # Neither the first loop nor the retry's loop reaches the operator.
    assert "The end of the day." not in texts
    assert "Be true." not in texts
    assert texts == ["This is the end of the day."]
    assert st.loops_detected == 1
    assert st.loops_recovered == 0


def test_the_repeated_block_never_reaches_the_operator():
    engine = _LoopingEngine([_segment("The end of the day.") for _ in range(26)])
    _st, _sent, texts = _run_final(engine)
    assert texts.count("The end of the day.") == 0


def test_a_failing_re_decode_falls_back_to_clipping():
    class Failing(_LoopingEngine):
        def transcribe(self, audio, language=None, **hints):
            self.calls.append(hints)
            if len(self.calls) == 1:
                return [_segment("This is the end of the day.")] + [
                    _segment("The end of the day.") for _ in range(26)
                ]
            raise RuntimeError("model fell over")

    st, _sent, texts = _run_final(Failing([]))
    assert texts == ["This is the end of the day."]
    assert st.loops_detected == 1
    assert st.loops_recovered == 0


def test_loop_filter_off_leaves_everything_alone():
    engine = _LoopingEngine([])
    sent: list[dict] = []
    original = streaming.manager.broadcast_json

    async def capture(payload):
        sent.append(payload)

    streaming.manager.broadcast_json = capture
    whisper_engine.set_engine(engine)
    try:
        st = StreamingTranscriber(matching_enabled=False)
        st.loop_filter = False
        asyncio.run(st._infer_and_emit(b"\x00\x00" * 12800, 0.0, 1))
    finally:
        whisper_engine.set_engine(None)
        streaming.manager.broadcast_json = original
    texts = [p["text"] for p in sent if p.get("type") == "transcription"]
    assert texts.count("The end of the day.") == 26
    assert len(engine.calls) == 1
    assert st.loops_detected == 0


def test_a_clean_chunk_costs_no_extra_inference():
    class Clean(_LoopingEngine):
        def transcribe(self, audio, language=None, **hints):
            self.calls.append(hints)
            return [_segment("Turn with me to John 3:16.", ratio=1.4)]

    engine = Clean([])
    st, _sent, texts = _run_final(engine)
    assert texts == ["Turn with me to John 3:16."]
    assert st.loops_detected == 0
    # One pass, no re-decode: the recovery must not cost anything on the
    # chunks that are fine, which is all of them but a handful per run.
    assert len(engine.calls) == 1
