"""Test-feed controller for the live-feed harness (SS-072).

Owns one evaluation run at a time: resolves the source, stops the microphone,
resets per-stream state, starts the transcriber if needed, wires the run
recorder into the eval tap and WS hub, streams the file through the capture
pipeline, then drains the tail of the pipeline and (when the dev scoring
dependencies are installed) writes the run's report.

Dev-only: the HTTP routes that drive it are mounted only when
SERMONSYNC_DEV_FEED=1 (see api/test_feed.py).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from ws_hub import manager

from ..audio import file_source as fs
from . import tap
from .recorder import RunRecorder

logger = logging.getLogger("sermonsync.eval.feed")

RUNS_DIR = Path(os.environ.get("SERMONSYNC_EVAL_RUNS", fs.SIDECAR_DIR / "eval_runs"))
ENV_FLAG = "SERMONSYNC_DEV_FEED"
# Longest we wait after the audio ends for the last chunk, its inference and
# the matcher to finish, so trailing suggestions land in the run.
DRAIN_TIMEOUT_SECONDS = 20.0
# Longest a seek may take to land (the audio thread stops at the next 20 ms
# frame, then the loop flushes the pipeline).
SEEK_TIMEOUT_SECONDS = 10.0


def dev_feed_enabled() -> bool:
    return os.environ.get(ENV_FLAG) == "1"


class FeedBusyError(RuntimeError):
    pass


class FeedNotRunningError(RuntimeError):
    pass


def reset_stream_state() -> None:
    """Forget everything the pipeline holds about the audio so far: buffered
    speech, the sentence being assembled, the Stage 0 rolling window, VAD /
    worship history and pre-roll. Used at the start of a feed and on a seek,
    so text from before a jump can't glue onto text after it."""
    from ..audio import vad, worship_detector
    from ..audio.capture import capture_manager
    from ..context_detector import get_detector as get_context_detector
    from ..matching.orchestrator import get_orchestrator
    from ..transcription.buffer import transcript_buffer
    from ..transcription.streaming import streaming_transcriber

    vad.get_detector().reset()
    worship_detector.get_detector().reset()
    transcript_buffer.reset()
    get_context_detector().reset()
    get_orchestrator().reset_spoken()
    streaming_transcriber.reset()
    capture_manager.reset_frame_state()


def _git_info() -> dict:
    def run(*args: str) -> str | None:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=fs.SIDECAR_DIR,
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None

    return {
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": run("rev-parse", "--short", "HEAD"),
        "dirty": bool(run("status", "--porcelain", "--untracked-files=no")),
    }


def _override_targets() -> dict:
    """Objects whose attributes a run may override (dev sweeps)."""
    from ..audio import vad, worship_detector
    from ..audio.capture import capture_manager
    from ..transcription import whisper_engine
    from ..transcription.streaming import streaming_transcriber

    targets = {
        "capture": capture_manager,
        "streaming": streaming_transcriber,
        "vad": vad.get_detector(),
        "worship": worship_detector.get_detector(),
        "whisper": whisper_engine.get_engine(),
    }
    return targets


def apply_overrides(overrides: dict) -> list[tuple[object, str, object]]:
    """Apply {"target.attr": value}; returns the undo list. Unknown keys raise."""
    targets = _override_targets()
    undo: list[tuple[object, str, object]] = []
    try:
        for key, value in (overrides or {}).items():
            target_name, _, attr = key.partition(".")
            target = targets.get(target_name)
            if target is None or not attr or not hasattr(target, attr):
                raise ValueError(f"unknown override {key!r}")
            undo.append((target, attr, getattr(target, attr)))
            setattr(target, attr, value)
    except Exception:
        restore_overrides(undo)
        raise
    return undo


def apply_sensitivity(sensitivity: float | None) -> list[tuple[object, str, object]]:
    """Put the VAD on the sensitivity an operator's app would be using.

    SS-084: a run has no operator console, and the console is what pushes the
    persisted sensitivity into the sidecar (src/app/useAudioPipeline.ts). A
    run therefore inherited whatever its SERMONSYNC_DATA_DIR held — for a
    scratch directory, nothing at all — so eval numbers were not measured at
    the setting operators get. Default to the shipped one; pass a value to
    reproduce a console that has been tuned away from it.

    Goes through set_sensitivity rather than assigning `threshold`, so the two
    cannot disagree: a run that set the threshold by hand still reported the
    sensitivity it was not using.
    """
    from ..audio import vad

    detector = vad.get_detector()
    target = vad.DEFAULT_SENSITIVITY if sensitivity is None else max(0.0, min(1.0, sensitivity))
    before = getattr(detector, "sensitivity", None)
    if before is None or abs(before - target) < 1e-9:
        return []
    vad.set_sensitivity(target)
    return [(_SensitivityUndo(), "value", before)]


