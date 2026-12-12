"""SS-082: Stage 0 over interim transcription text."""

from __future__ import annotations

import asyncio

import pytest
from engine.matching import orchestrator as orch_mod
from engine.matching.interim_stage0 import CONFIRM_GRACE_FINALS, InterimStage0
from engine.matching.orchestrator import INTERIM_STAGE0_SETTING, PipelineOrchestrator


class _Store:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})

    def set_setting(self, k, v):
        self.stored[k] = v

    def get_setting(self, k, default=None):
        return self.stored.get(k, default)


def _hydrate(ref):
    """Stand in for the Stage 0 matcher's DB lookup."""
    return {
        "reference": ref.reference,
        "book": ref.book,
        "chapter": ref.chapter,
        "verse": ref.verse,
        "verse_end": ref.verse_end,
        "text": f"the text of {ref.reference}",
        "version": "ENGLISHNKJ",
        "confidence": ref.confidence,
        "stage": 0,
        "kind": ref.kind,
        "text_span": None,
    }


def _gate():
    return InterimStage0(_hydrate)


def _final(book, chapter, verse, verse_end=None):
    return {"book": book, "chapter": chapter, "verse": verse, "verse_end": verse_end}


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------


def test_one_interim_is_not_enough():
    """A single pass is a hypothesis. Two that agree is a reading."""
    gate = _gate()
    assert gate.feed("turn with me to John 3 16 for God so loved") == []


def test_two_consecutive_interims_raise_the_card():
    gate = _gate()
    gate.feed("turn with me to John 3 16 for God so loved")
    cards = gate.feed("turn with me to John 3 16 for God so loved the world")
    assert [c["reference"] for c in cards] == ["John 3:16"]
    assert cards[0]["provisional"] is True


def test_a_reference_at_the_very_end_waits():
    """No word after the number yet, so the number may not be finished.

    This is the guard that matters: an interim is a prefix of a phrase that is
    still growing, and "John 3:1" is what "John 3:16" looks like a moment
    before the speaker gets to the second digit.
    """
    gate = _gate()
    assert gate.feed("turn with me to John 3 1") == []
    assert gate.feed("turn with me to John 3 1") == []


def test_a_growing_verse_number_raises_only_the_finished_one():
    gate = _gate()
    assert gate.feed("turn with me to John 3 1") == []
    assert gate.feed("turn with me to John 3 16") == []
    cards = gate.feed("turn with me to John 3 16 for")
    assert [c["reference"] for c in cards] == ["John 3:16"]


def test_a_misheard_book_name_is_never_raised():
    """"Michael 7:18" is the parser's guess that Micah was misheard. Raising a
    card from that, on text that is itself a draft, is a guess too far."""
    gate = _gate()
    gate.feed("Michael 7 18 and he will have compassion")
    assert gate.feed("Michael 7 18 and he will have compassion on us") == []


def test_an_everyday_word_book_is_still_raised():
    """Mark and Acts are labelled "weak" because the words have other uses,
    but the parser has already demanded a capital or an explicit separator.
    Dropping them would cost this stage two of the most-preached books."""
    gate = _gate()
    gate.feed("Mark 1 35 and in the morning")
    cards = gate.feed("Mark 1 35 and in the morning rising up")
    assert [c["reference"] for c in cards] == ["Mark 1:35"]


def test_a_card_is_raised_once_however_many_interims_follow():
    gate = _gate()
    gate.feed("open to Romans 8 28 and we")
    assert len(gate.feed("open to Romans 8 28 and we know")) == 1
    assert gate.feed("open to Romans 8 28 and we know that all things") == []


def test_reset_forgets_the_utterance_in_progress():
    gate = _gate()
    gate.feed("turn with me to John 3 16 for God")
    gate.reset()
    assert gate.feed("turn with me to John 3 16 for God so loved") == []
    assert gate.pending == 0


# --------------------------------------------------------------------------
# Confirming and retracting
# --------------------------------------------------------------------------


def _raise(gate, text_a, text_b):
    gate.feed(text_a)
    cards = gate.feed(text_b)
    assert cards, "fixture should raise a card"
    return cards[0]


