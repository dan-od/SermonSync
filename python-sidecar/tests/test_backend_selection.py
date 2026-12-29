"""Measured backend selection and its fallbacks (SS-090).

The fallback paths matter more than the happy one: they are what protects a
live service when a Vulkan driver turns out to be broken, and they are the ones
that cannot be exercised by looking at a machine that works.
"""

from __future__ import annotations

import subprocess
import zlib

import pytest
from engine.transcription import backend_probe, whisper_engine
from engine.transcription import whispercpp_server as wcpp
from engine.transcription.vulkan_probe import VulkanDevice, pick_device


def _device(name="GPU", device_type="integrated", index=0, device_id=1) -> VulkanDevice:
    return VulkanDevice(
        index=index,
        name=name,
        device_type=device_type,
        vendor_id=0x1002,
        device_id=device_id,
        api_version=4211003,
        driver_version=1,
    )


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """Keep every test off the real settings store, the real GPU and the real env."""
    table: dict = {}

    class _Store:
        def get_setting(self, key, default=None):
            return table.get(key, default)

        def set_setting(self, key, value):
            table[key] = value

    monkeypatch.setattr(backend_probe, "_store", lambda: _Store())
    monkeypatch.delenv(backend_probe.FORCE_ENV, raising=False)
    monkeypatch.setattr(backend_probe, "whispercpp_available", lambda: True)
    monkeypatch.setattr(backend_probe.sys, "platform", "win32")
    return table


# ---------------------------------------------------------------------------
# Choosing a device
# ---------------------------------------------------------------------------

def test_pick_device_prefers_discrete_over_index_zero():
    """A laptop enumerates the integrated part first; the discrete one should win."""
    devices = [_device("Radeon 680M", "integrated", 0), _device("RX 6800S", "discrete", 1)]
    assert pick_device(devices).name == "RX 6800S"


def test_pick_device_rejects_software_rasterisers():
    """lavapipe and friends enumerate as a CPU device and would be slower than
    faster-whisper's own CPU path with none of its maturity."""
    assert pick_device([_device("llvmpipe", "cpu")]) is None
    assert pick_device([_device("virtio-gpu", "virtual")]) is None
    assert pick_device([]) is None


# ---------------------------------------------------------------------------
# Selection is measured, not capability-based
# ---------------------------------------------------------------------------

def test_vulkan_device_alone_does_not_select_whispercpp(monkeypatch):
    """The point of the whole module: a device is not evidence it is faster."""
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [_device()])
    backend, verdict, _devices = backend_probe.decide("large-v3-turbo")
    assert backend == backend_probe.BACKEND_FASTER_WHISPER
    assert verdict is None
    assert backend_probe.probe_state("large-v3-turbo")["state"] == "pending"


def test_a_measured_win_selects_whispercpp(monkeypatch):
    device = _device()
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [device])
    backend_probe.store_verdict(
        backend_probe.Verdict(
            winner=backend_probe.BACKEND_WHISPERCPP,
            device_key=device.key,
            device_name=device.name,
            model="large-v3-turbo",
            whispercpp_ms=2500.0,
            faster_whisper_ms=6900.0,
            reason="measured",
            probed_at=0.0,
        )
    )
    backend, verdict, _devices = backend_probe.decide("large-v3-turbo")
    assert backend == backend_probe.BACKEND_WHISPERCPP
    assert verdict is not None and verdict.speedup == 2.76
    assert backend_probe.probe_state("large-v3-turbo")["state"] == "measured"


def test_a_measured_loss_keeps_faster_whisper(monkeypatch):
    """The weak-iGPU case this exists for: a Vulkan device that lost the race."""
    device = _device("Intel(R) HD Graphics 520")
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [device])
    backend_probe.store_verdict(
        backend_probe.Verdict(
            winner=backend_probe.BACKEND_FASTER_WHISPER,
            device_key=device.key,
            device_name=device.name,
            model="large-v3-turbo",
            whispercpp_ms=19000.0,
            faster_whisper_ms=9000.0,
            reason="whisper.cpp 2.11x slower on this device",
            probed_at=0.0,
        )
    )
    assert backend_probe.decide("large-v3-turbo")[0] == backend_probe.BACKEND_FASTER_WHISPER


