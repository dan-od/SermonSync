"""Spoken scripture-reference parser: clean speech and Whisper-damaged text."""

from __future__ import annotations

import pytest
from engine.matching.reference_parser import (
    RefContext,
    ReferenceTracker,
    parse_references,
)


def refs(text, ctx=None, chapters=False):
    return [r.reference for r in parse_references(text, ctx, include_chapters=chapters)]


@pytest.mark.parametrize(
    "text, expected",
    [
        # Written forms
        ("John 3:16", ["John 3:16"]),
        ("Romans 8:28-30", ["Romans 8:28-30"]),
        ("1 Corinthians 13:4-7", ["1 Corinthians 13:4-7"]),
        ("Philippians 4:13.", ["Philippians 4:13"]),
        ("Psalm 23:1", ["Psalms 23:1"]),
        ("Psalms 91:1", ["Psalms 91:1"]),
        ("Song of Solomon 2:4", ["Song of Solomon 2:4"]),
        ("Song of Songs 8:6", ["Song of Solomon 8:6"]),
        ("Revelations 3:20", ["Revelation 3:20"]),
        ("Matthew 6:33 and Luke 12:31", ["Matthew 6:33", "Luke 12:31"]),
        # Spoken forms
        ("turn with me to John chapter three verse sixteen", ["John 3:16"]),
        ("John three sixteen", ["John 3:16"]),
        ("Romans eight twenty eight", ["Romans 8:28"]),
        ("Romans chapter eight, verse twenty-eight", ["Romans 8:28"]),
        ("Isaiah fifty-three five", ["Isaiah 53:5"]),
        ("Psalm a hundred and nineteen verse one hundred and five", ["Psalms 119:105"]),
        ("Psalm one hundred nineteen verse eleven", ["Psalms 119:11"]),
        ("Genesis chapter 1 verse 1 to 3", ["Genesis 1:1-3"]),
        ("Ephesians 2 verses 8 through 10", ["Ephesians 2:8-10"]),
        ("Proverbs 3 5 and 6", ["Proverbs 3:5-6"]),
        ("Hebrews 11 one", ["Hebrews 11:1"]),
        ("Matthew 6, verse 33", ["Matthew 6:33"]),
        ("Joshua chapter 1 from verse 8", ["Joshua 1:8"]),
        # Ordinals
        ("first Corinthians 13 4 through 7", ["1 Corinthians 13:4-7"]),
        ("1st John 1:9", ["1 John 1:9"]),
        ("First John one nine", ["1 John 1:9"]),
        ("second Timothy three sixteen", ["2 Timothy 3:16"]),
        ("2nd Timothy 1:7", ["2 Timothy 1:7"]),
        ("II Kings 2:9", ["2 Kings 2:9"]),
        ("third John verse 2", ["3 John 1:2"]),  # single chapter book
        ("Third John 1 2", ["3 John 1:2"]),
        # Whisper-style damage
        ("John 3, 16", ["John 3:16"]),
        ("John 3.16", ["John 3:16"]),
        ("John 316", ["John 3:16"]),
        ("Romans 828", ["Romans 8:28"]),
        ("Psalm 119105", ["Psalms 119:105"]),
        ("Michael 6 8", ["Micah 6:8"]),
        ("June 1 24", ["Jude 1:24"]),
        ("Hey guy 2 4", ["Haggai 2:4"]),
        ("X 2 38", ["Acts 2:38"]),
        ("Acts 2:38", ["Acts 2:38"]),
        ("Zachariah 4 6", ["Zechariah 4:6"]),
        # Everyday words are not books without numbers / separators
        ("Mark my words", []),
        ("mark 5 minutes on the clock", []),
        ("the numbers 1 2 3", []),
        ("Numbers 23 19", ["Numbers 23:19"]),
        ("numbers 23:19", ["Numbers 23:19"]),
        ("Mark 5 verse 3", ["Mark 5:3"]),
        ("I did a good job 2 days ago", []),
        ("Michael 6", []),          # homophone without a verse
        ("michael 6 8", []),        # lowercase homophone, bare numbers
        ("he told June 3 things", []),
        # Invalid references are rejected by the Bible DB
        ("John 22:1", []),
        ("Jude 2:1", []),
        ("Psalm 23:7", []),
        ("John 3:16-99", ["John 3:16"]),
        # Chapter-only and ambiguous collapsed numbers emit nothing
        ("Turn to Romans 8", []),
        ("Psalm 2312", []),
        # Run-together verse ranges and single-chapter books
        ("Jeremiah eight 2022", ["Jeremiah 8:20-22"]),
        ("John 3 1617", ["John 3:16-17"]),
        ("Jude verse 24", ["Jude 1:24"]),
        ("third John verse two", ["3 John 1:2"]),
        ("Philemon verse 6", ["Philemon 1:6"]),
    ],
)
def test_parse_table(text, expected):
    assert refs(text) == expected