class _SensitivityUndo:
    """restore_overrides setattr target that puts the sensitivity back."""

    def __setattr__(self, _name: str, value: object) -> None:
        from ..audio import vad

        vad.set_sensitivity(float(value))


def restore_overrides(undo: list[tuple[object, str, object]]) -> None:
    for target, attr, value in reversed(undo):
        setattr(target, attr, value)


def _pipeline_config() -> dict:
    from ..audio import vad, worship_detector
    from ..audio.capture import capture_manager
    from ..matching.orchestrator import get_orchestrator
    from ..transcription.streaming import streaming_transcriber

    orchestrator = get_orchestrator()
    detector = vad.get_detector()
    st = streaming_transcriber
    return {
        "vad": {
            "type": type(detector).__name__,
            **{
                k: getattr(detector, k)
                for k in (
                    "threshold",
                    "sensitivity",
                    "hangover_frames",
                    "hangover_ms",
                    "preroll_ms",
                )
                if hasattr(detector, k)
            },
        },
        "capture": {
            k: getattr(capture_manager, k) for k in ("preroll_ms", "resampler")
            if hasattr(capture_manager, k)
        },
        "worship": {
            k: getattr(worship_detector.get_detector(), k)
            for k in ("window_frames", "switch_frames", "flatness_music_max")
        },
        "streaming": {
            k: getattr(st, k)
            for k in (
                "max_chunk_seconds",
                "chunk_overlap_seconds",
                "max_buffer_seconds",
                "min_flush_seconds",
                "silence_flush_seconds",
                "partial_interval",
                "partial_min_seconds",
                "partial_max_seconds",
                "partials_enabled",
                "partial_model",
                "partial_mode",
                "language",
                "prompt_mode",
                "style_prompt",
                "prompt_as_hotwords",
                "hallucination_filter",
            )
            if hasattr(st, k)
        },
        # SS-082: which matching arm the run was, so a measurement of the
        # interim stage can be told apart from one without it afterwards.
        "matching": {
            "spoken_only": orchestrator.spoken_only,
            "interim_stage0": orchestrator.interim_stage0,
        },
    }