def test_a_verdict_does_not_transfer_to_another_model_or_device(monkeypatch):
    device = _device()
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [device])
    backend_probe.store_verdict(
        backend_probe.Verdict(
            winner=backend_probe.BACKEND_WHISPERCPP,
            device_key=device.key,
            device_name=device.name,
            model="small",
            whispercpp_ms=400.0,
            faster_whisper_ms=1200.0,
            reason="measured",
            probed_at=0.0,
        )
    )
    # Same device, a different model: the decoder is a different shape.
    assert backend_probe.decide("large-v3-turbo")[0] == backend_probe.BACKEND_FASTER_WHISPER
    # Same model, a different device.
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [_device(device_id=99)])
    assert backend_probe.decide("small")[0] == backend_probe.BACKEND_FASTER_WHISPER


def test_missing_binaries_mean_no_whispercpp(monkeypatch):
    monkeypatch.setattr(backend_probe, "whispercpp_available", lambda: False)
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [_device()])
    assert backend_probe.decide("large-v3-turbo")[0] == backend_probe.BACKEND_FASTER_WHISPER
    assert backend_probe.probe_state("large-v3-turbo")["state"] == "unavailable"


def test_an_operator_can_force_a_backend(monkeypatch):
    monkeypatch.setenv(backend_probe.FORCE_ENV, "whispercpp")
    assert backend_probe.decide("large-v3-turbo")[0] == backend_probe.BACKEND_WHISPERCPP
    monkeypatch.setenv(backend_probe.FORCE_ENV, "faster_whisper")
    assert backend_probe.decide("large-v3-turbo")[0] == backend_probe.BACKEND_FASTER_WHISPER
    monkeypatch.setenv(backend_probe.FORCE_ENV, "nonsense")
    # An unreadable override must not become a silent whisper.cpp.
    assert backend_probe.forced_backend() is None


# ---------------------------------------------------------------------------
# The probe must be safe
# ---------------------------------------------------------------------------

def test_a_crashing_vulkan_probe_falls_back_and_does_not_raise(monkeypatch):
    """A broken driver exits the subprocess non-zero. That is the whole reason
    enumeration runs out of process, so it must come back as "no device"."""
    from engine.transcription import vulkan_probe

    def _crashed(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode=3221225477, stdout=b"", stderr=b"")

    monkeypatch.setattr(vulkan_probe.subprocess, "run", _crashed)
    assert vulkan_probe.enumerate_safely() == []


def test_a_hanging_vulkan_probe_times_out(monkeypatch):
    from engine.transcription import vulkan_probe

    def _hung(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="vulkan", timeout=1)

    monkeypatch.setattr(vulkan_probe.subprocess, "run", _hung)
    assert vulkan_probe.enumerate_safely() == []


def test_garbled_probe_output_falls_back(monkeypatch):
    from engine.transcription import vulkan_probe

    def _garbage(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode=0, stdout=b"not json", stderr=b"")

    monkeypatch.setattr(vulkan_probe.subprocess, "run", _garbage)
    assert vulkan_probe.enumerate_safely() == []


def test_selection_survives_a_probe_that_raises(monkeypatch):
    """_select_backend() must never be the reason transcription is unavailable."""
    monkeypatch.setattr(whisper_engine, "_is_apple_silicon", lambda: False)
    monkeypatch.setattr(whisper_engine, "_pick_device_faster_whisper", lambda: ("cpu", "int8"))

    def _boom(_model):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(backend_probe, "decide", _boom)
    assert whisper_engine._select_backend() == "faster-whisper"


def test_status_reports_an_exploding_probe_rather_than_failing(monkeypatch):
    def _boom(_model):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(backend_probe, "probe_state", _boom)
    state = whisper_engine.engine_status()["backend_probe"]
    assert state["state"] == "error" and "probe exploded" in state["error"]


# ---------------------------------------------------------------------------
# Racing
# ---------------------------------------------------------------------------

def test_a_failed_whispercpp_arm_loses_the_race(monkeypatch):
    """A device that enumerates but cannot run must not win by default."""
    monkeypatch.setattr(
        backend_probe,
        "_run_arm",
        lambda backend, _model: None if backend == backend_probe.BACKEND_WHISPERCPP else 9000.0,
    )
    verdict = backend_probe.run_race(_device(), "large-v3-turbo")
    assert verdict.winner == backend_probe.BACKEND_FASTER_WHISPER
    assert "failed to run" in verdict.reason


def test_a_failed_faster_whisper_arm_does_not_hand_the_race_to_whispercpp(monkeypatch):
    monkeypatch.setattr(
        backend_probe,
        "_run_arm",
        lambda backend, _model: 2500.0 if backend == backend_probe.BACKEND_WHISPERCPP else None,
    )
    verdict = backend_probe.run_race(_device(), "large-v3-turbo")
    assert verdict.winner == backend_probe.BACKEND_FASTER_WHISPER


