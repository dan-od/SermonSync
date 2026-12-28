"""SS-087: the book-name cue decode.

The cue is the trigger, not the reading: `tiny.en` gets "Ephesians" right and
"thirteen fifty-four" wrong, so a book name arms a final-quality pass a couple
of seconds later, when the chapter and verse are in the audio. Everything it
raises is provisional and a final still confirms or retracts it.
"""

from __future__ import annotations

import asyncio

from engine.matching.book_cue import find_book_cues, new_book_cue
from engine.matching.interim_stage0 import InterimStage0
from engine.transcription import streaming, whisper_engine
from engine.transcription.streaming import StreamingTranscriber


class TestBookCues:
    def test_canonical_book_names_are_cues(self):
        assert [c.book for c in find_book_cues("turn with me to Ephesians")] == ["Ephesians"]
        assert [c.book for c in find_book_cues("open your Bible to Matthew")] == ["Matthew"]

    def test_ordinals_are_read_as_part_of_the_name(self):
        assert [c.book for c in find_book_cues("first Corinthians")] == ["1 Corinthians"]
        assert [c.book for c in find_book_cues("2 Timothy")] == ["2 Timothy"]

    def test_the_longest_name_wins(self):
        # "1 John", not "John", when the ordinal is there.
        assert [c.book for c in find_book_cues("look at 1 John")] == ["1 John"]

    def test_everyday_word_books_are_not_cues(self):
        # The whole reason for the narrower rule: a sermon says these
        # constantly without meaning the book.
        for text in (
            "the acts of the apostles",
            "that is your job",
            "the numbers tell us",
            "mark my words",
            "the judges of the land",
        ):
            assert find_book_cues(text) == [], text

    def test_homophones_are_not_cues(self):
        # The parser's own guesses at a misheard word; too weak to spend an
        # extra pass on.
        assert find_book_cues("effusions") == []
        assert find_book_cues("corinth") == []

    def test_a_cue_fires_once_not_every_interim(self):
        # Interims re-decode a growing buffer, so the same name comes back
        # pass after pass.
        first = new_book_cue("turn to Ephesians", None)
        assert first is not None and first.book == "Ephesians"
        assert new_book_cue("turn to Ephesians chapter", "Ephesians") is None
        assert new_book_cue("turn to Ephesians chapter one", "Ephesians") is None

    def test_a_different_book_arms_again(self):
        cue = new_book_cue("Ephesians one, and also Matthew", "Ephesians")
        assert cue is not None and cue.book == "Matthew"

    def test_no_book_name_is_no_cue(self):
        assert new_book_cue("and the Lord said unto them", None) is None


class TestTrustedStage0:
    """A cue decode is final-quality, so one pass is enough — but the card is
    still provisional until a final says otherwise."""

    def _stage(self):
        def hydrate(ref):
            return {
                "reference": ref.reference, "book": ref.book, "chapter": ref.chapter,
                "verse": ref.verse, "text": "...", "confidence": 0.95,
            }

        return InterimStage0(hydrate)

    def test_one_trusted_pass_raises_a_card(self):
        stage = self._stage()
        cards = stage.feed("turn with me to John 3:16 and see", trusted=True)
        assert [c["reference"] for c in cards] == ["John 3:16"]
        assert cards[0]["provisional"] is True

    def test_an_untrusted_pass_still_needs_two(self):
        stage = self._stage()
        assert stage.feed("turn with me to John 3:16 and see") == []
        assert len(stage.feed("turn with me to John 3:16 and see")) == 1

    def test_a_trusted_pass_does_not_disturb_the_interim_chain(self):
        stage = self._stage()
        stage.feed("turn with me to Romans 8:28 now")          # first interim
        stage.feed("look at John 3:16 and see", trusted=True)   # cue decode
        # The second interim still agrees with the first, so Romans lands.
        assert [c["reference"] for c in stage.feed("turn with me to Romans 8:28 now")] == [
            "Romans 8:28"
        ]

    def test_a_trusted_card_is_still_retracted_when_no_final_confirms_it(self):
        stage = self._stage()
        assert stage.feed("look at John 3:16 and see", trusted=True)
        retractions: list[dict] = []
        for _ in range(4):
            retractions += stage.settle([])
        assert [r["reference"] for r in retractions] == ["John 3:16"]

    def test_an_incomplete_reference_is_not_raised_even_when_trusted(self):
        # Nothing after the number: "John 3:1" is what "John 3:16" looks like
        # a moment before it is finished.
        stage = self._stage()
        assert stage.feed("turn with me to John 3:16", trusted=True) == []


class _CueEngine:
    is_mock = False
    backend = "fake"
    model_size = "fake"
    device = "cpu"
    compute_type = "n/a"

    def __init__(self, text="Ephesians chapter one verse twenty-one, and so"):
        self.text = text
        self.calls = 0

    def transcribe(self, audio, language=None, **hints):
        self.calls += 1
        return [{
            "text": self.text, "start": 0.0, "end": 2.0, "confidence": 0.9,
            "no_speech_prob": 0.01, "avg_logprob": -0.2, "compression_ratio": 1.5,
            "language": "en",
        }]


