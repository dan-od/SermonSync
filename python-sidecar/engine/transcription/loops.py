"""SS-087: repetition-loop detection for Whisper finals.

Whisper sometimes falls into a repetition loop and emits the same phrase over
and over. SS-082 measured what that costs: one looping final adds 130-150
insertions to a 10-minute run and moves captions WER by 8-14 points, which is
an order of magnitude more than any difference those runs were trying to
measure. Worse for the operator, the words that should have been in that
chunk — sometimes a verse reference — are gone.

`compression_ratio_threshold=2.4` does not catch them, and it is not that the
threshold is missing on the mlx path: `MLXWhisperEngine.transcribe` passes it,
and mlx-whisper reports the ratio back. The SS-082 runs recorded 14.895,
12.754 and 2.607 on the three looping chunks. Whisper uses the threshold only
to decide whether to *retry* at the next temperature, and after the last rung
of the ladder it keeps whatever it got. With SS-078's live ladder of
[0.0, 0.4] that is two attempts, and a chunk that loops at both is emitted.
Nothing downstream looked again, so all seven SS-082 runs reported zero
hallucinations while carrying these.

`hallucination_reason` missed them for a second reason: its rules only fire
when a segment is `alone`, and two of the three shapes below arrive as many
segments.

The three shapes, taken from the SS-082 `events.jsonl`:

- 27 segments in a 0.8 s chunk, 26 of them "The end of the day."
  (xmas-off seq=101, compression_ratio 14.895)
- one 149-word segment, "yea, of your father" twelve times over
  (monday-off seq=324, compression_ratio 12.754)
- 8 segments, 7 of them "Be true."
  (monday-on seq=424, compression_ratio 2.607)

So the detector needs to see a repeat across segments *and* inside one, and
2.607 is how modest the ratio evidence can be — which is why the ratio only
corroborates here and never triggers on its own.

The rate check is the one unambiguous signal. No one speaks 130 words in
0.8 s; a chunk claiming more than MAX_WORDS_PER_SECOND is not speech however
its text is shaped, so it needs no repeat structure to be rejected.
"""

from __future__ import annotations

from dataclasses import dataclass

# A phrase has to come back this many times in a row before it is a loop
# rather than rhetoric. Preachers do repeat themselves — "Amen. Amen. Amen."
# is three — so the bar sits above the longest honest repetition seen in the
# eval sources, and the real loops clear it easily at 7 and 26.
LOOP_MIN_SEGMENT_REPEATS = 4
LOOP_MIN_NGRAM_REPEATS = 4
# Loops repeat a short phrase. Beyond this many words a "repeat" is more
# likely a speaker returning to a theme, and a verse quoted twice is not junk.
LOOP_NGRAM_MAX_WORDS = 8
# Below this a segment is too short for an n-gram repeat to mean anything.
LOOP_MIN_WORDS_FOR_NGRAM = 12
# Fast English preaching runs about 4 words/second. 6 leaves headroom over any
# real delivery; the looping 0.8 s chunk claimed about 160.
MAX_WORDS_PER_SECOND = 6.0
LOOP_MIN_WORDS_FOR_RATE = 12
# Corroboration only, never a trigger: "Be true." looped at 2.607.
LOOP_COMPRESSION_RATIO = 2.4


@dataclass(frozen=True)
class LoopFinding:
    """A loop in one chunk, and where the trustworthy text stops.

    `kind` is the signal that fired. `segment_index` is the first segment that
    is part of the loop; everything before it is kept. `keep_words` truncates
    *that* segment's text to its first N words, for a loop that lives inside a
    single segment. `detail` is for the log and the tap.
    """

    kind: str
    segment_index: int
    keep_words: int | None
    repeats: int
    detail: str


def tokens(text: str) -> list[str]:
    """Lowercased alphanumeric words, punctuation discarded."""
    cleaned = "".join(c if c.isalnum() or c.isspace() else " " for c in (text or "").lower())
    return cleaned.split()


def _normalise(text: str) -> str:
    return " ".join(tokens(text))


def repeated_segment_run(texts: list[str]) -> tuple[int, str, int] | None:
    """The first run of one phrase repeated back to back across segments.

    Returns (index of the run's first segment, the phrase, how many times).
    Consecutive by design: a loop is a stuck decoder, so its repeats are
    adjacent. The same phrase recurring across a chunk with other speech
    between is someone making a point.
    """
    normalised = [_normalise(t) for t in texts]
    index = 0
    while index < len(normalised):
        phrase = normalised[index]
        if not phrase:
            index += 1
            continue
        run = 1
        while index + run < len(normalised) and normalised[index + run] == phrase:
            run += 1
        if run >= LOOP_MIN_SEGMENT_REPEATS:
            return index, phrase, run
        index += run
    return None


