# SS-087 Part 3 — the loop filter and cue decode, measured

Nine runs on 2026-12-28, 20:57–22:21 EST, on `main` at `1129e4f` (the SS-088 merge). Mac mini M1,
8 cores, 16 GB, macOS 27.3. mlx-whisper `large-v3-turbo`, metal/float16 — the same engine SS-082
measured on. One sidecar on port 8010 with a scratch `SERMONSYNC_DATA_DIR`, nothing else running
(Chrome quit, OrbStack not running, VoiceShortcuts idle), the whole suite under `caffeinate -dimsu`.
Load checked before every run: **1.77–2.89 throughout, never deferred, no run skipped.** Every run
played from the eval cache at speed 1.0, one at a time, scored against the frozen fixtures in
`eval/references/`.

Arms were set per run with `run_feed.py --set`, which assigns the attribute on the live transcriber
for that run and restores it afterwards. No default was touched and no setting was persisted.

| arm | loop filter | cue_decode | how |
| --- | --- | --- | --- |
| A — as shipped | on | off | no overrides |
| B — cue decode | on | **on** | `--set streaming.cue_decode=true` |
| C — loops control | **off** | off | `--set streaming.loop_filter=false` |

**Both flags were verified end to end before the suite ran.** A deliberate typo
(`streaming.loop_filter_typo`) ends the run in `error: unknown override` rather than passing
silently — `apply_overrides` `hasattr`-checks each key against the live `streaming_transcriber`
singleton and aborts — so an accepted `streaming.loop_filter=false` is proof the attribute was set.
A 90 s arm-B probe reported `cue_decode.count: 1` in its own metrics. Each run's `metrics.json`
records the override it ran under; all nine are correct.

**WER here is agreement with YouTube auto-captions, not accuracy.** None of the three fixtures has a
hand-corrected `reference.txt`; they carry `expected_refs.json` only. WER is usable as an A-vs-C
*difference* and not as an absolute.

## The answers

**1. The loop filter never fired. Not once, in any of the nine runs.** `loops_detected` and
`loops_recovered` are 0 across all three clips and all three arms, arm A included. There were no
loop re-decodes, so there is no re-decode text to report and no WER difference to attribute: arm A
and arm C ran the *same* effective configuration. **The SS-082 run logs remain the only evidence
the loop filter has ever had.**

**2. Cue decode misses its main gate and raised nothing at all.** Six cue decodes fired across the
three arm-B runs. They raised **zero** cards — zero provisional, zero confirmed, zero retracted —
and cost 9.7 s of extra inference. The spoken→card gate fails by 0.87 s, and it fails because the
mechanism is inert on this audio, not because it is slow.

## Arm A vs arm C — the loop filter

| | Christmas A | Christmas C | Monday A | Monday C | anchor A | anchor C |
| --- | --- | --- | --- | --- | --- | --- |
| loops detected / recovered | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| loop extra inference | 0.0 s | 0.0 s | 0.0 s | 0.0 s | 0.0 s | 0.0 s |
| WER (caption agreement) | 0.2275 | 0.2209 | 0.2836 | 0.2848 | 0.1420 | 0.1342 |
| ref-span WER | 0.283 | 0.245 | 0.200 | 0.236 | 0.278 | 0.278 |
| refs recall | 17/19 | 17/19 | 7/11 | 7/11 | 3/3 | 3/3 |
| refs precision | 17/17 | 17/18 | 7/9 | 7/8 | 3/3 | 3/3 |
| hallucinations /10 min | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

Because the filter never engaged, **every A–C difference in this table is run-to-run noise with no
mechanism behind it** — which makes the pair a free calibration of the noise floor on current main:

- WER moved by **0.0066, 0.0012 and 0.0078** with nothing changed. That sits inside the ±0.01–0.02
  band `CLAUDE.md` already records, and confirms it.
- Recall was **identical** in all three pairs.
- Precision moved by one card in two of the three pairs — Christmas gained a wrong `1 Peter 2:2`,
  Monday swapped a wrong `Romans 2:8` for a wrong `Romans 2:1`. **One wrong card is inside the
  noise.** Any future result resting on a single card is not a result.

