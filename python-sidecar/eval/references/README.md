# Frozen expected-reference fixtures (SS-080)

`expected_refs.json` here takes priority over references parsed out of the captions
(`scoring.py` prefers it, then filters to the stretches a run actually played). One directory
per `source_id`, so every run against that source scores against the same ground truth.

## Why these are frozen

Before SS-080 the "expected" references were produced by `ReferenceTracker` — **the same parser
Stage 0 uses**. Scoring Stage 0 against its own reading of the captions has two problems:

1. **It moves.** SS-080 extends the parser (separators, ranges). A parser that catches more also
   *expects* more, so "recall >= baseline" is measured against a target that shifts underneath it.
2. **It was wrong.** Hand-checking all 94 references across the two main sources against
   `bible.db` found **11 wrong** (~12%). The dominant failure is the tracker carrying a stale
   book or chapter onto a bare "verse N" spoken later:

   - `John 1:10` was really **John 10:10** — "the thief cometh" — with the book-chapter held over
     from an earlier John 1:12.
   - `Nehemiah 6:14/16/17/18` were really **2 Corinthians 6:14/16/17/18** — "be not unequally
     yoked", "come out from among them" — with `Nehemiah` held over from Nehemiah 13.
   - `Isaiah 37:3` was really **Isaiah 37:31**: the captions read "373one" and the collapsed-number
     logic split it wrong.

   Every correction was confirmed verbatim against `bible.db`, not by eye.

So the fixture is the ground truth and the parser is the thing under test, which is the only way
round that lets a precision change be measured honestly.

## Fields

`t` and `ref` are what the scorer reads; `verse_end` is supported for ranges. The rest is
provenance, ignored by the loader and kept so a correction can be audited:

**`t` is where the reference *starts* being read out** — the start of the caption line it was
spoken in, which is what these files were frozen from. The scorer needs the other end as well,
since "spoken → card" is counted from the moment the verse number has actually been said: it
recovers that from the captions (the end of the same line), matching what the caption-derived
path has always measured. Give `t_end` to state it outright for an entry whose captions cannot
supply it. SS-083: before that recovery existed the single mark was used for both ends, which
added 1.2–1.6 s of phantom latency per reference and collapsed the reference-span WER window.

| field | meaning |
| --- | --- |
| `status` | `confirmed`, `confirmed-uncertain`, `corrected`, `range-missed` |
| `parser_said` | what `ReferenceTracker` produced, for the ones that were changed |
| `caption` | the caption text the reference was spoken in |
| `note` | why it was corrected, dropped or merged |

A dropped reference is simply absent: if the matcher emits it anyway that is a false positive,
which is the point — `John 1:13` was never spoken.

## The set

| role | source_id | refs | captions | recommended window |
| --- | --- | --- | --- | --- |
| primary | `youtube-i9jrxriaq1q` | 41 | **uploaded** (0.83 agreement with auto, so genuinely human) | 700–2230 s full, 1440–2230 s for iteration |
| secondary | `youtube-x-iw1iahjji` | 49 | auto | 1400–2400 s, or 3100–4400 s |
| anchor | `youtube-nx0sdpxhs8u` | 10 | auto | 121.08–541.08 s — the SS-078 run B / SS-079 run E window |

The anchor is there for continuity: it is the only window with recorded before/after figures
going back to SS-078, so it is how a latency change stays comparable across tickets.

Windows are a run parameter (`--start` / `--duration`), not part of the fixture — the scorer
filters by what was played, so one fixture per source serves every window.