def test_chapter_only_included_when_asked():
    assert refs("Turn to Romans chapter 8", chapters=True) == ["Romans 8"]


def test_carry_over_verse_and_next_verse():
    ctx = RefContext()
    assert refs("Let's go to John chapter 3.", ctx) == []
    assert refs("Look at verse 17.", ctx) == ["John 3:17"]
    assert refs("And the next verse says", ctx) == ["John 3:18"]
    assert refs("verses 20 to 21", ctx) == ["John 3:20-21"]
    assert refs("Chapter 4 verse 2", ctx) == ["John 4:2"]


def test_carry_over_needs_context():
    assert refs("verse 17 says") == []
    assert refs("the next verse") == []


def test_collapsed_number_resolved_by_context():
    ctx = RefContext()
    refs("Turn to Psalm 23.", ctx)
    assert refs("Psalm 2312", ctx) == ["Psalms 23:1-2"]


def test_confidence_and_kind():
    (ref,) = parse_references("John 3:16")
    assert ref.confidence == pytest.approx(0.95) and ref.kind == "explicit"
    (ref,) = parse_references("John 316")
    assert ref.kind == "collapsed" and ref.confidence < 0.95
    (ref,) = parse_references("Michael 6 8")
    assert ref.kind == "homophone"


def test_tracker_joins_split_reference_and_dedupes():
    tr = ReferenceTracker()
    assert tr.feed("Open your Bibles to John three", 0.0, 3.0) == []
    (ref,) = tr.feed("sixteen. For God so loved", 3.0, 6.0)
    assert ref.reference == "John 3:16"
    assert 3.0 <= ref.t <= 4.5
    # Re-parsed window and a repeat within 15 s: no second result.
    assert tr.feed("the world. John 3:16 again", 6.0, 9.0) == []


def test_tracker_growing_range_is_one_reference():
    tr = ReferenceTracker()
    (ref,) = tr.feed("first Corinthians 13 4", 0.0, 2.0)
    assert ref.reference == "1 Corinthians 13:4"
    assert tr.feed("through 7 love is patient", 2.0, 4.0) == []


def test_tracker_carry_over_across_chunks():
    tr = ReferenceTracker()
    assert tr.feed("Romans chapter eight", 0.0, 2.0) == []
    (ref,) = tr.feed("verse twenty eight says all things", 2.0, 5.0)
    assert ref.reference == "Romans 8:28"
    # Long after the window, carry-over still applies (context TTL 5 min).
    (ref,) = tr.feed("now look at verse thirty one", 60.0, 62.0)
    assert ref.reference == "Romans 8:31"


def test_tracker_same_reference_later_is_new():
    tr = ReferenceTracker()
    assert len(tr.feed("John 3:16", 0.0, 1.0)) == 1
    assert len(tr.feed("and again John 3:16", 40.0, 41.0)) == 1


def test_tracker_context_expires():
    tr = ReferenceTracker(context_ttl=30.0)
    tr.feed("John chapter 3", 0.0, 1.0)
    tr.feed("unrelated talk", 20.0, 21.0)
    assert tr.feed("verse 5", 100.0, 101.0) == []


def test_book_without_chapter_breaks_carry_over():
    ctx = RefContext()
    assert refs("Jeremiah eight verse twenty-two", ctx) == ["Jeremiah 8:22"]
    # "John verse two" (3 John with "third" lost): unknown chapter, so it must
    # not become Jeremiah 8:2 ...
    assert refs("John verse two, beloved, I wish above all things", ctx) == []
    # ... and a later bare "verse" does not reach back to Jeremiah either.
    assert refs("verse three", ctx) == []


def test_tracker_waits_for_a_trailing_tens_word():
    tr = ReferenceTracker()
    assert tr.feed("Mathew thirteen fifty", 0.0, 2.0) == []
    (ref,) = tr.feed("four, to a point I have to say", 2.0, 4.0)
    assert ref.reference == "Matthew 13:54"


def test_tracker_trailing_tens_with_punctuation_is_complete():
    tr = ReferenceTracker()
    (ref,) = tr.feed("Romans eight verse twenty.", 0.0, 2.0)
    assert ref.reference == "Romans 8:20"


