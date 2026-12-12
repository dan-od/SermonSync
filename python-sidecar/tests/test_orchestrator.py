"""Unit tests for the 4-stage pipeline orchestrator (SS-021)."""

from __future__ import annotations

from engine.matching.orchestrator import PipelineOrchestrator, PipelineThresholds


class FakeMatcher:
    """Returns canned results and records whether it was invoked."""

    def __init__(self, results):
        self.results = results
        self.called = False

    def match(self, sentence, context=None):
        self.called = True
        return list(self.results)


def _res(book, ch, v, conf, stage):
    return {
        "book": book, "chapter": ch, "verse": v, "version": "KJV",
        "reference": f"{book} {ch}:{v}", "text": f"{book} {ch}:{v} text",
        "confidence": conf, "stage": stage,
    }


def test_stage1_short_circuits():
    trie = FakeMatcher([_res("John", 3, 16, 0.97, 1)])
    kw = FakeMatcher([_res("Mark", 1, 1, 0.9, 2)])
    orch = PipelineOrchestrator(spoken_only=False, trie=trie, keyword=kw,
                                llm=FakeMatcher([]), semantic=FakeMatcher([]))
    out = orch.match("for God so loved the world")
    assert out[0]["reference"] == "John 3:16"
    assert trie.called and not kw.called  # stage 2+ skipped


def test_cascades_to_keyword():
    trie = FakeMatcher([])
    kw = FakeMatcher([_res("Romans", 6, 23, 0.88, 2)])
    llm = FakeMatcher([_res("X", 1, 1, 0.9, 3)])
    orch = PipelineOrchestrator(
        spoken_only=False, trie=trie, keyword=kw, llm=llm, semantic=FakeMatcher([])
    )
    out = orch.match("the wages of sin")
    assert out[0]["reference"] == "Romans 6:23"
    assert kw.called and not llm.called


def test_falls_through_to_semantic():
    orch = PipelineOrchestrator(
        spoken_only=False,
        trie=FakeMatcher([]),
        keyword=FakeMatcher([_res("A", 1, 1, 0.4, 2)]),
        llm=FakeMatcher([]),
        semantic=FakeMatcher([_res("Psalms", 23, 1, 0.5, 4)]),
    )
    out = orch.match("thematic allusion")
    refs = [r["reference"] for r in out]
    assert "Psalms 23:1" in refs


def test_dedup_keeps_highest_confidence():
    orch = PipelineOrchestrator(
        spoken_only=False,
        trie=FakeMatcher([_res("John", 3, 16, 0.6, 1)]),
        keyword=FakeMatcher([_res("John", 3, 16, 0.9, 2)]),
        llm=FakeMatcher([]),
        semantic=FakeMatcher([]),
        thresholds=PipelineThresholds(keyword=0.85),
    )
    out = orch.match("...")
    john = [r for r in out if r["reference"] == "John 3:16"]
    assert len(john) == 1
    assert john[0]["confidence"] == 0.9
    assert john[0]["source_stages"] == [1, 2]


def test_min_confidence_filter():
    orch = PipelineOrchestrator(
        spoken_only=False,
        trie=FakeMatcher([]),
        keyword=FakeMatcher([]),
        llm=FakeMatcher([]),
        semantic=FakeMatcher([_res("Z", 1, 1, 0.1, 4)]),
        thresholds=PipelineThresholds(min_confidence=0.35),
    )
    assert orch.match("noise") == []


def test_payload_shape():
    orch = PipelineOrchestrator(
        spoken_only=False,
        trie=FakeMatcher([_res("John", 3, 16, 0.97, 1)]),
        keyword=FakeMatcher([]), llm=FakeMatcher([]), semantic=FakeMatcher([]),
    )
    payload = orch.build_payload("for God so loved the world")
    assert payload["type"] == "suggestions"
    r = payload["results"][0]
    assert set(r) >= {"reference", "text", "confidence", "stage", "version", "confidence_pct"}


def test_real_pipeline_end_to_end():
    """Real matchers (trie/keyword/llm mock) — an explicit quote resolves to
    John 3:16, detected by the trie (stage 1 among its sources)."""
    orch = PipelineOrchestrator(spoken_only=False, semantic=FakeMatcher([]))  # skip heavy S4
    out = orch.match("For God so loved the world")
    assert out[0]["reference"] == "John 3:16"
    assert 1 in out[0]["source_stages"]  # trie detected it
    assert out[0]["confidence"] >= 0.85


# --- low-substance filtering (keeps hallucinated filler out of the deck) ---
def test_has_substance_rejects_filler():
    from engine.matching.orchestrator import has_substance

    for junk in ["Thank you.", "Yeah", "You", "See ya!", "Come on.", "so we are",
                 "Okay okay okay", "", "   ", "Oh."]:
        assert has_substance(junk) is False, junk