### Why no loops, when SS-082 had three?

These are the same two clips that produced the three looping chunks SS-087 was built from
(xmas seq=101 "The end of the day." ×26, monday seq=324 "yea, of your father" ×12, monday seq=424
"Be true." ×7). Those runs were on `feature/ss-082-interim-defaults` at `416336c`; these are on
`1129e4f`, and the same windows at the same speed on the same engine now decode without looping at
all. Something between those two commits changed how often Whisper loops here. That is not a result
this suite can settle, and it is the single most useful thing to find out next — the filter's whole
justification is a behaviour these clips no longer reproduce.

## Arm B vs arm A — cue decode

| gate | required | Christmas A | Christmas B | verdict |
| --- | --- | --- | --- | --- |
| spoken→card median (Christmas) | ≤ 3 s | 3.91 s | **3.87 s** | **FAIL — misses by 0.87 s** |
| wrong-verse cards added vs A | zero | 0 wrong | 0 wrong | pass |
| recall ≥ arm A | ≥ | 17/19 | 17/19 | pass |
| speech end→final p50 not worse | ≤ A | 1.825 s | 1.832 s | pass (+0.007 s, noise) |

Full figures:

| | Christmas A | Christmas B | Monday A | Monday B | anchor A | anchor B |
| --- | --- | --- | --- | --- | --- | --- |
| speech end→final p50 / p95 | 1.825 / 2.314 s | 1.832 / 2.329 s | 1.689 / 2.225 s | 1.681 / 2.143 s | 1.734 / 2.278 s | 1.738 / 2.297 s |
| spoken→card median / p95 | 3.91 / 8.84 s | 3.87 / 8.81 s | 5.00 / 11.57 s | 5.36 / 11.23 s | 5.94 / 6.80 s | 5.98 / 6.84 s |
| refs recall | 17/19 | 17/19 | 7/11 | 9/11 | 3/3 | 3/3 |
| refs precision | 17/17 | 17/17 | 7/9 | 9/10 | 3/3 | 3/3 |
| WER (caption agreement) | 0.2275 | 0.2275 | 0.2836 | 0.2713 | 0.1420 | 0.1322 |
| cue decodes (superseded) | 0 | 4 (1) | 0 | 1 (0) | 0 | 1 (0) |
| cue extra inference | — | 6.9 s | — | 1.4 s | — | 1.4 s |
| provisional raised / confirmed / retracted | 0 / 0 / 0 | **0 / 0 / 0** | 0 / 0 / 0 | **0 / 0 / 0** | 0 / 0 / 0 | **0 / 0 / 0** |

**Gates 2, 3 and 4 pass vacuously.** A mechanism that raises no card cannot add a wrong one, cannot
lose a reference, and cannot delay a final. They should not be read as the feature behaving well.

### Every cue decode that fired, and what it decoded

| run | rt | armed on | decoded text | cost |
| --- | --- | --- | --- | --- |
| xmas-B | 26.3 s | — | *(superseded, discarded)* | 1315 ms |
| xmas-B | 72.7 s | Jeremiah | "22 he said for the heart of my daughter i am" | 1430 ms |
| xmas-B | 132.2 s | Ephesians | "sit this way" | 1337 ms |
| xmas-B | 278.2 s | Revelation | "is the lamb that was like" | 1371 ms |
| xmas-B | 524.9 s | Joshua | "again they thought that born again is just coming to church" | 1464 ms |
| monday-B | 375.5 s | Romans | "Greetings from the joint." | 1359 ms |
| anchor-B | 8.9 s | Genesis | "does what he said and the Lord" | 1356 ms |

**Not one of them contains the book name it was armed on, so Stage 0 had no complete reference to
parse and raised nothing.** This is structural, not bad luck. The cue arms on the interim that
carries the book name and then waits `CUE_DECODE_DELAY_SECONDS = 2.0` for the chapter and verse to
be spoken. Median chunk length in these runs was 6.75–6.81 s, and 67–98 of each run's chunks closed
on the `ceiling` rather than on a pause. By the time the cue is due, a cut has usually already
closed the chunk that held the book name, and `_cue_decode` is handed a buffer that *begins after
it*. The delay that exists to let the numbers arrive is the same delay that loses the book.