def test_tracker_window_never_splits_a_reference():
    """'John' leaving the window must not orphan 'verse two' (which would then
    carry over to the previous passage)."""
    tr = ReferenceTracker()
    assert [r.reference for r in tr.feed("Jeremiah eight verse twenty-two.", 0.0, 1.0)] == [
        "Jeremiah 8:22"
    ]
    assert tr.feed("daughter not recovered? John", 10.0, 12.0) == []
    assert tr.feed("verse two, beloved, I wish", 12.5, 14.0) == []
    for k in range(10):  # the window slides on long after
        assert tr.feed(f"above all things, part {k}", 15.0 + 2 * k, 16.0 + 2 * k) == []
    assert len(tr._segments) < 12


# --------------------------------------------------------------------------
# SS-080: reference shapes, ranges, and stale carry-over
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text,want",
    [
        # A hyphen straight after the chapter is the separator, not a range.
        ("Luke 11-1", "Luke 11:1"),
        ("Genesis 1-1 in the beginning", "Genesis 1:1"),
        # "up to" / "up till" / "down to" are range words with an adverb.
        ("Luke 6:13 up till 14", "Luke 6:13-14"),
        ("Luke 6,13 Up till 14", "Luke 6:13-14"),
        ("Philippians two five down to verse eleven", "Philippians 2:5-11"),
        # Digits written straight onto a number word by the ASR.
        ("Isaiah 373one he said the remnant", "Isaiah 37:31"),
        # Shapes that already worked and must keep working.
        ("John 3 16 for god so loved", "John 3:16"),
        ("Revelation 5 12", "Revelation 5:12"),
        ("Jeremiah eight 2022", "Jeremiah 8:20-22"),
        ("Isaiah chapter nine from verse six to seven", "Isaiah 9:6-7"),
    ],
)
def test_ss080_reference_shapes(text, want):
    assert want in [r.reference for r in parse_references(text)]


def test_ss080_impossible_reference_yields_nothing():
    """Psalm 28 has 9 verses, so "Psalm 28-22" must not become a card.

    The hyphen-as-separator rule makes this parse as 28:22; validity against
    bible.db is what stops it, and no swapped reading (22:28) is supported by
    context either.
    """
    assert parse_references("Psalm 28-22") == []


def test_ss080_split_range_waits_for_its_end():
    """A reference whose range word ends the chunk waits one chunk.

    The eval captions split "chapter nine from verse six to" / "seven", and
    emitting 9:6 straight away loses the range for good.
    """
    tracker = ReferenceTracker()
    assert tracker.feed("The coming of Jesus, Isaiah", 704.0, 706.5) == []
    assert tracker.feed("chapter nine from verse six to", 706.5, 707.7) == []
    got = tracker.feed("seven. We must understand that", 707.7, 710.5)
    assert [r.reference for r in got] == ["Isaiah 9:6-7"]


def test_ss080_a_trailing_range_word_that_leads_nowhere_still_emits():
    """Waiting is self-healing: a stray "to" costs a chunk, not the reference."""
    tracker = ReferenceTracker()
    assert tracker.feed("John chapter three verse sixteen to", 10.0, 12.0) == []
    got = tracker.feed("be honest I love that verse", 12.0, 15.0)
    assert [r.reference for r in got] == ["John 3:16"]


def test_ss080_same_chapter_carry_still_reaches_back():
    """Carry-over must survive a long gap inside one passage.

    In the eval captions a preacher read Ezekiel 36:25, :26 and :27 with gaps
    of 49 s and 130 s; a time-based cut-off tight enough to stop the bad
    carries below would have broken these.
    """
    tracker = ReferenceTracker()
    tracker.feed("Ezekiel 36 verse 25 then will I sprinkle clean water", 4540.0, 4543.0)
    got = tracker.feed("look at verse 27 and I will put my spirit within you", 4719.0, 4722.0)
    assert [r.reference for r in got] == ["Ezekiel 36:27"]


def test_ss080_recent_chapter_change_still_carries_the_book():
    """"John chapter three ... now chapter four verse one" is one passage."""
    tracker = ReferenceTracker()
    tracker.feed("John chapter three verse sixteen", 100.0, 102.0)
    got = tracker.feed("now chapter four verse one", 115.0, 117.0)
    assert [r.reference for r in got] == ["John 4:1"]


