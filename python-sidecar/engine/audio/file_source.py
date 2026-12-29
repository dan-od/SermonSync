"""File / URL audio source for the live-feed test harness (SS-072).

Feeds recorded audio into `CaptureManager.process_frame` — the same entry
point the PortAudio callback uses — paced to the wall clock, so VAD, worship
detection, pre-roll, Whisper, sentence assembly and the matcher all run exactly
as they do on a live microphone.

* Local paths are decoded directly. URLs are resolved with yt-dlp (bestaudio)
  and cached in `python-sidecar/eval_cache/<id>/` together with the video's
  English captions (human-made preferred, auto-generated as a fallback; which
  one was used is recorded in `meta.json`).
* Audio is decoded with ffmpeg to mono float32 at 48 kHz (channels averaged) — a typical device
  rate, so the resampling step runs just as it would on a real mic — and
  delivered as 20 ms frames.
* `speed` 1.0 is real time. Faster speeds are for quick regression runs only:
  the transcriber's pause detection and stale-buffer timers run on the wall
  clock, so both segmentation and latency differ from a live service.

yt-dlp is a dev dependency (requirements-dev.txt), imported only for URLs.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

logger = logging.getLogger("sermonsync.audio.file_source")

SIDECAR_DIR = Path(__file__).resolve().parents[2]
# Overridable so several checkouts (fix-branch worktrees) share one cache.
CACHE_DIR = Path(os.environ.get("SERMONSYNC_EVAL_CACHE", SIDECAR_DIR / "eval_cache"))
SAMPLE_RATE = 48000
FRAME_SECONDS = 0.02

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None


def is_url(source: str) -> bool:
    return bool(re.match(r"^https?://", source.strip(), re.IGNORECASE))


def slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].strip("-") or "source"


@dataclass
class PreparedSource:
    """A decodable audio file plus whatever reference captions came with it."""

    source: str
    source_id: str
    title: str
    audio_path: str
    captions_path: str | None = None
    # "uploaded" (an uploaded English track that is not a copy of the auto
    # captions) | "auto" | "file" (a .vtt next to a local file) | None
    captions_kind: str | None = None
    captions_lang: str | None = None
    url: str | None = None
    channel: str | None = None
    media_duration: float | None = None
    # 1 - WER between an uploaded English track and the auto captions; near 1
    # means the "manual" track is a copy of YouTube's ASR.
    uploaded_vs_auto_agreement: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def probe_duration(path: str | Path) -> float | None:
    if shutil.which("ffprobe") is None:
        return None
    try:
        out = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
        return round(float(out), 3)
    except (subprocess.SubprocessError, ValueError):
        return None


def prepare_source(source: str, cache_dir: Path = CACHE_DIR) -> PreparedSource:
    """Resolve `source` (local path or URL) to a local audio file + captions."""
    if is_url(source):
        return _prepare_url(source.strip(), Path(cache_dir))
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"no such audio file: {path}")
    captions = path.with_suffix(".vtt")
    return PreparedSource(
        source=str(path),
        source_id=slugify(path.stem),
        title=path.stem,
        audio_path=str(path),
        captions_path=str(captions) if captions.is_file() else None,
        captions_kind="file" if captions.is_file() else None,
        media_duration=probe_duration(path),
    )


def _english_key(tracks: dict, preferred: tuple[str, ...]) -> str | None:
    for key in preferred:
        if key in tracks:
            return key
    for key in tracks:
        if key == "en" or key.startswith("en-"):
            return key
    return None


def _captions_kind_from_name(name: str) -> str | None:
    """The track kind a cached caption filename encodes, or None."""
    for kind in ("uploaded", "auto", "file"):
        if name.startswith(f"captions_{kind}"):
            return kind
    return None


def _rebase_cached_entry(cached: PreparedSource, meta_path: Path) -> PreparedSource | None:
    """`cached` with its file paths resolved against the entry's own directory.

    `meta.json` records absolute paths, so moving the checkout — this one went
    from ~/Documents/Codes to ~/Codes — invalidated every entry written before
    the move. Seven of ten were stale, including both dense-reference sets, and
    the only symptom was the extractor error from the network attempt that
    followed: a baseline measured from a URL looked like a YouTube bot-check
    rather than a path that no longer exists.

    Files always sit beside their own meta.json, so the directory is the
    reliable part and the stored absolute path is not. Returns None when the
    entry really has no audio.
    """
    audio = Path(cached.audio_path)
    if not audio.is_file():
        beside = meta_path.parent / audio.name
        # Written by an older version, or renamed: take whatever audio is there.
        if not beside.is_file():
            beside = next(iter(sorted(meta_path.parent.glob("audio.*"))), None)
        audio = beside
        if audio is None:
            return None
    rebased = replace(cached, audio_path=str(audio))

    if not cached.captions_path:
        return rebased
    captions = Path(cached.captions_path)
    if captions.is_file():
        return rebased
    beside = meta_path.parent / captions.name
    if beside.is_file():
        return replace(rebased, captions_path=str(beside))

    # The named track is not on disk at all — the Christmas Service entry names
    # an uploaded track that was never saved. Another track may still be there,
    # but substituting it silently would change what a WER figure means, since
    # agreement with an uploaded track and agreement with YouTube's own ASR are
    # different measurements. Take it only with its own kind, read from the
    # filename, so the scorer reports what it actually compared against.
    other = next(iter(sorted(meta_path.parent.glob("captions_*.vtt"))), None)
    if other is None:
        logger.warning(
            "cached entry %s names captions that are not on disk (%s); replaying without them",
            meta_path.parent.name, captions.name,
        )
        return replace(rebased, captions_path=None, captions_kind=None, captions_lang=None)
    kind = _captions_kind_from_name(other.name)
    logger.warning(
        "cached entry %s names a %s caption track that is not on disk (%s); "
        "using the %s track instead",
        meta_path.parent.name, cached.captions_kind, captions.name, kind,
    )
    return replace(rebased, captions_path=str(other), captions_kind=kind, captions_lang=None)


def _cached_by_url(url: str, cache_dir: Path) -> PreparedSource | None:
    """A previously prepared source for this URL, found without the network.

    SS-079: the cache below is only consulted *after* `extract_info`, because
    the cache key is built from the metadata that call returns. So when the
    host stops serving metadata — YouTube now answers "Sign in to confirm
    you're not a bot" for datacentre and plain `yt-dlp` requests — a clip
    whose audio and captions are already on disk cannot be replayed at all,
    and every recorded baseline measured from a URL becomes unreproducible.
    Scanning the cache's own `meta.json` files recovers the entry by URL
    without asking the extractor anything. Used only as a fallback, so the
    normal path still refreshes metadata.
    """
    if not cache_dir.is_dir():
        return None
    for meta_path in sorted(cache_dir.glob("*/meta.json")):
        try:
            cached = PreparedSource(**json.loads(meta_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        if cached.url != url and cached.source != url:
            continue
        rebased = _rebase_cached_entry(cached, meta_path)
        if rebased is not None:
            return rebased
    return None


def _prepare_url(url: str, cache_dir: Path) -> PreparedSource:
    import yt_dlp

    base_opts = {"quiet": True, "no_warnings": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL({**base_opts, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        cached = _cached_by_url(url, Path(cache_dir))
        if cached is None:
            raise
        logger.warning(
            "could not reach %s (%s); replaying the cached copy at %s",
            url, exc, cached.audio_path,
        )
        return cached
    source_id = slugify(f"{info.get('extractor_key', 'url')}-{info['id']}")
    target = cache_dir / source_id
    target.mkdir(parents=True, exist_ok=True)
    meta_path = target / "meta.json"

    if meta_path.is_file():
        cached = PreparedSource(**json.loads(meta_path.read_text(encoding="utf-8")))
        rebased = _rebase_cached_entry(cached, meta_path)
        if rebased is not None:
            return rebased

    audio = next(iter(sorted(target.glob("audio.*"))), None)
    if audio is None:
        logger.info("downloading audio for %s", url)
        with yt_dlp.YoutubeDL(
            {
                **base_opts,
                "format": "bestaudio/best",
                "outtmpl": str(target / "audio.%(ext)s"),
            }
        ) as ydl:
            ydl.download([url])
        audio = next(iter(sorted(target.glob("audio.*"))), None)
        if audio is None:
            raise RuntimeError(f"yt-dlp produced no audio for {url}")

    # Captions: a human-made English track is a real reference; auto captions
    # are YouTube's own ASR output, so the scorer labels them differently.
    # Many channels upload a copy of the auto captions as a "manual" track, so
    # an uploaded track only counts as human when it differs from them.
    for old in target.glob("captions*"):
        old.unlink()
    human = _english_key(info.get("subtitles") or {}, ("en", "en-US", "en-GB"))
    auto = _english_key(info.get("automatic_captions") or {}, ("en-orig", "en"))
    auto_path = _fetch_captions(url, target, auto, automatic=True) if auto else None
    human_path = _fetch_captions(url, target, human, automatic=False) if human else None
    kind, lang, captions_path, check = None, None, None, None
    if human_path is not None:
        check = _caption_agreement(human_path, auto_path) if auto_path else None
        if check is not None and check >= COPIED_CAPTIONS_AGREEMENT:
            logger.info("uploaded captions for %s match the auto captions (%.2f)", url, check)
        else:
            # Distinct from the auto captions, but that alone does not prove
            # a person wrote it (it may be another ASR). The scorer treats it
            # as human only when the source is marked captions_human.
            kind, lang, captions_path = "uploaded", human, str(human_path)
    if captions_path is None and auto_path is not None:
        kind, lang, captions_path = "auto", auto, str(auto_path)

    prepared = PreparedSource(
        source=url,
        source_id=source_id,
        title=info.get("title") or source_id,
        audio_path=str(audio),
        captions_path=captions_path,
        captions_kind=kind,
        captions_lang=lang,
        url=info.get("webpage_url") or url,
        channel=info.get("channel") or info.get("uploader"),
        media_duration=info.get("duration") or probe_duration(audio),
        uploaded_vs_auto_agreement=check,
    )
    meta_path.write_text(json.dumps(prepared.to_dict(), indent=2), encoding="utf-8")
    return prepared


COPIED_CAPTIONS_AGREEMENT = 0.9


def _fetch_captions(url: str, target: Path, lang: str, automatic: bool) -> Path | None:
    import yt_dlp

    stem = target / ("captions_auto" if automatic else "captions_uploaded")
    with yt_dlp.YoutubeDL(
        {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "writesubtitles": not automatic,
            "writeautomaticsub": automatic,
            "subtitleslangs": [lang],
            "subtitlesformat": "vtt",
            "outtmpl": {"default": str(stem), "subtitle": str(stem)},
        }
    ) as ydl:
        ydl.download([url])
    return next(iter(sorted(target.glob(f"{stem.name}*.vtt"))), None)


def _caption_agreement(uploaded: Path, auto: Path) -> float | None:
    """1 - WER of the uploaded track against the auto captions (dev deps)."""
    try:
        import jiwer

        from ..eval.captions import parse_vtt
        from ..eval.scoring import normalize
    except ImportError:
        return None
    a = normalize(" ".join(w.text for w in parse_vtt(uploaded).words))
    b = normalize(" ".join(w.text for w in parse_vtt(auto).words))
    if not a or not b:
        return None
    return round(max(0.0, 1.0 - jiwer.wer(b, a)), 3)


def decode_command(
    path: str,
    start: float = 0.0,
    duration: float | None = None,
    sample_rate: int = SAMPLE_RATE,
) -> list[str]:
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    # Two channels, averaged to mono in Python the way capture averages a
    # stereo mic. ffmpeg's own "-ac 1" downmix adds +3 dB, which would skew
    # the energy thresholds in VAD and worship detection.
    cmd += ["-vn", "-ac", "2", "-ar", str(sample_rate), "-f", "f32le", "-"]
    return cmd


class FileAudioSource:
    """Streams a decoded file into `process_frame(samples, sample_rate)`.

    Runs on its own thread, like the PortAudio callback. `position` is the
    source time (seconds into the original media) of the start of the frame
    being processed — equivalently, the end of the audio already heard.

    `seek(position)` jumps while running: the thread stops feeding at the next
    frame boundary, calls `on_seek(old, new)` (blocking — the caller flushes
    pipeline state while no audio flows), then decodes from the new point.
    With a `duration`, the window's absolute end stays fixed.
    """

    def __init__(
        self,
        audio_path: str,
        process_frame,
        start: float = 0.0,
        duration: float | None = None,
        speed: float = 1.0,
        sample_rate: int = SAMPLE_RATE,
        frame_seconds: float = FRAME_SECONDS,
        monitor: bool = False,
        on_finish=None,
        on_seek=None,
    ) -> None:
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.audio_path = audio_path
        self.process_frame = process_frame
        self.start = max(0.0, float(start))
        self.duration = duration
        self.speed = float(speed)
        self.sample_rate = sample_rate
        self.frame_samples = round(sample_rate * frame_seconds)
        self.frame_seconds = self.frame_samples / sample_rate
        # Play the audio out loud (real time only), to hear what the pipeline hears.
        self.monitor = monitor and self.speed == 1.0
        self.on_finish = on_finish
        self.on_seek = on_seek
        # Absolute end of the requested window (None = to the end of the media).
        self.end = self.start + duration if duration is not None else None
        # The current stretch since the start or the last seek.
        self._seg_start = self.start
        self._seg_frames = 0
        self._seek_to: float | None = None
        self.seeks = 0
        # Every frame fed, across seeks.
        self.frames_processed = 0
        self.late_frames = 0
        self.max_lag_seconds = 0.0
        self.finish_reason: str | None = None
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None

    @property
    def position(self) -> float:
        return self._seg_start + self._seg_frames * self.frame_seconds

    def seek(self, position: float) -> None:
        """Jump to `position` (source seconds) at the next frame boundary."""
        self._seek_to = max(0.0, float(position))

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start_thread(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="file-audio-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def frames(self, start: float | None = None):
        """Yield decoded float32 frames shaped (frame_samples, 1), like PortAudio."""
        if np is None:  # pragma: no cover
            raise RuntimeError("numpy required")
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg not found on PATH")
        frame_bytes = self.frame_samples * 4 * 2
        start = self.start if start is None else start
        duration = None if self.end is None else self.end - start
        if duration is not None and duration <= 0:
            return
        self._proc = subprocess.Popen(
            decode_command(self.audio_path, start, duration, self.sample_rate),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout = self._proc.stdout
        try:
            while True:
                data = stdout.read(frame_bytes)
                if not data:
                    break
                if len(data) < frame_bytes:
                    data = data + b"\x00" * (frame_bytes - len(data))
                stereo = np.frombuffer(data, dtype="<f4").reshape(-1, 2)
                yield stereo.mean(axis=1, dtype="float32").reshape(-1, 1)
        finally:
            self._close_proc()

    def _close_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
        stderr = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
        proc.wait()
        if proc.returncode not in (0, -9) and stderr and self.error is None:
            self.error = stderr.splitlines()[-1]

    def _open_monitor(self):
        if not self.monitor:
            return None
        try:
            import sounddevice as sd

            stream = sd.OutputStream(
                samplerate=self.sample_rate, channels=1, dtype="float32", latency="high"
            )
            stream.start()
            return stream
        except Exception as exc:  # no output device, PortAudio missing, …
            logger.warning("test feed: audio monitor unavailable (%s)", exc)
            return None

    def _run(self) -> None:
        reason = "ended"
        out = self._open_monitor()
        try:
            while True:
                frames = self.frames(self._seg_start)
                t0 = time.perf_counter()
                try:
                    for index, frame in enumerate(frames):
                        if self._stop.is_set():
                            reason = "stopped"
                            break
                        if self._seek_to is not None:
                            break
                        due = t0 + index * self.frame_seconds / self.speed
                        lag = time.perf_counter() - due
                        if lag < 0:
                            time.sleep(-lag)
                        elif lag > self.frame_seconds:
                            self.late_frames += 1
                            self.max_lag_seconds = max(self.max_lag_seconds, lag)
                        self.process_frame(frame, self.sample_rate)
                        self.frames_processed += 1
                        self._seg_frames += 1
                        if out is not None:
                            try:
                                out.write(frame)
                            except Exception:  # pragma: no cover
                                out = None
                finally:
                    frames.close()
                target, self._seek_to = self._seek_to, None
                if target is None or reason == "stopped" or self._stop.is_set():
                    if self._stop.is_set():
                        reason = "stopped"
                    break
                old = self.position
                self._seg_start, self._seg_frames = target, 0
                self.seeks += 1
                if self.on_seek is not None:
                    self.on_seek(old, target)
        except Exception as exc:
            logger.exception("test feed source failed")
            self.error = str(exc)
            reason = "error"
        finally:
            if out is not None:
                try:
                    out.stop()
                    out.close()
                except Exception:  # pragma: no cover
                    pass
            if self.error and reason == "ended":
                reason = "error"
            self.finish_reason = reason
            if self.on_finish is not None:
                try:
                    self.on_finish(reason)
                except Exception:  # pragma: no cover
                    logger.exception("test feed on_finish failed")