def test_a_final_that_names_it_confirms_it():
    gate = _gate()
    _raise(gate, "to John 3 16 for God", "to John 3 16 for God so loved")
    assert gate.settle([_final("John", 3, 16)]) == []
    assert gate.pending == 0


def test_one_silent_final_is_not_enough_to_retract():
    """A reference can straddle a cut: the first final holds half of it and the
    live window joins the rest on the next one."""
    gate = _gate()
    _raise(gate, "to John 3 16 for God", "to John 3 16 for God so loved")
    assert gate.settle([]) == []
    assert gate.pending == 1


def test_an_unconfirmed_reference_is_retracted():
    gate = _gate()
    _raise(gate, "to John 3 16 for God", "to John 3 16 for God so loved")
    for _ in range(CONFIRM_GRACE_FINALS - 1):
        assert gate.settle([]) == []
    retracted = gate.settle([])
    assert [r["reference"] for r in retracted] == ["John 3:16"]
    assert retracted[0]["book"] == "John"
    assert retracted[0]["chapter"] == 3
    assert retracted[0]["verse"] == 16
    assert gate.pending == 0


def test_a_final_naming_a_different_verse_does_not_confirm():
    gate = _gate()
    _raise(gate, "to John 3 16 for God", "to John 3 16 for God so loved")
    gate.settle([_final("John", 3, 17)])
    assert [r["reference"] for r in gate.settle([_final("John", 3, 17)])] == ["John 3:16"]


def test_a_verse_inside_a_provisional_range_confirms_the_range():
    """The deck folds a single verse into a range that covers it, so taking
    the range back would discard the card the operator is looking at."""
    gate = _gate()
    card = _raise(gate, "Luke 6 13 to 24 and he", "Luke 6 13 to 24 and he chose twelve")
    assert card["verse_end"] == 24
    assert gate.settle([_final("Luke", 6, 17)]) == []
    assert gate.pending == 0


def test_a_verse_outside_the_range_confirms_nothing():
    gate = _gate()
    _raise(gate, "Luke 6 13 to 24 and he", "Luke 6 13 to 24 and he chose twelve")
    gate.settle([_final("Luke", 6, 40)])
    assert gate.settle([_final("Luke", 6, 40)])


# --------------------------------------------------------------------------
# Orchestrator wiring
# --------------------------------------------------------------------------


@pytest.fixture
def live_orchestrator():
    orch = orch_mod.get_orchestrator()
    before = orch.interim_stage0
    yield orch
    orch.interim_stage0 = before


def _emitting_orchestrator(monkeypatch, **kwargs):
    """Capture both paths: suggestions go through _emit (which archives them),
    retractions straight to the hub (they are not suggestions)."""
    sent = []
    orch = PipelineOrchestrator(**kwargs)

    async def capture(payload):
        sent.append(payload)

    monkeypatch.setattr(orch, "_emit", capture)
    monkeypatch.setattr(orch_mod.manager, "broadcast_json", capture)
    return orch, sent


def test_interim_matching_is_off_by_default():
    assert PipelineOrchestrator().interim_stage0 is False
    assert orch_mod.get_orchestrator().interim_stage0 is False


def test_nothing_is_emitted_while_the_setting_is_off(monkeypatch):
    orch, sent = _emitting_orchestrator(monkeypatch)
    asyncio.run(orch.emit_interim_results("to John 3 16 for God"))
    asyncio.run(orch.emit_interim_results("to John 3 16 for God so loved"))
    assert sent == []


def test_a_provisional_card_reaches_the_wire(monkeypatch):
    orch, sent = _emitting_orchestrator(monkeypatch, interim_stage0=True)
    monkeypatch.setattr(orch._interim_m(), "_hydrate", _hydrate)
    asyncio.run(orch.emit_interim_results("to John 3 16 for God"))
    asyncio.run(orch.emit_interim_results("to John 3 16 for God so loved"))
    assert len(sent) == 1
    result = sent[0]["results"][0]
    assert result["reference"] == "John 3:16"
    assert result["provisional"] is True