def repeated_ngram_cut(words: list[str]) -> tuple[int, int, int] | None:
    """The start of a phrase repeated back to back inside one segment.

    Returns (word index where the repetition starts, phrase length, repeats).
    Shortest phrase length wins, so "yea of your father" is found as the
    4-word unit it is rather than as some multiple of it.
    """
    if len(words) < LOOP_MIN_WORDS_FOR_NGRAM:
        return None
    best: tuple[int, int, int] | None = None
    for size in range(1, LOOP_NGRAM_MAX_WORDS + 1):
        for start in range(len(words) - size * LOOP_MIN_NGRAM_REPEATS + 1):
            phrase = words[start:start + size]
            repeats = 1
            while words[start + size * repeats:start + size * (repeats + 1)] == phrase:
                repeats += 1
            if repeats >= LOOP_MIN_NGRAM_REPEATS and (best is None or start < best[0]):
                best = (start, size, repeats)
        if best is not None:
            return best
    return None


def find_loop(segments: list[dict], chunk_seconds: float | None = None) -> LoopFinding | None:
    """The loop in a chunk's segments, or None.

    Segments already marked `dropped` are ignored — the blocklist and
    short-chunk rules ran first and their verdict stands.
    """
    live = [
        (i, s) for i, s in enumerate(segments)
        if (s.get("text") or "").strip() and not s.get("dropped")
    ]
    if not live:
        return None
    texts = [s.get("text") or "" for _, s in live]
    ratios = [s.get("compression_ratio") or 0.0 for _, s in live]
    corroborated = max(ratios) >= LOOP_COMPRESSION_RATIO if ratios else False

    run = repeated_segment_run(texts)
    if run is not None:
        offset, phrase, repeats = run
        return LoopFinding(
            kind="repeated_segments",
            segment_index=live[offset][0],
            keep_words=None,
            repeats=repeats,
            detail=(
                f"{repeats}x {phrase!r} across segments"
                + (f", compression_ratio {max(ratios):.3f}" if corroborated else "")
            ),
        )

    for index, segment in live:
        words = tokens(segment.get("text") or "")
        cut = repeated_ngram_cut(words)
        if cut is not None:
            start, size, repeats = cut
            phrase = " ".join(words[start:start + size])
            return LoopFinding(
                kind="repeated_ngram",
                segment_index=index,
                keep_words=start,
                repeats=repeats,
                detail=(
                    f"{repeats}x {phrase!r} within one segment"
                    + (f", compression_ratio {max(ratios):.3f}" if corroborated else "")
                ),
            )

    if chunk_seconds and chunk_seconds > 0:
        total = sum(len(tokens(t)) for t in texts)
        rate = total / chunk_seconds
        if total >= LOOP_MIN_WORDS_FOR_RATE and rate > MAX_WORDS_PER_SECOND:
            return LoopFinding(
                kind="impossible_rate",
                segment_index=live[0][0],
                keep_words=0,
                repeats=0,
                detail=f"{total} words in {chunk_seconds:.2f}s = {rate:.1f} words/s",
            )
    return None


def truncate_to_tokens(text: str, keep: int) -> str:
    """The leading `keep` tokens of `text`, with its own spacing and marks.

    `keep` counts tokens() words, which is not the same as splitting on
    whitespace: tokens() breaks on punctuation too, so "father,yea" is two
    there and one here. Walking the raw words and counting the tokens each
    contributes keeps the two in step, and keeps the original punctuation on
    the text the operator reads.
    """
    if keep <= 0:
        return ""
    out: list[str] = []
    counted = 0
    for word in text.split():
        n = len(tokens(word))
        if counted + n > keep:
            break
        out.append(word)
        counted += n
        if counted == keep:
            break
    return " ".join(out).strip().rstrip(",;:-")


def clip_loop(segments: list[dict], finding: LoopFinding) -> int:
    """Remove the looping text in place; returns how many words survived.

    Everything from `segment_index` on is marked `dropped="loop"`, so the
    repeated block is never shown. When the loop is inside one segment, that
    segment keeps the words before the repetition started.
    """
    kept = 0
    for index, segment in enumerate(segments):
        if index < finding.segment_index:
            kept += len(tokens(segment.get("text") or ""))
            continue
        if index == finding.segment_index and finding.keep_words:
            head = truncate_to_tokens(segment.get("text") or "", finding.keep_words)
            if head:
                segment["text"] = head
                kept += len(tokens(head))
                continue
        segment["dropped"] = "loop"
    return kept
