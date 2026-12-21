# SS-084 — the chunk seam

Measured 2026-12-16 on the machine SS-083 used: M-series Mac, mlx-whisper on
Metal, `large-v3-turbo`, float16, interims `tiny.en`. One sidecar on port 8010
with a scratch `SERMONSYNC_DATA_DIR`, every run at speed 1.0, one at a time,
the whole thing under `caffeinate -dimsu` with a load gate under 3.00. Scored
on the frozen fixtures in `eval/references/`, so "spoken at" is the end of the
caption line the reference was read in (SS-083).

All runs are on the SS-084 parser fix, which is therefore not the variable.
VAD sensitivity is the shipped 0.50 in every run.

## 1. Chunk overlap, on against off

`--set streaming.chunk_overlap_seconds=`, 0.0 against 0.75.

| clip | refs | arm | recall | precision | wrong verses | spoken→card |
| --- | --- | --- | --- | --- | --- | --- |
| anchor (`nx0SdPXHS8U` 121.08 +420) | 3 | off | 100.0 % | 100.0 % | 0 | 6.38 s |
| | | on | 100.0 % | 100.0 % | 0 | 5.98 s |
| Christmas (`i9jrxRIAq1Q` 1590 +600) | 19 | off | 78.9 % | 93.8 % | 1 | 4.36 s |
| | | on | 89.5 % | 100.0 % | 0 | 3.83 s |
| Christmas, replicate | 19 | off | 78.9 % | 88.2 % | 2 | 2.50 s |
| | | on | 89.5 % | 100.0 % | 0 | 3.85 s |
| Monday (`X-iW1iAhJJI` 3900 +600) | 11 | off | 36.4 % | 57.1 % | 3 | 4.37 s |
| | | on | 63.6 % | 87.5 % | 1 | 3.26 s |
| Monday, replicate | 11 | off | 36.4 % | 66.7 % | 2 | 4.39 s |
| | | on | 45.5 % | 62.5 % | 3 | 5.46 s |

Over the two clips run twice: **38/60 references found with the overlap off,
46/60 with it on**, and wrong verses 8 against 4. Recall was higher with it on
in all five pairs and lower in none. Christmas repeated exactly on both arms
(78.9 / 78.9 and 89.5 / 89.5), which is what makes a 10-point gap worth
believing inside a ±15-point noise band; Monday did not (63.6 then 45.5).

Latency is a wash: medians 4.36 / 2.50 / 4.37 / 4.39 off against
3.83 / 3.85 / 3.26 / 5.46 on.

It is close to free here. Inference wall time barely moved for 13–16 % more
audio, because per-call overhead dominates at this chunk size:

| run | chunks | audio | inference | RTF |
| --- | --- | --- | --- | --- |
| Christmas off | 120 | 572.6 s | 174.6 s | 0.30 |
| Christmas on | 122 | 663.2 s | 175.7 s | 0.26 |
| Monday off | 105 | 614.2 s | 155.0 s | 0.25 |
| Monday on | 105 | 692.2 s | 150.8 s | 0.22 |

**Shipped on, at 0.75 s.** Not measured on the faster-whisper CPU int8
fallback, where per-call overhead may not dominate; `SERMONSYNC_CHUNK_OVERLAP=0`
turns it off there.

## 2. What the anchor run says about the parser fix

Nothing — check it with the unit tests instead. The seam recurred in both
anchor runs ("...the mysteries of the kingdom Matthew" | "13 and verse 11"),
but this time the ASR kept the "13", so the rolling window resolved
Matthew 13:11 with or without the fix. The run it was found in
(`20261213-201858_ss083-vad050`) is the only recorded instance of the "13"
being dropped.

## 3. Still not measured

- The CPU int8 fallback, for the overlap's cost.
- Anything under `npm run tauri dev`, or on Windows.
- Monday's recall is poor on both arms (36–64 %). The misses are a run of
  Joshua 5:7–10 read as bare verse numbers, which is a different problem from
  the seam.