def test_the_race_picks_the_faster_arm(monkeypatch):
    monkeypatch.setattr(
        backend_probe,
        "_run_arm",
        lambda backend, _model: 2500.0 if backend == backend_probe.BACKEND_WHISPERCPP else 6900.0,
    )
    verdict = backend_probe.run_race(_device(), "large-v3-turbo")
    assert verdict.winner == backend_probe.BACKEND_WHISPERCPP
    assert verdict.speedup == 2.76


def test_an_arm_that_crashes_is_not_measured(monkeypatch):
    def _crashed(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode=1, stdout=b"", stderr=b"device lost")

    monkeypatch.setattr(backend_probe.sys, "executable", "python")
    import subprocess as real_subprocess

    monkeypatch.setattr(real_subprocess, "run", _crashed)
    assert backend_probe._run_arm(backend_probe.BACKEND_WHISPERCPP, "small") is None


def test_the_probe_sample_is_deterministic():
    first, second = backend_probe.probe_sample(), backend_probe.probe_sample()
    assert first.shape == (backend_probe.SAMPLE_RATE * backend_probe.PROBE_SECONDS,)
    assert first.dtype.name == "float32"
    assert (first == second).all()
    assert abs(first).max() <= 1.0


def test_the_probe_does_not_run_from_a_status_call(monkeypatch):
    """engine_status() must never start a 30 s benchmark."""
    started = []
    monkeypatch.setattr(backend_probe, "enumerate_safely", lambda: [_device()])
    monkeypatch.setattr(backend_probe, "run_race", lambda *a: started.append(a))
    whisper_engine.engine_status()
    assert started == []


# ---------------------------------------------------------------------------
# The engine's own degradations
# ---------------------------------------------------------------------------

def test_status_names_the_fields_whispercpp_cannot_supply(monkeypatch):
    """A disabled filter has to be visible, not inferred from a quiet log."""
    monkeypatch.setattr(whisper_engine, "_select_backend", lambda: "whisper.cpp")
    monkeypatch.setattr(whisper_engine, "_engine", None)
    status = whisper_engine.engine_status()
    assert status["backend"] == "whisper.cpp"
    assert status["device"] == "vulkan"
    assert status["missing_fields"] == ["temperature"]


def test_temperature_ladder_maps_to_an_increment():
    assert wcpp._temperature_arguments([0.0, 0.4]) == (0.0, 0.4)
    # A single rung disables whisper.cpp's fallback loop, which only runs for a
    # positive increment.
    assert wcpp._temperature_arguments([0.4]) == (0.4, 0.0)
    assert wcpp._temperature_arguments(None) == (0.0, 0.0)


def test_compression_ratio_matches_faster_whispers_formula():
    text = "and he said unto them, go ye into all the world"
    expected = len(text.encode()) / len(zlib.compress(text.encode()))
    assert wcpp._compression_ratio(text) == pytest.approx(expected)
    assert wcpp._compression_ratio("") == 0.0


def test_language_names_become_codes():
    assert wcpp._language_code("english") == "en"
    assert wcpp._language_code("en") == "en"
    assert wcpp._language_code(None) is None


def test_segments_carry_the_contract_and_say_what_is_missing():
    engine = wcpp.WhisperCppEngine("small", "vulkan", "whisper-server", "ggml-small.bin")
    payload = {
        "language": "english",
        "segments": [
            {
                "start": 0.0,
                "end": 1.5,
                "text": " In the beginning ",
                "avg_logprob": -0.25,
                "no_speech_prob": 0.002,
                # whisper-server echoes the requested temperature; it is not the
                # rung the decode settled on, so it must not be passed through.
                "temperature": 0.0,
            }
        ],
    }
    segment = engine._segments(payload, "en")[0]
    assert segment["text"] == "In the beginning"
    assert segment["language"] == "en"
    assert segment["no_speech_prob"] == 0.002
    assert segment["avg_logprob"] == -0.25
    assert segment["compression_ratio"] > 0
    assert segment["temperature"] is None
    assert set(segment) >= {
        "text", "start", "end", "confidence", "no_speech_prob",
        "avg_logprob", "compression_ratio", "temperature", "language",
    }