def test_ss080_stale_chapter_change_emits_nothing_and_stops_carrying():
    """A new chapter with no book spoken must not borrow a stale one.

    From the eval captions: 245 s after "Nehemiah 13:3" the preacher said
    "second Corinthians chapter 6 ... verse 14" and the ASR mangled the book,
    so the tracker produced Nehemiah 6:14 — "be not unequally yoked", which is
    2 Corinthians 6:14. Every following bare verse inherited the same wrong
    book. Once the book is unknown the only safe answer is silence, until a
    book is spoken again.
    """
    tracker = ReferenceTracker()
    assert [r.reference for r in tracker.feed(
        "Nehemiah 13 verse three now it came to pass", 3188.0, 3190.0
    )] == ["Nehemiah 13:3"]

    assert tracker.feed(
        "chapter 6 and i'm reading from verse 14 be not unequally yoked", 3430.5, 3434.5
    ) == []
    assert tracker.feed(
        "verse 16 and what agreement has the temple of god with idols", 3473.0, 3476.0
    ) == []

    # A spoken book clears the block, and carry works again after it.
    assert [r.reference for r in tracker.feed(
        "in Exodus chapter 12 from verse 44", 3838.0, 3841.0
    )] == ["Exodus 12:44"]
    assert [r.reference for r in tracker.feed(
        "look at verse 45 also", 3860.0, 3862.0
    )] == ["Exodus 12:45"]


def test_ss084_a_book_stranded_at_a_chunk_seam_never_carries_another_book():
    """The chapter lost at a chunk seam must not become the previous book's.

    From the SS-083 eval run: "...to know the mysteries of the kingdom,
    Matthew | 13 and verse 11" was cut between fragments at exactly
    "Matthew | 13", and the ASR dropped the "13". The stranded "Matthew"
    parsed to nothing at all, so the bare "verse 11" that followed was read
    as a same-chapter carry from the Genesis 21 passage being read before it
    — losing Matthew 13:11 *and* emitting a confident Genesis 21:11 at the
    same moment. A book we heard with a chapter we did not is a move to an
    unknown passage; the only safe answer is silence.
    """
    tracker = ReferenceTracker()
    assert [r.reference for r in tracker.feed(
        "Genesis 21 verse 1 and the Lord visited Sarah", 154.0, 157.0
    )] == ["Genesis 21:1"]

    assert tracker.feed("to know the mysteries of the kingdom Matthew", 446.0, 449.0) == []
    assert tracker.feed("and verse 11.", 449.0, 450.0) == []


def test_ss084_the_chapter_arriving_in_the_next_fragment_still_resolves():
    """Same seam, but the ASR kept the "13": the window re-reads both halves."""
    tracker = ReferenceTracker()
    tracker.feed("Genesis 21 verse 1 and the Lord visited Sarah", 154.0, 157.0)
    tracker.feed("to know the mysteries of the kingdom Matthew", 446.0, 449.0)
    got = tracker.feed("13 and verse 11.", 449.0, 450.0)
    assert [r.reference for r in got] == ["Matthew 13:11"]


def test_ss084_a_book_named_in_passing_costs_the_next_bare_verse():
    """The documented price of the fix: a passing mention silences a carry.

    A book named in passing while another passage is being read is
    indistinguishable, from the text alone, from a book whose chapter was
    lost at a seam. Both reset the context to the named book with no chapter,
    so a following bare "verse N" emits nothing rather than guessing. That
    costs a card the old code would have got right here — and is the same
    rule that stops it inventing Genesis 21:11 in the test above. Naming the
    chapter ("Genesis 21 verse 2") or re-reading the book brings it back.
    """
    tracker = ReferenceTracker()
    tracker.feed("Genesis 21 verse 1 and the Lord visited Sarah", 100.0, 103.0)
    tracker.feed("as Matthew also tells us", 110.0, 112.0)
    assert tracker.feed("look at verse 2 and Sarah conceived", 115.0, 118.0) == []

    # Naming the passage again restores it.
    assert [r.reference for r in tracker.feed(
        "back to Genesis 21 verse 2 and Sarah conceived", 120.0, 123.0
    )] == ["Genesis 21:2"]


def test_ss084_a_bare_verse_still_carries_when_no_book_intervenes():
    """The ordinary same-chapter carry is untouched."""
    tracker = ReferenceTracker()
    tracker.feed("Genesis 21 verse 1 and the Lord visited Sarah", 100.0, 103.0)
    got = tracker.feed("look at verse 2 and Sarah conceived", 115.0, 118.0)
    assert [r.reference for r in got] == ["Genesis 21:2"]