def _transcriber(cue_decode=True):
    st = StreamingTranscriber(matching_enabled=False)
    st.cue_decode = cue_decode
    return st


class TestArming:
    def _run_interim(self, st, monkeypatch, engine):
        """One interim pass with a stubbed partial engine.

        The interim path takes `_partial_engine`, not the main engine: on this
        machine that is a real tiny.en, which is exactly the model whose
        garbled numbers the cue decode exists to work around.
        """
        monkeypatch.setattr(st, "_partial_engine", lambda: engine)
        monkeypatch.setattr(st, "_partial_shares_main_engine", lambda: False)
        monkeypatch.setattr(streaming.manager, "broadcast_json", _noop_broadcast())
        asyncio.run(st._emit_partial(b"\x00\x00" * 16000, st._chunk_seq))

    def test_an_interim_with_a_book_name_arms_the_cue(self, monkeypatch):
        st = _transcriber()
        self._run_interim(st, monkeypatch, _CueEngine())
        assert st._cue_book == "Ephesians"
        assert st._cue_due_at is not None

    def test_nothing_is_armed_when_the_setting_is_off(self, monkeypatch):
        st = _transcriber(cue_decode=False)
        self._run_interim(st, monkeypatch, _CueEngine())
        assert st._cue_book is None
        assert st._cue_due_at is None

    def test_an_interim_with_no_book_name_arms_nothing(self, monkeypatch):
        st = _transcriber()
        self._run_interim(st, monkeypatch, _CueEngine("and the Lord said unto them"))
        assert st._cue_book is None
        assert st._cue_due_at is None


def _noop_broadcast():
    async def broadcast(_payload):
        return None

    return broadcast


class TestReadiness:
    def test_a_cue_is_not_due_before_its_delay(self):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() + 5
        st._buf.extend(b"\x00\x00" * 32000)
        assert st._ready_for_cue() is False

    def test_a_due_cue_with_enough_audio_is_ready(self):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() - 0.1
        st._buf.extend(b"\x00\x00" * 32000)
        assert st._ready_for_cue() is True

    def test_a_pending_final_always_wins(self):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() - 0.1
        st._buf.extend(b"\x00\x00" * 32000)
        st._final_pending = True
        assert st._ready_for_cue() is False

    def test_too_little_audio_is_not_worth_a_pass(self):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() - 0.1
        st._buf.extend(b"\x00\x00" * 800)
        assert st._ready_for_cue() is False

    def test_only_one_cue_decode_is_ever_in_flight(self):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() - 0.1
        st._buf.extend(b"\x00\x00" * 32000)

        async def check():
            async def forever():
                await asyncio.sleep(10)

            st._cue_task = asyncio.ensure_future(forever())
            try:
                return st._ready_for_cue()
            finally:
                st._cue_task.cancel()

        assert asyncio.run(check()) is False

    def test_a_reset_disarms_the_cue(self):
        st = _transcriber()
        st._cue_book = "Ephesians"
        st._cue_due_at = streaming.time.time() + 1
        st.reset()
        assert st._cue_book is None
        assert st._cue_due_at is None
        assert st._ready_for_cue() is False


class TestCueDecode:
    def test_a_cue_decode_runs_stage_0_on_its_own_text(self, monkeypatch):
        st = StreamingTranscriber(matching_enabled=True)
        st.cue_decode = True
        engine = _CueEngine()
        seen: list[tuple[str, bool]] = []

        class FakeOrchestrator:
            async def emit_interim_results(self, text, trusted=False):
                seen.append((text, trusted))
                return None

        monkeypatch.setattr(
            "engine.matching.orchestrator.get_orchestrator", lambda: FakeOrchestrator()
        )
        whisper_engine.set_engine(engine)
        try:
            asyncio.run(st._cue_decode(b"\x00\x00" * 32000, st._chunk_seq))
        finally:
            whisper_engine.set_engine(None)
        assert engine.calls == 1
        assert seen == [("Ephesians chapter one verse twenty-one, and so", True)]
        assert st.cue_decodes == 1

    def test_a_cue_decode_overtaken_by_its_chunk_is_discarded(self, monkeypatch):
        st = StreamingTranscriber(matching_enabled=True)
        st.cue_decode = True
        called: list[str] = []

        class FakeOrchestrator:
            async def emit_interim_results(self, text, trusted=False):
                called.append(text)
                return None

        monkeypatch.setattr(
            "engine.matching.orchestrator.get_orchestrator", lambda: FakeOrchestrator()
        )
        whisper_engine.set_engine(_CueEngine())
        try:
            # The chunk this was armed on has already closed.
            asyncio.run(st._cue_decode(b"\x00\x00" * 32000, st._chunk_seq - 1))
        finally:
            whisper_engine.set_engine(None)
        assert called == []
        assert st.cue_decodes == 0

    def test_a_failing_cue_decode_is_swallowed(self, monkeypatch):
        class Failing(_CueEngine):
            def transcribe(self, audio, language=None, **hints):
                raise RuntimeError("model fell over")

        st = StreamingTranscriber(matching_enabled=True)
        st.cue_decode = True
        whisper_engine.set_engine(Failing())
        try:
            asyncio.run(st._cue_decode(b"\x00\x00" * 32000, st._chunk_seq))
        finally:
            whisper_engine.set_engine(None)
        assert st.cue_decodes == 0