def test_a_final_card_says_it_is_not_provisional(monkeypatch):
    """The deck merges an incoming card over the one it holds, so `False` has
    to be on the wire, not merely absent."""
    orch, _ = _emitting_orchestrator(monkeypatch)
    payload = orch._payload_results([{
        **_hydrate(type("R", (), {
            "reference": "John 3:16", "book": "John", "chapter": 3, "verse": 16,
            "verse_end": None, "confidence": 0.95, "kind": "explicit",
        })()),
        "confidence_pct": 95.0,
        "source_stages": [0],
    }])
    assert payload[0]["provisional"] is False


def test_the_retraction_is_broadcast_with_the_next_fragment(monkeypatch):
    orch, sent = _emitting_orchestrator(monkeypatch, interim_stage0=True)
    monkeypatch.setattr(orch._interim_m(), "_hydrate", _hydrate)
    asyncio.run(orch.emit_interim_results("to John 3 16 for God"))
    asyncio.run(orch.emit_interim_results("to John 3 16 for God so loved"))
    sent.clear()

    # Finals that name nothing at all; the second one gives up on the card.
    for _ in range(CONFIRM_GRACE_FINALS):
        orch.feed_fragment("and so we see what the Lord has done", 1000.0)
    assert orch.has_interim_retractions()
    asyncio.run(orch.emit_fragment_results("and so we see what the Lord has done", []))

    assert [p["type"] for p in sent] == ["suggestion_retracted"]
    assert sent[0]["reference"] == "John 3:16"
    assert sent[0]["reason"] == "unconfirmed"
    assert not orch.has_interim_retractions()


def test_a_retraction_is_not_archived_as_a_suggestion(monkeypatch):
    """The session archive should hold the readings that were made, not a
    provisional card's withdrawal dressed up as one."""
    orch = PipelineOrchestrator(interim_stage0=True)
    archived, broadcast = [], []

    async def to_hub(payload):
        broadcast.append(payload)

    monkeypatch.setattr(orch_mod.manager, "broadcast_json", to_hub)
    monkeypatch.setattr(orch, "_emit", lambda payload: archived.append(payload))
    orch._interim_retractions.append({
        "reference": "John 3:16", "book": "John", "chapter": 3, "verse": 16,
    })
    asyncio.run(orch.emit_fragment_results("nothing to see", []))

    assert [p["type"] for p in broadcast] == ["suggestion_retracted"]
    assert archived == []


def test_no_retraction_when_the_stage_is_off(monkeypatch):
    orch, sent = _emitting_orchestrator(monkeypatch)
    orch.feed_fragment("and so we see what the Lord has done", 1000.0)
    assert not orch.has_interim_retractions()
    assert sent == []


# --------------------------------------------------------------------------
# The setting
# --------------------------------------------------------------------------


def test_settings_put_toggles_the_live_orchestrator(monkeypatch, live_orchestrator):
    from api import settings as api

    store = _Store()
    monkeypatch.setattr(api, "get_store", lambda: store)
    api.put_setting(api.SettingUpdate(key=INTERIM_STAGE0_SETTING, value=True))
    assert live_orchestrator.interim_stage0 is True
    assert store.stored == {INTERIM_STAGE0_SETTING: True}
    api.put_setting(api.SettingUpdate(key=INTERIM_STAGE0_SETTING, value="off"))
    assert live_orchestrator.interim_stage0 is False


def test_the_persisted_setting_is_restored(monkeypatch, live_orchestrator):
    monkeypatch.setattr(
        orch_mod, "get_store", lambda: _Store({INTERIM_STAGE0_SETTING: True}), raising=False
    )
    from engine.config import store as store_mod

    monkeypatch.setattr(store_mod, "get_store", lambda: _Store({INTERIM_STAGE0_SETTING: True}))
    orch_mod.apply_persisted_interim_stage0()
    assert live_orchestrator.interim_stage0 is True


def test_a_broken_store_leaves_interim_matching_off(monkeypatch, live_orchestrator):
    from engine.config import store as store_mod

    class Broken:
        def get_setting(self, key, default=None):
            raise OSError("app.db is locked")

    live_orchestrator.interim_stage0 = True
    monkeypatch.setattr(store_mod, "get_store", lambda: Broken())
    orch_mod.apply_persisted_interim_stage0()
    assert live_orchestrator.interim_stage0 is False