The anchor run shows the other half of the problem even when a cue is not too late: its cue decoded
at rt 8.9 s, but the card was already on screen at **7.68 s**, put there by the chunk's own final.
Where the cue is early enough to help, the final is generally close behind it.

Monday-B's two extra references (Joshua 5:8 and 5:9, which A and C both missed) are **not** the cue's
doing — Monday's only cue fired at rt 375 s armed on "Romans", hundreds of seconds away from those
verses, and raised no card. They came from the finals. The most likely route is indirect: a cue
decode takes `_engine_guard`, which nudges chunk boundaries, which changes what Whisper sees. That is
variance, not a benefit, and arm A and arm C agreeing at 7/11 against B's 9/11 is a one-run
difference of ~18 recall points — right at the ±15-point noise band `CLAUDE.md` records.

## Runs, cuts and compute

| run | load at start | chunks | median | cut reasons | finals infer | partials infer |
| --- | --- | --- | --- | --- | --- | --- |
| xmas-A | 2.46 | 120 | 6.75 s | ceiling 68, pause 52, stale_drop 1 | 173.6 s | 193.0 s |
| xmas-B | 2.45 | 120 | 6.75 s | ceiling 67, pause 53, stale_drop 1 | 170.2 s | 190.4 s |
| xmas-C | 2.26 | 121 | 6.75 s | ceiling 66, pause 55, stale_drop 1 | 172.7 s | 188.9 s |
| monday-A | 2.82 | 105 | 6.81 s | ceiling 97, pause 8, stale_drop 1 | 149.2 s | 195.2 s |
| monday-B | 2.71 | 105 | 6.81 s | ceiling 98, pause 7, stale_drop 1 | 145.3 s | 201.6 s |
| monday-C | 2.89 | 105 | 6.81 s | ceiling 97, pause 8, stale_drop 1 | 146.9 s | 198.9 s |
| anchor-A | 1.77 | 74 | 6.77 s | ceiling 54, pause 20, stale_drop 4 | 103.2 s | 102.6 s |
| anchor-B | 2.22 | 74 | 6.79 s | ceiling 55, pause 19, stale_drop 4 | 104.6 s | 104.6 s |
| anchor-C | 2.29 | 74 | 6.77 s | ceiling 55, pause 19, stale_drop 4 | 103.0 s | 102.0 s |

Windows: Christmas `i9jrxRIAq1Q` 1590–2190 s; Monday `X-iW1iAhJJI` 3900–4500 s; anchor
`nx0SdPXHS8U` 121.08–541.08 s. Zero hallucinations per 10 min in all nine.

## Recommendations

**No default changed.** Cue decode clearly fails its gate, so it stays off — no PR. Nothing was
tuned to try to pass it.

- **Cue decode: leave off.** It missed the Christmas latency gate (3.87 s against ≤ 3 s), and on
  these three clips it raised no card in six attempts while costing 9.7 s of inference. Turning it
  on today buys nothing. It is not obviously unfixable — the 2 s delay fighting the cut is a
  concrete, named cause, and a cue that re-decoded the *previous* chunk's tail along with the
  current buffer would at least have the book name in the audio it reads. That is a redesign, not a
  default flip, and it should be measured on a clip where cues actually arm often.
- **Loop filter: keep it, but know what it rests on.** It is not costing anything measurable — zero
  detections means zero extra inference and zero clipped speech — so there is no case for removing
  it. But this suite could not confirm a benefit either, and the honest position is that its
  evidence is still exactly what SS-087's PR said it was: the SS-082 logs. Before it is trusted,
  replay the three recorded SS-082 chunks through `find_loop` directly, which is a unit test rather
  than a 10-minute run, and find out what changed between `416336c` and `1129e4f` that stopped these
  clips from looping.
- **Both questions deserve a clip that actually exercises them.** Three clips at 10 minutes produced
  zero loops and six inert cues. Picking sources *because* they loop, or because they contain many
  "turn with me to <book> chapter <n>" openings with long pauses before the numbers, would make the
  next pass worth its two hours.

---