def test_has_substance_accepts_real_content():
    from engine.matching.orchestrator import has_substance

    for real in [
        "For God so loved the world",
        "turn with me to the book of Habakkuk",
        "he gave his only begotten son",
        "John 3:16",          # short, but an explicit reference
        "Jn 3:16",            # abbreviated book names are also explicit references
        "let us pray together now",
    ]:
        assert has_substance(real) is True, real


def test_match_and_emit_skips_filler_without_calling_the_pipeline():
    import asyncio

    from engine.matching.orchestrator import PipelineOrchestrator

    orch = PipelineOrchestrator()
    called = []
    orch.build_payload = lambda *a, **k: called.append(a) or {"results": []}
    result = asyncio.run(orch.match_and_emit("Thank you."))
    assert result["results"] == []
    assert called == []


def test_ss080_a_sentence_built_from_matched_fragments_raises_no_second_card():
    """SS-080: the run E duplicate, reproduced.

    SS-078 put Stage 0 on every final fragment so a card need not wait for
    sentence assembly. The sentence built from those fragments is then matched
    again, and the tracker's duplicate check only looks back one 15 s window —
    so in SS-079 run E a 38 s sentence still beginning "verse 2 same scripture
    for sarah conceived" was flushed 32 s after the fragment had already
    produced Genesis 21:2, and raised the card a second time. The pastor said
    it once; the captions at that point hold no reference at all.
    """
    import asyncio

    from engine.matching.orchestrator import PipelineOrchestrator

    orch = PipelineOrchestrator()
    orch.reset_spoken()  # Stage 0's matcher is a process singleton
    emitted: list[dict] = []

    async def capture(payload):
        emitted.append(payload)

    orch._emit = capture

    # As in run E: Genesis 21:1 is read first, so "verse 2" resolves by carry.
    opening = asyncio.run(
        orch.match_fragment_and_emit(
            "genesis 21 verse 1 and the lord visited sarah as he had said", timestamp=974.0
        )
    )
    assert [r["reference"] for r in opening["results"]] == ["Genesis 21:1"]

    fragment = "verse 2 same scripture for sarah conceived and bear abraham a son"
    first = asyncio.run(orch.match_fragment_and_emit(fragment, timestamp=1000.0))
    assert first is not None
    assert [r["reference"] for r in first["results"]] == ["Genesis 21:2"]

    # The assembled sentence arrives 32 s later, still carrying that fragment.
    sentence = (
        fragment + " his old age at the set time which god had spoken listen carefully "
        "this is already a deliverance for someone"
    )
    second = asyncio.run(orch.match_and_emit(sentence, timestamp=1032.0))
    assert second["results"] == []
    assert len(emitted) == 2, "the sentence must not raise the card a third time"
    assert [r["reference"] for p in emitted for r in p["results"]] == [
        "Genesis 21:1",
        "Genesis 21:2",
    ]


def test_ss080_a_sentence_with_new_text_is_still_matched():
    """The guard must not swallow a reference only the sentence contains."""
    import asyncio

    from engine.matching.orchestrator import PipelineOrchestrator

    orch = PipelineOrchestrator()
    orch.reset_spoken()  # Stage 0's matcher is a process singleton
    asyncio.run(orch.match_fragment_and_emit("now turn with me please", timestamp=2000.0))
    result = asyncio.run(
        orch.match_and_emit("now turn with me please to Romans 8 28", timestamp=2002.0)
    )
    assert [r["reference"] for r in result["results"]] == ["Romans 8:28"]


def test_payload_carries_verse_end_for_a_range():
    """A spoken range reaches the UI as a range.

    _payload_results is a whitelist, and verse_end was missing from it: the
    spoken matcher produced it and the broadcast dropped it, so SS-081's range
    title, "+N more" hint, span highlight and fold-into-range all had nothing
    to read. A card for "Ephesians 2:5-6" arrived as a plain Ephesians 2:5.
    """
    from engine.matching.orchestrator import PipelineOrchestrator

    payload = PipelineOrchestrator._payload_results([
        {
            "reference": "Ephesians 2:5-6",
            "book": "Ephesians",
            "chapter": 2,
            "verse": 5,
            "verse_end": 6,
            "text": "even when we were dead in trespasses",
            "version": "ENGLISHNKJ",
            "confidence": 0.95,
            "confidence_pct": 95.0,
            "stage": 0,
            "source_stages": [0],
        }
    ])

    assert payload[0]["verse_end"] == 6


def test_payload_verse_end_is_none_for_a_single_verse():
    """A single verse says so explicitly rather than omitting the field."""
    from engine.matching.orchestrator import PipelineOrchestrator

    payload = PipelineOrchestrator._payload_results([
        {
            "reference": "Jeremiah 8:20",
            "book": "Jeremiah",
            "chapter": 8,
            "verse": 20,
            "text": "The harvest is past",
            "version": "ENGLISHNKJ",
            "confidence": 0.95,
            "confidence_pct": 95.0,
            "stage": 0,
            "source_stages": [0],
        }
    ])

    assert "verse_end" in payload[0]
    assert payload[0]["verse_end"] is None
