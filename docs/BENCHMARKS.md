# SermonSync — Performance Benchmarks

What the pipeline actually costs, on the two machines it has been measured on.
Rewritten for SS-082; the figures before that described a four-stage cascade
with a local LLM, which has not been how the app runs since SS-075.

## What is being measured

```
mic → VAD → Whisper chunk → final text → Stage 0 (spoken reference) → card
```

Only Stage 0 runs in a live service (`matching.spoken_only`, on by default
since SS-075), so the pipeline is **Whisper plus a regex walk**. The matcher is
not the cost and never was: a trie lookup is 0.02 ms and BM25 is 13.6 ms per
sentence, against roughly 1.4 **seconds** for one final inference pass. Every
number below is about ASR.

The figure that matters to an operator is **spoken → card**: from the preacher
saying "John three sixteen" to the card appearing on the deck. It is not the
same as transcription latency, and it is several times larger.

### Reproducing

Component microbenchmarks:

```bash
cd python-sidecar && ../.venv/bin/python scripts/benchmark.py --iters 30 --whisper
```

End-to-end, which is what these numbers come from (the SS-072 harness; see
CLAUDE.md for the cache and fixture layout):

```bash
cd python-sidecar && SERMONSYNC_DEV_FEED=1 ../.venv/bin/python -m uvicorn main:app --port 8010
```

```bash
cd python-sidecar && ../.venv/bin/python scripts/run_feed.py explicit_refs --base http://127.0.0.1:8010
```

One source at a time, speed 1.0, on an idle machine. Parallel runs or other
speeds make every latency figure invalid.

## Measured — Apple M1, 8 cores, 16 GB (mlx-whisper, metal, float16)

`large-v3-turbo`. Six runs on 2026-12-12, machine idle on AC power, load
average 1.35–2.83 throughout. Full tables in
`python-sidecar/eval/RESULTS-ss080-latency.md`.

| | anchor window (420 s) | Christmas Service (600 s) | Monday Bible Study (600 s) |
|---|---|---|---|
| spoken → card median | 7.6 s | **4.08 s** | 5.50 s |
| spoken → card p95 | 7.74 s | 6.52 s | 8.94 s |
| speech end → final p50 | 1.74 s | 1.82 s | 1.70 s |
| speech end → final p95 | 2.27 s | 3.35 s | 2.70 s |
| final inference p50 | 1409 ms | 1407 ms | 1370 ms |
| RTF per chunk p50 | 0.236 | 0.247 | 0.228 |
| references expected | 3 | 19 | 11 |
| reference recall | 100 % | 78.9 % | 63.6 % |
| reference precision | 100 % | 88.2 % | 70.0 % |

The anchor column is the interims-off arm; the other two ran with interims on
`main`, which is what the installed default was at the time.

**An M1 keeps up with a speaker about four times over.** One chunk of audio
costs roughly a quarter of its own duration to transcribe, so there is real
headroom — and the interim pass was spending most of it (below).

**Card latency is dominated by waiting for the chunk, not by inference.** Of a
4–7.6 s spoken→card median, about 1.4 s is the final inference itself. The rest
is the chunk boundary: a final lands only when the speaker pauses or the 6 s
ceiling is hit, and on these clips 54 of 75, 69 of 122 and 97 of 105 chunks
ran to the ceiling. This is why SS-082 put Stage 0 on the interim passes
instead of cutting chunks more aggressively.

### What the interim pass costs

Same 420 s window, same chunking (75 chunks, ceiling 54 / pause 21, identical
across all three — the control that makes this a clean comparison):

| interim mode | inference RTF | interim share | speech end → final p50 / p95 | WER |
|---|---|---|---|---|
| `main` | 0.869 | 70.2 % | 1.801 / 3.037 s | 0.0421 |
| `tiny.en` | 0.501 | 49.2 % | 1.731 / 2.289 s | 0.0392 |
| `off` | **0.256** | 0 % | 1.737 / **2.268** s | 0.0402 |

Re-running the main model for interim text is **61–72 % of all inference** on
every set, and buys nothing an operator can see: spoken→card is flat (7.59 →
7.60 s) and the p95 tail gets *better* with interims off, because finals stop
queueing behind them. `tiny.en` keeps the live word feed — first words on
screen at 1.58 s instead of 2.77 s — for a third of the cost, and scored best
of the three on this window.

Hence the SS-082 default: **`tiny.en` where a GPU carries the inference**.

## Measured — Ryzen 9 6900HS, CPU only (faster-whisper, cpu/int8)

`large-v3-turbo`, no CUDA. Measured separately, on Windows, not with the full
harness:

| | value |
|---|---|
| inference RTF | **~1.0** |
| speech end → final | **7–9 s** |
| interim passes | barely run at all |
| references caught, interims `off` | 3 of 3 |
| references caught, interims `main` | 2 of 3 |

**A CPU-only machine does not keep up with a speaker.** At an RTF near 1.0 the
transcriber spends a second of compute per second of audio, so work queues and
finals land 7–9 s after the speech they cover — four to five times the Mac. The
interim pass has no headroom to run in, and what little it does run is taken
straight out of the finals' budget, which is how turning it off *gained* a
reference.

Hence the other half of the SS-082 default: **`off` on CPU-only**, plus
`latency_warning` in `/api/engine/status`, which tells the operator in words
that the model is not keeping up and names a smaller one.

The Windows figures are a single report rather than a harness run, and the
reference count behind the 3/3 is tiny. Treat the RTF and the finals delay as
the findings; the detection counts are an indication.

## The budget, and how far off it is

The original target was **end-to-end < 2000 ms**, and the alert threshold in
SS-015 is set from it. Transcription meets it on an accelerated machine:
speech-end→final p50 is 1.70–1.82 s.

Spoken→card does not. It is 4.1–7.6 s on the Mac and has never been measured
on CPU. The gap is structural — it is the wait for a chunk boundary — so the
budget should be read as two numbers, not one:

| | target | M1 / metal | Ryzen 9 / CPU |
|---|---|---|---|
| speech end → final text | < 2000 ms | 1.7–1.8 s ✅ | 7–9 s ❌ |
| spoken reference → card | < 3000 ms (SS-082) | 4.1–7.6 s ❌ | unmeasured |

## Hardware

- **Minimum:** 4-core CPU, 8 GB RAM, and a GPU. Without one, expect finals
  several seconds late and set the Whisper model to `base` or smaller.
- **Recommended:** Apple Silicon (M1 or better) with `mlx-whisper` installed,
  or an NVIDIA GPU with 6 GB or more. `large-v3-turbo` at roughly 0.25 RTF.

Note that `mlx-whisper` is **not** in `requirements.txt`, so a Mac dev setup
runs `faster-whisper` on CPU — none of the Mac figures above apply until it is
installed by hand.

## Known costs not in these numbers

- **Stage 3 (LLM) and Stage 4 (embeddings) are not measured here** and do not
  run in a live service. Stage 4's recorded figures were taken on
  `MockEmbedder`, since `sentence-transformers` is commented out in
  `requirements.txt`.
- **WER on the Christmas and Monday clips is agreement with YouTube's own ASR,
  not accuracy.** Real accuracy needs hand-corrected `reference.txt` files.
- **Every run is one sample.** Run-to-run noise is about ±0.01–0.02 WER, ±0.3 s
  word delay and ±15 points of reference recall. A smaller change than that is
  not a result.