## Addendum — was SS-084's chunk-seam overlap why the loops stopped?

One run on 2026-12-29, 06:29 EST, same machine, same engine, `main` at `1129e4f`, loop filter **on**,
Chrome quit, under `caffeinate -dimsu`, load 1.67 at start — quieter than any of the nine above.
Christmas only, once:

```
run_feed.py explicit_refs --label xmas-nooverlap --set streaming.chunk_overlap_seconds=0
```

**Answer: no. The loops did not come back.** `loops_detected` 0, `loops_recovered` 0, exactly as with
the overlap in place. SS-084's overlap is **not** the reason these clips stopped looping, and the
cause is elsewhere.

**The flag demonstrably took effect**, so this is a real negative and not an inert override: median
chunk length fell from **6.75 s to 6.00 s**, which is precisely the 0.75 s of carried audio removed
from every chunk. `metrics.json` records `{"streaming.chunk_overlap_seconds": 0}`.

| | xmas-A (overlap 0.75 s) | xmas-nooverlap (0) |
| --- | --- | --- |
| **loops detected / recovered** | **0 / 0** | **0 / 0** |
| chunks / median | 120 / 6.75 s | 121 / 6.00 s |
| cut reasons | ceiling 68, pause 52, stale_drop 1 | ceiling 68, pause 53, stale_drop 1 |
| refs recall | 17/19 | 14/19 |
| refs precision | 17/17 | 14/16 |
| hallucinations /10 min | 0.0 | 1.0 |
| WER (caption agreement) | 0.2275 | 0.1582 |
| ref-span WER | 0.283 | 0.160 |
| speech end→final p50 / p95 | 1.825 / 2.314 s | 1.823 / 2.346 s |
| spoken→card median | 3.91 s | 3.10 s |

So the loop filter's standing is unchanged by this run: still a safety net with no demonstrated
trigger on current main, and the SS-082 logs are still its only evidence.

Two things the run turned up on the way past, both from a single run and therefore directional only:

- **The overlap does appear to earn its place — for Stage 0 recall, not for loops.** Turning it off
  lost three references that arm A found (`1 Peter 2:24`, `Jeremiah 8:22`, `Luke 24:31`) and added two
  wrong cards (`3 John 1:2`, `John 3:31`), both of the shape a chunk starting cold on a reference
  produces. That is a bigger move than the one-card A–C noise measured above, in the direction
  SS-084 intended.
- **WER got *better* with the overlap off (0.2275 → 0.1582) while reference recall got worse.** Those
  two cannot both be accuracy. The likely reading is that `strip_overlap_repeat` is under-removing
  the overlap's re-transcribed words, so they land as insertions against the captions and inflate
  WER on every overlapped run — which would mean the WER figures throughout this document carry a
  penalty that has nothing to do with the arms being compared. Worth a look on its own; it is not a
  case for turning the overlap off, since recall and precision both moved the other way.

---

## Addendum 2 — the overlap dedupe is under-removing. Confirmed, from recorded runs only.

No new runs. The check is possible entirely from what is already on disk, because the two sides of
every seam are recorded separately: `tap.emit("inference", …)` fires **before** the dedupe loop, so
its `segments` carry the **pre-dedupe** text, while the `ws` `transcription` `is_final` events are
broadcast **after** `strip_overlap_repeat`, so they carry the **post-dedupe** text. Comparing the two
per chunk shows exactly what was stripped and what survived.

### It fails to fire on most of the seams where it must

A `pause` cut can legitimately strip nothing — its 0.75 s of carried audio is silence. A `ceiling`
cut lands mid-speech, so its overlap always contains words and the dedupe must fire:

| run | ceiling seams: fired | ceiling seams: **nothing stripped** | miss rate |
| --- | --- | --- | --- |
| xmas-A | 40 | 27 | 40 % |
| monday-A | 32 | **64** | **67 %** |
| anchor-A | 37 | 16 | 30 % |

On Monday the dedupe removes the minority of what it is there to remove.

### What it costs, as a controlled pair

Same clip, same engine, overlap the only difference. `hyp−ref` is how much longer the transcript is
than the caption reference:

| run | overlap | hyp−ref | insertions | deletions | WER |
| --- | --- | --- | --- | --- | --- |
| xmas-nooverlap (2026-12-29) | 0 | **−4** | **54** | 58 | **0.1582** |
| xmas-A (tonight) | 0.75 s | **+164** | **191** | 27 | **0.2275** |
| ss084-xmas-ovoff | 0 | +1 | 56 | 55 | 0.1614 |
| ss084-xmas-ovon | 0.75 s | +153 | 184 | 31 | 0.2294 |
| ss084-monday-ovoff | 0 | +18 | 57 | 39 | 0.2253 |
| ss084-monday-ovon | 0.75 s | +125 | 135 | 10 | 0.2612 |
| ss084-anchor-ovoff | 0 | −9 | **9** | 18 | **0.0421** |
| ss084-anchor-ovon | 0.75 s | +118 | **122** | 4 | **0.1371** |

**With the overlap off the transcript matches the reference length within ±18 words in all four
pairs. With it on, every run is 12–16 % longer and insertions roughly triple** — on the anchor they
go from 9 to 122, a 13× rise, and WER from 0.0421 to 0.1371. Substitutions are unchanged (Christmas:
130 in both arms), which is what you expect if the extra errors are duplicated words rather than
misheard ones. The whole WER gap is insertions, lightly offset by fewer deletions: Christmas
130+27+191 = 348 errors against 130+58+54 = 242, and 106/1530 = 0.0693, exactly the observed gap.

### Why it fails

`strip_overlap_repeat` only strips when the previous tail's **last k words exactly equal** the new
text's **first k words**. Two things break that, and when the match fails there is no partial
credit — nothing is stripped and the entire overlap passes through.

The decisive one: **the previous chunk's final word is itself the overlap's leading edge**, and is
frequently rendered differently by the two passes, which destroys the suffix/prefix alignment even
though the duplication is plainly visible. Real seams, all `ceiling`, all stripped nothing:

| previous chunk's tail | next chunk's broadcast head | duplicated |
| --- | --- | --- |
| …he who believes and is **by** | **and is** baptized shall be saved | "and is" |
| …find in the acts of the **apocalypse** | **acts of the** apostles from acts chapter 2 | "acts of the" |
| …that is the headquarters of **which** | **headquarters of** witches i said… | "headquarters of" |
| …immediately people **repent** | **repented** and believed they were baptized | "repent/repented" |
| …prospered being heard **not just receive** | **not just receiving** healing | "not just receiv-" |

In every row, dropping just the tail's last word would have made the match succeed.

Two secondary defects, both visible in the code rather than measured here:

- Only the **first surviving segment** is ever stripped — `pending_overlap` is cleared after one. If
  the duplicated span runs into the second segment, the remainder survives untouched.
- `self._overlap_tail` is assigned from the **pre-dedupe** joined text (`streaming.py:1044-1047`),
  so the next seam is matched against a transcript the operator never saw, including words already
  stripped from the broadcast.

### What this means for the eval record

- **The nine runs above are internally valid.** All three arms carried the same 0.75 s overlap, so
  the A/B/C comparisons stand. What is inflated is the absolute WER, in all nine.
- **Post-SS-084 runs are not WER-comparable with SS-080 or SS-082.** The overlap arrived in
  `ccf2688`, after SS-082's `416336c`, so those baselines were measured without it.
- The similar-looking inflation in `ss082-xmas-off` (+151 words, 195 insertions) is **not** this bug.
  Its seq 101 is the 27-segment "The end of the day." loop at `compression_ratio` 14.895 — the very
  chunk SS-087 was built from. Two different mechanisms, nearly identical magnitude, which is a good
  reason to read an insertion spike by its cause and not its size.

### Recommendation

Make the match tolerant of one bad word instead of all-or-nothing. Retrying the alignment with the
tail's last one or two words dropped would have recovered every example in the table above, and it is
a small, unit-testable change to a pure function — `strip_overlap_repeat` takes strings and returns a
string, so the seams recorded in tonight's `events.jsonl` are themselves a ready-made fixture set.