def test_a_dead_server_falls_back_instead_of_losing_the_chunk(monkeypatch):
    """The path that protects a live service: whisper.cpp stops answering and
    transcription continues on faster-whisper rather than raising."""
    engine = wcpp.WhisperCppEngine("small", "vulkan", "whisper-server", "ggml-small.bin")
    engine.decode_options = {}

    def _dead(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(engine, "_post", _dead)
    monkeypatch.setattr(engine, "_start", _dead)

    class _Fallback:
        backend = "faster-whisper"
        device = "cpu"
        compute_type = "int8"

        def transcribe(self, *_args, **_kwargs):
            return [{"text": "still transcribing"}]

    monkeypatch.setattr(engine, "_fallback", lambda: _Fallback())
    result = engine.transcribe([0.0] * 16000, language="en")
    assert result == [{"text": "still transcribing"}]
    assert engine.fell_back and engine.degraded
    assert "connection refused" in (engine.fallback_reason or "")


def test_a_whispercpp_load_failure_falls_back_to_faster_whisper(monkeypatch):
    """Selection chose whisper.cpp, loading it failed: the sidecar must still
    transcribe, and must say why it is not on the GPU."""
    monkeypatch.setattr(whisper_engine, "_select_backend", lambda: "whisper.cpp")
    monkeypatch.setattr(whisper_engine, "_backend_fallback_reason", None)
    loaded = []

    class _FW:
        @staticmethod
        def load(candidates=None):
            loaded.append(candidates)
            return "faster-whisper-engine"

    def _explode(candidates=None):
        raise RuntimeError("ggml weights missing")

    monkeypatch.setattr(wcpp.WhisperCppEngine, "load", staticmethod(_explode))
    monkeypatch.setattr(whisper_engine, "FasterWhisperEngine", _FW)
    assert whisper_engine._load_real_engine() == "faster-whisper-engine"
    assert loaded == [None]
    assert "ggml weights missing" in (whisper_engine._backend_fallback_reason or "")


def test_free_port_is_not_hardcoded():
    first, second = wcpp._free_port(), wcpp._free_port()
    assert first > 1024 and second > 1024
    assert first != 8080


def test_encode_wav_round_trips():
    import wave as wavelib
    from io import BytesIO

    import numpy as np

    audio = np.linspace(-0.5, 0.5, 1600, dtype="float32")
    with wavelib.open(BytesIO(wcpp._encode_wav(audio)), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == wcpp.SAMPLE_RATE
        assert handle.getnframes() == 1600


def test_request_fields_send_greedy_and_the_mapped_thresholds():
    fields = wcpp._request_fields(
        {
            "temperature": [0.0, 0.4],
            "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.6,
            "compression_ratio_threshold": 2.4,
        },
        "en",
        None,
    )
    assert fields["response_format"] == "verbose_json"
    # Without these two, verbose_json costs 1.92x: see _request_fields.
    assert fields["no_language_probabilities"] == "true"
    assert fields["token_timestamps"] == "false"
    assert fields["beam_size"] == "1" and fields["best_of"] == "1"
    assert fields["temperature"] == "0.0" and fields["temperature_inc"] == "0.4"
    assert fields["logprob_thold"] == "-1.0"
    assert fields["no_speech_thold"] == "0.6"
    # Carried over by value, not by meaning: entropy is not a zlib ratio.
    assert fields["entropy_thold"] == "2.4"
    assert "hotwords" not in fields


def test_selected_backend_reports_the_engine_that_actually_loaded(monkeypatch):
    """SS-090: a load-time fallback must be what the interim default reads.

    If whisper.cpp was selected but its server would not start, the engine in
    hand is faster-whisper, and PARTIAL_MODE_BY_BACKEND must be keyed on that
    rather than on the selection that was intended.
    """
    from engine.transcription import whisper_engine

    class _Loaded:
        backend = "faster-whisper"

    monkeypatch.setattr(whisper_engine, "_engine", _Loaded())
    monkeypatch.setattr(whisper_engine, "_select_backend", lambda: "whisper.cpp")
    assert whisper_engine.selected_backend() == "faster-whisper"


def test_selected_backend_falls_back_to_the_selection_before_a_load(monkeypatch):
    from engine.transcription import whisper_engine

    monkeypatch.setattr(whisper_engine, "_engine", None)
    monkeypatch.setattr(whisper_engine, "_select_backend", lambda: "whisper.cpp")
    assert whisper_engine.selected_backend() == "whisper.cpp"


def test_a_loaded_engine_without_a_backend_attribute_uses_the_selection(monkeypatch):
    from engine.transcription import whisper_engine

    class _Nameless:
        pass

    monkeypatch.setattr(whisper_engine, "_engine", _Nameless())
    monkeypatch.setattr(whisper_engine, "_select_backend", lambda: "faster-whisper")
    assert whisper_engine.selected_backend() == "faster-whisper"