class FeedController:
    def __init__(self) -> None:
        self.state = "idle"  # idle | loading | playing | draining | stopped | error
        self.title: str | None = None
        self.error: str | None = None
        self.run_dir: Path | None = None
        self.report_path: str | None = None
        self.request: dict = {}
        self._source: fs.FileAudioSource | None = None
        self._prepared: fs.PreparedSource | None = None
        self._task: asyncio.Task | None = None
        self._end_wall: float | None = None
        self._end_position: float | None = None
        self._recorder: RunRecorder | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._seek_done: asyncio.Event | None = None
        self.last_seek: dict | None = None
        # SS-075: references the matcher suggested during this run, stamped
        # with the source position when they were broadcast (so a little after
        # they were spoken). Kept after the run ends, cleared by the next start.
        self.detected_markers: list[dict] = []
        # describe_source() results by source string (parsing a long VTT and
        # running the reference parser over it takes a moment).
        self._described: dict[str, dict] = {}
        self.warm_matcher = True

    # ------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.state in ("loading", "playing", "draining")

    def position(self) -> float:
        """Source seconds heard so far. After the audio ends it keeps advancing
        with the wall clock, as if silence followed, so events raised while the
        pipeline drains are stamped with honest latencies."""
        if self._source is None:
            return float(self.request.get("start") or 0.0)
        if self._end_wall is not None and self._end_position is not None:
            speed = self._source.speed
            return self._end_position + (time.time() - self._end_wall) * speed
        return self._source.position

    def status(self) -> dict:
        src = self._source
        start = float(self.request.get("start") or 0.0)
        duration = self.request.get("duration")
        return {
            "type": "test_feed",
            "state": self.state,
            "title": self.title,
            "source": self.request.get("source"),
            "position": round(self.position(), 2),
            "start": start,
            "end": start + duration
            if duration
            else (self._prepared.media_duration if self._prepared else None),
            "duration": self._prepared.media_duration if self._prepared else None,
            "seeks": src.seeks if src else 0,
            "last_seek": self.last_seek,
            "speed": self.request.get("speed", 1.0),
            "label": self.request.get("label"),
            "captions": self._prepared.captions_kind if self._prepared else None,
            "run_dir": str(self.run_dir) if self.run_dir else None,
            "report": self.report_path,
            "late_frames": src.late_frames if src else 0,
            "markers": list(self.detected_markers),
            "error": self.error,
        }

    async def _broadcast(self) -> None:
        await manager.broadcast_json(self.status())

    # ------------------------------------------------------------------
    async def start(
        self,
        source: str,
        start: float = 0.0,
        duration: float | None = None,
        speed: float = 1.0,
        monitor: bool = False,
        sample_rate: int = fs.SAMPLE_RATE,
        label: str | None = None,
        overrides: dict | None = None,
        score: bool = True,
        captions_human: bool = False,
        vad_sensitivity: float | None = None,
    ) -> dict:
        if self.active:
            raise FeedBusyError("a test feed is already running")
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.request = {
            "source": source,
            "start": start,
            "duration": duration,
            "speed": speed,
            "monitor": monitor,
            "sample_rate": sample_rate,
            "label": label,
            "overrides": overrides or {},
            "score": score,
            "captions_human": captions_human,
            "vad_sensitivity": vad_sensitivity,
        }
        self.state, self.title, self.error = "loading", None, None
        self.run_dir, self.report_path = None, None
        self._source, self._prepared = None, None
        self._end_wall = self._end_position = None
        self.detected_markers = []
        self._task = asyncio.create_task(self._run())
        await self._broadcast()
        return self.status()

    async def stop(self) -> dict:
        if self._source is not None:
            self._source.stop()
        elif self._task is not None and self.state == "loading":
            self._task.cancel()
        return self.status()

    async def prepare(self, source: str) -> dict:
        """Download/resolve `source` (cached) and describe it for the seek bar:
        duration, title, caption cues and reference markers."""
        from .source_info import describe_source

        key = source.strip()
        if key not in self._described:
            prepared = await asyncio.to_thread(fs.prepare_source, key)
            self._described[key] = await asyncio.to_thread(describe_source, prepared)
        return self._described[key]

    async def seek(self, position: float) -> dict:
        """Jump the running feed to `position` (source seconds)."""
        src = self._source
        if self.state != "playing" or src is None or not src.is_running:
            raise FeedNotRunningError("no test feed is playing")
        position = max(0.0, float(position))
        media = self._prepared.media_duration if self._prepared else None
        if media and position >= media:
            raise ValueError(f"position {position:.1f} s is past the end ({media:.1f} s)")
        if src.end is not None and position >= src.end:
            raise ValueError(f"position {position:.1f} s is past the requested window")
        done = self._seek_done = asyncio.Event()
        src.seek(position)
        try:
            await asyncio.wait_for(done.wait(), SEEK_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            raise RuntimeError("seek did not complete") from exc
        return self.status()

    def _on_seek(self, old: float, new: float) -> None:
        """Audio thread: no frames flow until the loop has flushed the pipeline."""
        if self._loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(self._apply_seek(old, new), self._loop)
        future.result(timeout=SEEK_TIMEOUT_SECONDS)

    async def _apply_seek(self, old: float, new: float) -> None:
        if self._recorder is not None:
            self._recorder.seek(old, new)
        reset_stream_state()
        self.last_seek = {"from": round(old, 2), "to": round(new, 2)}
        if self._seek_done is not None:
            self._seek_done.set()
        await self._broadcast()

    def _on_broadcast(self, payload: dict) -> None:
        """WS hub listener: keep a seek-bar marker for every suggestion."""
        if payload.get("type") != "suggestions" or self.state not in ("playing", "draining"):
            return
        t = round(self.position(), 2)
        for result in payload.get("results") or []:
            self.detected_markers.append(
                {
                    "time": t,
                    "reference": result.get("reference"),
                    "confidence": result.get("confidence"),
                }
            )

    async def wait(self) -> None:
        if self._task is not None:
            await asyncio.shield(self._task)

    # ------------------------------------------------------------------
    async def _prepare_pipeline(self) -> None:
        from ..audio.capture import capture_manager
        from ..matching.orchestrator import get_orchestrator
        from ..transcription.streaming import streaming_transcriber

        # The mic and the file must never feed process_frame at the same time.
        await capture_manager.stop()
        if not streaming_transcriber._running:
            await streaming_transcriber.start()
        # Build the matcher indexes now, as a long-running service already has,
        # so the first spoken reference isn't charged for index construction.
        if self.warm_matcher:
            await asyncio.to_thread(
                get_orchestrator().build_payload, "for God so loved the world", None
            )
        capture_manager.bind_loop(asyncio.get_running_loop())
        reset_stream_state()

    async def _drain(self) -> None:
        """Let the last chunk be cut, transcribed and matched."""
        from ..transcription.streaming import streaming_transcriber

        deadline = time.time() + DRAIN_TIMEOUT_SECONDS
        # The trailing chunk is cut once the pause timer sees no new audio.
        await asyncio.sleep(streaming_transcriber.silence_flush_seconds + 0.5)
        while time.time() < deadline and streaming_transcriber._buffered_seconds() > 0:
            await asyncio.sleep(0.25)
        # Inference and the fire-and-forget matcher tasks finish after the cut.
        await asyncio.sleep(3.0)

    async def _run(self) -> None:
        from ..audio.capture import capture_manager
        from ..transcription import whisper_engine
        from ..transcription.streaming import streaming_transcriber

        req = self.request
        recorder: RunRecorder | None = None
        undo: list = []
        loop = self._loop = asyncio.get_running_loop()
        self.last_seek = None
        finished = asyncio.Event()
        ticker: asyncio.Task | None = None
        try:
            prepared = await asyncio.to_thread(fs.prepare_source, req["source"])
            self._prepared = prepared
            self.title = prepared.title
            await self._broadcast()
            await self._prepare_pipeline()
            undo = apply_sensitivity(req.get("vad_sensitivity"))
            undo += apply_overrides(req["overrides"])

            stamp = time.strftime("%Y%m%d-%H%M%S")
            slug = fs.slugify(req.get("label") or prepared.title, 40)
            self.run_dir = RUNS_DIR / f"{stamp}_{slug}"
            self.run_dir.mkdir(parents=True, exist_ok=True)
            captions_file = None
            if prepared.captions_path:
                captions_file = "captions.vtt"
                shutil.copyfile(prepared.captions_path, self.run_dir / captions_file)

            source = fs.FileAudioSource(
                prepared.audio_path,
                capture_manager.process_frame,
                start=req["start"] or 0.0,
                duration=req["duration"],
                speed=req["speed"],
                monitor=req["monitor"],
                sample_rate=req.get("sample_rate") or fs.SAMPLE_RATE,
                on_finish=lambda reason: loop.call_soon_threadsafe(finished.set),
                on_seek=self._on_seek,
            )
            self._source = source
            recorder = RunRecorder(
                self.run_dir,
                clock=self.position,
                frame_seconds=source.frame_seconds,
                byte_base=streaming_transcriber.fed_bytes,
            )
            self._recorder = recorder
            recorder.open(
                {
                    "request": req,
                    "source": prepared.to_dict(),
                    "captions_file": captions_file,
                    "engine": whisper_engine.engine_status(),
                    "decode_options": getattr(whisper_engine.get_engine(), "decode_options", None),
                    "pipeline": _pipeline_config(),
                    "git": _git_info(),
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
            )
            tap.install(recorder)
            manager.add_listener(recorder.on_broadcast)
            manager.add_listener(self._on_broadcast)

            source.start_thread()
            self.state = "playing"
            await self._broadcast()

            async def tick() -> None:
                while True:
                    await asyncio.sleep(1.0)
                    await self._broadcast()
                    recorder.flush()

            ticker = asyncio.create_task(tick())
            await finished.wait()
            self._end_position = source.position
            self._end_wall = time.time()
            self.state = "draining"
            await self._broadcast()
            await self._drain()
            if source.error:
                self.error = source.error
        except asyncio.CancelledError:
            self.error = "cancelled"
        except Exception as exc:
            logger.exception("test feed failed")
            self.error = str(exc)
        finally:
            if ticker is not None:
                ticker.cancel()
            if self._source is not None:
                self._source.stop()
            manager.remove_listener(self._on_broadcast)
            if recorder is not None:
                manager.remove_listener(recorder.on_broadcast)
                tap.uninstall(recorder)
                src = self._source
                recorder.close(
                    {
                        "finish_reason": src.finish_reason if src else None,
                        "frames": src.frames_processed if src else 0,
                        "end_position": round(self._end_position, 3)
                        if self._end_position is not None
                        else (round(src.position, 3) if src else None),
                        "seeks": src.seeks if src else 0,
                        "late_frames": src.late_frames if src else 0,
                        "max_lag_seconds": round(src.max_lag_seconds, 3) if src else 0,
                        "error": self.error,
                        "counts": recorder.counts,
                        # SS-089: the SS-087 repetition-loop filter keeps its
                        # tallies on the transcriber and nothing recorded them,
                        # so a run could not say afterwards whether the filter
                        # had fired at all — or what its re-decodes cost. These
                        # belong in the run-end summary, not in the run_start
                        # pipeline config, which is written before any audio.
                        "loops": {
                            "detected": getattr(streaming_transcriber, "loops_detected", 0),
                            "recovered": getattr(streaming_transcriber, "loops_recovered", 0),
                        },
                    }
                )
                self._recorder = None
            restore_overrides(undo)
            self.state = "error" if self.error and recorder is None else "stopped"
            await self._broadcast()

        if recorder is not None and req.get("score"):
            await self._score()

    async def _score(self) -> None:
        try:
            from . import scoring
        except ImportError as exc:  # dev scoring deps (jiwer, …) not installed
            logger.info("test feed: skipping scoring (%s)", exc)
            return
        try:
            report = await asyncio.to_thread(scoring.score_run_dir, self.run_dir)
            self.report_path = str(report)
        except Exception:
            logger.exception("test feed: scoring failed")
        await self._broadcast()


test_feed = FeedController()