A time-based strip — drop whatever falls inside the known 0.75 s — looks cleaner but is not safe on
this evidence: segment timestamps are chunk-relative but unreliable (seq 29 reports a single segment
spanning 0.0–7.84 s inside a 6.83 s chunk), and word-level timestamps are not recorded, so the whole
first segment would have to go and real speech with it.

Worth fixing on its own ticket, ahead of any further WER measurement: at 12–16 % transcript inflation
it is larger than every effect the last three measurement passes were trying to detect.

---

## Addendum 3 — the dedupe fix, and the proof it does not deliver

Fix on `fix/ss-084-overlap-dedupe`: the match tolerates up to two garbled trailing words on the
previous tail, is capped at what the overlap's own duration could hold, is counted once over the
chunk and spent across its segments, and matches against the text actually broadcast. All six project
checks pass (eslint, `tsc --noEmit`, vitest 381, Vite build, pytest 558, ruff).

One proof run, Christmas, overlap on (0.75 s), load 2.27 at start, Chrome quit:

| | xmas-A (before) | **xmas-dedupefix** | xmas-nooverlap |
| --- | --- | --- | --- |
| WER (caption agreement) | 0.2275 | **0.2235** | 0.1582 |
| refs recall | 17/19 | **17/19** | 14/19 |
| refs precision | 17/17 | **17/17** | 14/16 |
| hyp−ref words | +164 | **+166** | −4 |
| insertions | 191 | **186** | 54 |
| words stripped at seams | 95 | **99** | 0 |

**Recall held at 17/19 and precision stayed clean, so the fix is not over-stripping. But WER did not
move: 0.2275 → 0.2235 is inside the ±0.01–0.02 noise band. The proof fails on its WER half.** Nothing
was tuned to try to rescue it.

### Why — Addendum 2's remedy was aimed at a minority of the damage

Counting, on real `ceiling` seams, how often each rule finds anything at all:

| run | ceiling seams | exact match fires | tolerant match fires | **neither** |
| --- | --- | --- | --- | --- |
| xmas-dedupefix | 65 | 38 | **40** | 25 |
| xmas-A | 67 | 40 | **41** | 26 |
| monday-A | 96 | 32 | **38** | 58 |

The tolerant match adds 1–2 seams on Christmas and 6 on Monday. It does what it was built for, but
**38–60 % of mid-speech seams contain no lexical overlap for any text matcher to find.** Addendum 2's
examples were drawn disproportionately from Monday's failures, where the one-garbled-word shape is
real; generalising from them to Christmas was wrong.

What the Christmas seams actually look like — second pass against first, same 0.75 s of audio:

| previous tail ends | next chunk's head begins |
| --- | --- |
| …with him where in heavenly **places** | **heavily places** how far above chapter… |
| …no wonder jeremiah 8 **2022** | **22** he said for the heart… |
| …up with me and **the verse** | **and in verse** 22 he said… |
| …nori covard | that john verse 2 beloved i… |

The second pass does not repeat the first pass's words; it renders the same audio as **different
words**, which the scorer counts as insertions no matter what. Of roughly 230 overlap-induced words a
run, the dedupe reaches about 99 — some 43 % — and no improvement to text matching reaches the rest.

### What this means

- **The fix is worth keeping on its own terms**: the matcher is strictly better, the two secondary
  defects were real, recall and precision are unharmed, and the behaviour is now pinned by 13 tests
  built from recorded seams. It is not worth keeping as a WER fix, because it is not one.
- **Text matching is the wrong instrument.** Suppressing the overlap's output has to be positional —
  decode with the overlap for context, then drop the words that fall inside it. That needs word-level
  timestamps (`word_timestamps=True`), which are not currently requested and are not free. Segment
  timestamps will not do: the usual Christmas chunk is a single segment spanning the whole buffer.
- **Until then the overlap is a straight trade**, and both halves are now measured: it is worth
  3 references of Stage 0 recall on Christmas (17/19 against 14/19) and costs about 0.07 of caption
  WER. Keeping it is the right call, since recall is the pipeline's product and captions WER is only
  agreement with another ASR.
- **The WER non-comparability across SS-084 stands and matters more than before**, since it is now
  known to be unfixable by dedupe: no WER from a run before `ccf2688` can be set beside one after it.
