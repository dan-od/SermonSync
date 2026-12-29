"""File audio source + test-feed controller (SS-072). No network: a generated WAV."""

from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import time
import wave

import numpy as np
import pytest
from engine.audio import file_source as fs

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _write_wav(path, seconds=1.0, rate=44100, channels=2, freq=440.0):
    t = np.arange(int(seconds * rate)) / rate
    tone = (0.3 * np.sin(2 * np.pi * freq * t)).astype("float32")
    data = np.repeat(tone[:, None], channels, axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((data * 32767).astype("<i2").tobytes())
    return path


def test_prepare_local_file_finds_sidecar_captions(tmp_path):
    wav = _write_wav(tmp_path / "Sunday Sermon.wav")
    (tmp_path / "Sunday Sermon.vtt").write_text(
        "WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n", encoding="utf-8"
    )
    prepared = fs.prepare_source(str(wav))
    assert prepared.title == "Sunday Sermon"
    assert prepared.source_id == "sunday-sermon"
    assert prepared.captions_kind == "file"
    assert prepared.media_duration == pytest.approx(1.0, abs=0.01)


def test_prepare_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        fs.prepare_source(str(tmp_path / "nope.wav"))


def test_streams_48k_mono_20ms_frames(tmp_path):
    wav = _write_wav(tmp_path / "tone.wav", seconds=1.0)
    got = []
    src = fs.FileAudioSource(str(wav), lambda s, r: got.append((s, r)), speed=50.0)
    src.start_thread()
    src.join(10)
    assert src.finish_reason == "ended"
    assert len(got) == 50
    samples, rate = got[0]
    assert rate == 48000
    assert samples.shape == (960, 1)
    assert samples.dtype == np.float32
    peak = float(np.max(np.abs(np.concatenate([s for s, _ in got]))))
    assert peak == pytest.approx(0.3, abs=0.02)  # channels averaged, not summed
    assert src.position == pytest.approx(1.0)


def test_start_duration_and_position(tmp_path):
    wav = _write_wav(tmp_path / "tone.wav", seconds=2.0)
    positions = []
    src = fs.FileAudioSource(str(wav), lambda s, r: None, start=0.5, duration=0.4, speed=50.0)
    src.process_frame = lambda s, r: positions.append(src.position)
    src.start_thread()
    src.join(10)
    assert len(positions) == 20
    assert positions[0] == pytest.approx(0.5)
    assert positions[-1] == pytest.approx(0.88)


def test_realtime_pacing(tmp_path):
    wav = _write_wav(tmp_path / "tone.wav", seconds=0.4)
    src = fs.FileAudioSource(str(wav), lambda s, r: None, speed=1.0)
    t0 = time.perf_counter()
    src.start_thread()
    src.join(10)
    assert time.perf_counter() - t0 >= 0.35


def test_stop_ends_early(tmp_path):
    wav = _write_wav(tmp_path / "tone.wav", seconds=5.0)
    src = fs.FileAudioSource(str(wav), lambda s, r: None, speed=1.0)
    src.start_thread()
    src.stop()
    src.join(5)
    assert src.finish_reason == "stopped"
    assert src.frames_processed < 250


def test_feed_controller_records_a_run(tmp_path, monkeypatch):
    """A generated clip runs through the real capture → transcriber path and
    lands in events.jsonl (mock Whisper, energy VAD, matching off)."""
    from engine.audio import vad
    from engine.audio.capture import capture_manager
    from engine.eval import feed as feed_mod
    from engine.transcription import whisper_engine
    from engine.transcription.streaming import streaming_transcriber

    wav = tmp_path / "clip.wav"
    # Tone bursts separated by silence -> several utterances.
    rate = 48000
    t = np.arange(rate) / rate
    burst = (0.3 * np.sin(2 * np.pi * 300 * t[: rate // 2])).astype("float32")
    silence = np.zeros(rate, dtype="float32")
    audio = np.concatenate([burst, silence, burst, silence])
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((audio * 32767).astype("<i2").tobytes())

    monkeypatch.setattr(feed_mod, "RUNS_DIR", tmp_path / "runs")
    whisper_engine.set_engine(whisper_engine.MockWhisperEngine())
    vad.set_detector(vad.EnergyVAD(sensitivity=0.5))
    monkeypatch.setattr(streaming_transcriber, "matching_enabled", False)
    sink_before = capture_manager.speech_sink
    capture_manager.speech_sink = streaming_transcriber.feed
    controller = feed_mod.FeedController()
    controller.warm_matcher = False
    monkeypatch.setattr(feed_mod, "DRAIN_TIMEOUT_SECONDS", 3.0)

    async def run():
        await controller.start(str(wav), speed=1.0, label="unit clip", score=False)
        await controller.wait()
        await streaming_transcriber.stop()

    try:
        asyncio.run(run())
    finally:
        capture_manager.speech_sink = sink_before
        whisper_engine.set_engine(None)
        vad.set_detector(None)

    assert controller.state == "stopped", controller.error
    events = [
        json.loads(x)
        for x in (controller.run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    kinds = {e["type"] for e in events}
    assert {"run_start", "frame_state", "chunk", "inference", "run_end"} <= kinds
    chunks = [e for e in events if e["type"] == "chunk"]
    # Each chunk maps back onto the source audio it came from.
    assert all(c["intervals"] for c in chunks)
    assert chunks[0]["audio_start"] < 0.6
    meta = json.loads((controller.run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["request"]["label"] == "unit clip"
    assert meta["engine"]["is_mock"] is True


def test_cached_url_replays_when_the_host_refuses_metadata(tmp_path, monkeypatch, caplog):
    """SS-079: a cached clip stays replayable after the source goes away.

    The cache key is built from `extract_info`, so the cache used to be
    unreachable whenever that call failed — which is what YouTube's bot check
    does now, and it made every baseline measured from a URL unreproducible.
    """
    url = "https://www.youtube.com/watch?v=abc123"
    entry = tmp_path / "youtube-abc123"
    entry.mkdir()
    audio = _write_wav(entry / "audio.wav", seconds=0.2)
    prepared = fs.PreparedSource(
        source=url,
        source_id="youtube-abc123",
        title="cached sermon",
        audio_path=str(audio),
        captions_path=None,
        captions_kind="auto",
        url=url,
    )
    (entry / "meta.json").write_text(json.dumps(prepared.to_dict()), encoding="utf-8")

    class _Refuses:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, *a, **kw):
            raise RuntimeError("Sign in to confirm you're not a bot")

    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _Refuses)

    got = fs.prepare_source(url, cache_dir=tmp_path)
    assert got.source_id == "youtube-abc123"
    assert got.audio_path == str(audio)
    assert "replaying the cached copy" in caplog.text


def test_unreachable_url_with_no_cache_still_raises(tmp_path, monkeypatch):
    """The fallback must not turn a genuine fetch failure into a silent pass."""

    class _Refuses:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, *a, **kw):
            raise RuntimeError("no such video")

    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _Refuses)

    with pytest.raises(RuntimeError, match="no such video"):
        fs.prepare_source("https://www.youtube.com/watch?v=gone", cache_dir=tmp_path)


def test_cached_entry_survives_a_moved_checkout(tmp_path):
    """A cache written before the repo moved still replays.

    meta.json records an absolute audio_path. When the checkout moved from
    ~/Documents/Codes to ~/Codes, seven of ten cached entries pointed at a
    directory that no longer existed — including both dense-reference sets.
    The offline fallback then found nothing and re-raised the extractor's
    error, so a stale path presented as a YouTube bot-check.
    """
    from engine.audio.file_source import _cached_by_url

    entry = tmp_path / "youtube-abc123"
    entry.mkdir()
    audio = entry / "audio.webm"
    audio.write_bytes(b"not really audio")
    (entry / "meta.json").write_text(json.dumps({
        "source": "https://www.youtube.com/watch?v=abc123",
        "url": "https://www.youtube.com/watch?v=abc123",
        # The path as an older machine layout recorded it.
        "audio_path": (
            "/Users/someone/Documents/Codes/SermonSync"
            "/python-sidecar/eval_cache/youtube-abc123/audio.webm"
        ),
        "title": "Moved checkout",
        "source_id": "youtube-abc123",
        "media_duration": 123.0,
    }), encoding="utf-8")

    found = _cached_by_url("https://www.youtube.com/watch?v=abc123", tmp_path)

    assert found is not None, "a cached entry must survive the checkout moving"
    assert pathlib.Path(found.audio_path) == audio
    assert pathlib.Path(found.audio_path).is_file()


def test_cached_entry_without_audio_is_not_claimed(tmp_path):
    """An entry whose audio is genuinely gone still reports nothing.

    The rebase must not turn a missing file into a path that only looks real,
    or the caller would try to replay a clip that is not there.
    """
    from engine.audio.file_source import _cached_by_url

    entry = tmp_path / "youtube-def456"
    entry.mkdir()
    (entry / "meta.json").write_text(json.dumps({
        "source": "https://www.youtube.com/watch?v=def456",
        "url": "https://www.youtube.com/watch?v=def456",
        "audio_path": "/gone/audio.webm",
        "title": "No audio",
        "source_id": "youtube-def456",
        "media_duration": 1.0,
    }), encoding="utf-8")

    assert _cached_by_url("https://www.youtube.com/watch?v=def456", tmp_path) is None


def test_missing_caption_track_is_not_silently_swapped(tmp_path):
    """A substituted caption track carries its own kind, not the named one.

    The Christmas Service entry names an uploaded track that was never saved;
    only the auto track is on disk. Agreement with an uploaded track and
    agreement with YouTube's own ASR are different measurements, so the
    substitute has to be labelled for what it is or a WER figure silently
    changes meaning.
    """
    from engine.audio.file_source import _cached_by_url

    entry = tmp_path / "youtube-ghi789"
    entry.mkdir()
    (entry / "audio.webm").write_bytes(b"audio")
    (entry / "captions_auto.en-orig.vtt").write_text("WEBVTT\n", encoding="utf-8")
    (entry / "meta.json").write_text(json.dumps({
        "source": "https://www.youtube.com/watch?v=ghi789",
        "url": "https://www.youtube.com/watch?v=ghi789",
        "audio_path": str(entry / "audio.webm"),
        "captions_path": "/gone/captions_uploaded.en-XYZ.vtt",
        "captions_kind": "uploaded",
        "captions_lang": "en-XYZ",
        "title": "Swapped captions",
        "source_id": "youtube-ghi789",
    }), encoding="utf-8")

    found = _cached_by_url("https://www.youtube.com/watch?v=ghi789", tmp_path)

    assert found is not None
    assert pathlib.Path(found.captions_path).name == "captions_auto.en-orig.vtt"
    assert found.captions_kind == "auto", "the substitute must not inherit 'uploaded'"


def test_entry_with_no_captions_on_disk_replays_without_them(tmp_path):
    """Audio still replays when the named captions are gone entirely."""
    from engine.audio.file_source import _cached_by_url

    entry = tmp_path / "youtube-jkl012"
    entry.mkdir()
    (entry / "audio.webm").write_bytes(b"audio")
    (entry / "meta.json").write_text(json.dumps({
        "source": "https://www.youtube.com/watch?v=jkl012",
        "url": "https://www.youtube.com/watch?v=jkl012",
        "audio_path": str(entry / "audio.webm"),
        "captions_path": "/gone/captions_auto.en-orig.vtt",
        "captions_kind": "auto",
        "title": "No captions",
        "source_id": "youtube-jkl012",
    }), encoding="utf-8")

    found = _cached_by_url("https://www.youtube.com/watch?v=jkl012", tmp_path)

    assert found is not None
    assert found.captions_path is None
    assert found.captions_kind is None