# ---------------------------------------------------------------------------
# The setting: off by default, until it has been measured.
# ---------------------------------------------------------------------------

class _Store:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})

    def set_setting(self, k, v):
        self.stored[k] = v

    def get_setting(self, k, default=None):
        return self.stored.get(k, default)


class TestSetting:
    def test_the_cue_decode_is_off_by_default(self):
        assert StreamingTranscriber().cue_decode is False
        assert streaming.streaming_transcriber.cue_decode is False

    def test_a_stored_value_is_restored(self, monkeypatch):
        import engine.config.store as store_mod

        before = streaming.streaming_transcriber.cue_decode
        monkeypatch.setattr(
            store_mod, "get_store", lambda: _Store({"matching.cue_decode": "true"})
        )
        try:
            streaming.apply_persisted_cue_decode()
            assert streaming.streaming_transcriber.cue_decode is True
        finally:
            streaming.streaming_transcriber.cue_decode = before

    def test_off_words_are_honoured(self, monkeypatch):
        import engine.config.store as store_mod

        before = streaming.streaming_transcriber.cue_decode
        for value in ("", "0", "false", "off", "no"):
            monkeypatch.setattr(
                store_mod,
                "get_store",
                lambda value=value: _Store({"matching.cue_decode": value}),
            )
            try:
                streaming.streaming_transcriber.cue_decode = True
                streaming.apply_persisted_cue_decode()
                assert streaming.streaming_transcriber.cue_decode is False, value
            finally:
                streaming.streaming_transcriber.cue_decode = before

    def test_a_broken_store_leaves_it_off(self, monkeypatch):
        import engine.config.store as store_mod

        def boom():
            raise RuntimeError("no store")

        before = streaming.streaming_transcriber.cue_decode
        monkeypatch.setattr(store_mod, "get_store", boom)
        try:
            streaming.streaming_transcriber.cue_decode = True
            streaming.apply_persisted_cue_decode()
            assert streaming.streaming_transcriber.cue_decode is False
        finally:
            streaming.streaming_transcriber.cue_decode = before

    def test_the_endpoint_switches_it_live(self):
        from api.settings import SettingUpdate, put_setting
        from engine.matching.orchestrator import CUE_DECODE_SETTING

        before = streaming.streaming_transcriber.cue_decode
        try:
            put_setting(SettingUpdate(key=CUE_DECODE_SETTING, value=True))
            assert streaming.streaming_transcriber.cue_decode is True
            put_setting(SettingUpdate(key=CUE_DECODE_SETTING, value=False))
            assert streaming.streaming_transcriber.cue_decode is False
        finally:
            streaming.streaming_transcriber.cue_decode = before


class TestFinalsHavePriority:
    """A cue decode holds the engine guard while it runs, so a cut that falls
    due behind it waits. Checking only the present leaves that window open."""

    def _armed(self, buffered_seconds):
        st = _transcriber()
        st._cue_due_at = streaming.time.time() - 0.1
        st._buf.extend(b"\x00\x00" * int(buffered_seconds * 16000))
        st._buf_offset = 0
        st._fed_bytes = len(st._buf)
        st._last_feed_ts = streaming.time.time()
        return st

    def test_a_cue_stands_down_near_the_chunk_ceiling(self):
        st = self._armed(st_seconds := 5.0)
        assert st_seconds + streaming.CUE_DECODE_LOOKAHEAD_SECONDS >= st.max_chunk_seconds
        assert st._cut_due_soon() is True
        assert st._ready_for_cue() is False

    def test_a_cue_runs_with_the_ceiling_far_off(self):
        st = self._armed(2.0)
        assert st._cut_due_soon() is False
        assert st._ready_for_cue() is True

    def test_a_cue_stands_down_when_silence_is_about_to_cut(self):
        st = self._armed(2.0)
        # The speaker stopped: the silence flush is already most of the way
        # through, so a cut lands well inside the lookahead.
        st._last_feed_ts = streaming.time.time() - (st.silence_flush_seconds - 0.1)
        assert st._cut_due_soon() is True
        assert st._ready_for_cue() is False
