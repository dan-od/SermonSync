"""Interim-transcription setting (E): main / off / small model."""

from __future__ import annotations

import asyncio

import pytest
from engine.transcription import streaming, whisper_engine
from engine.transcription.streaming import StreamingTranscriber


def test_off_disables_partials():
    st = StreamingTranscriber()
    st._buf.extend(b"\x00\x00" * 32000)  # 2 s buffered
    assert st._ready_for_partial(now=10.0)
    st.set_partial_mode("off")
    assert not st._ready_for_partial(now=10.0)


def test_rejects_unknown_mode():
    with pytest.raises(ValueError):
        StreamingTranscriber().set_partial_mode("large-v3")


def test_small_model_runs_partials_and_main_runs_finals(monkeypatch):
    used = []

    class Eng:
        def __init__(self, name):
            self.name = name

        def transcribe(self, audio, language=None, **kw):
            used.append(self.name)
            return [{"text": "hi", "confidence": 1.0, "no_speech_prob": 0.0, "start": 0, "end": 1}]

    async def drop(payload):
        return None

    monkeypatch.setattr(streaming.manager, "broadcast_json", drop)
    monkeypatch.setattr(whisper_engine, "_partial_engines", {"tiny.en": Eng("tiny")})
    whisper_engine.set_engine(Eng("main"))
    try:
        st = StreamingTranscriber(matching_enabled=False)
        st.set_partial_mode("tiny.en")
        asyncio.run(st._emit_partial(b"\x00\x00" * 16000))
        asyncio.run(st._infer_and_emit(b"\x00\x00" * 16000, 0.0, 1))
    finally:
        whisper_engine.set_engine(None)
    assert used == ["tiny", "main"]


def test_setting_endpoint_persists(monkeypatch):
    from api import transcription as api

    stored = {}

    class Store:
        def set_setting(self, k, v):
            stored[k] = v

        def get_setting(self, k, default=None):
            return stored.get(k, default)

    monkeypatch.setattr(api, "get_store", lambda: Store())
    try:
        assert api.set_partials(api.PartialsRequest(mode="off")) == {"partials": "off"}
        assert stored == {"transcription_partials": "off"}
        api.streaming_transcriber.set_partial_mode("main")
        api.apply_persisted_partials()
        assert api.streaming_transcriber.partial_mode == "off"
    finally:
        api.streaming_transcriber.set_partial_mode("main")


# --------------------------------------------------------------------------
# SS-082: the default depends on what carries the inference
# --------------------------------------------------------------------------


class _Store:
    """An app.db stand-in that records what was written."""

    def __init__(self, **initial):
        self.data = dict(initial)

    def set_setting(self, key, value):
        self.data[key] = value

    def get_setting(self, key, default=None):
        return self.data.get(key, default)


def _apply(monkeypatch, store, accelerated=True):
    from api import transcription as api

    monkeypatch.setattr(api, "get_store", lambda: store)
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: accelerated)
    api.apply_persisted_partials()
    return api.streaming_transcriber.partial_mode


@pytest.fixture(autouse=True)
def _restore_partial_mode():
    mode = streaming.streaming_transcriber.partial_mode
    yield
    streaming.streaming_transcriber.set_partial_mode(mode)


def test_accelerated_machines_run_small_interims(monkeypatch):
    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "faster-whisper")
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: True)
    assert streaming.default_partial_mode() == "tiny.en"


def test_cpu_only_machines_run_no_interims(monkeypatch):
    """A Ryzen 9 6900HS on faster-whisper cpu/int8 runs at rtf ~1.0 and lands
    finals 7-9 s late; interims come straight out of that budget. With them
    off the same window caught 3 of 3 spoken references against 2 of 3."""
    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "faster-whisper")
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: False)
    assert streaming.default_partial_mode() == "off"


def test_an_unanswerable_probe_does_not_stop_startup(monkeypatch):
    def boom():
        raise RuntimeError("no ctranslate2")

    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "faster-whisper")
    monkeypatch.setattr(whisper_engine, "accelerated", boom)
    assert streaming.default_partial_mode() == "off"


def test_whispercpp_runs_no_interims_even_though_a_gpu_carries_inference(monkeypatch):
    """SS-090. accelerated() is true on whisper.cpp - Vulkan really is carrying
    the inference - but SS-082's "tiny.en when accelerated" rule was measured on
    Metal, where an interim lands while the sentence is still being spoken. On a
    680M the loop is single-threaded and interim passes queue behind finals, so
    the first interim arrives 6.049 s after speech start against a 1.0 s target,
    while costing 54.4% of all inference and taking the realtime factor from
    0.424 to 0.943. The premise does not hold for this backend, so the default
    is stated for it rather than derived."""
    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "whisper.cpp")
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: True)
    assert streaming.default_partial_mode() == "off"


def test_metal_keeps_its_measured_small_interims(monkeypatch):
    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "mlx-whisper")
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: False)
    assert streaming.default_partial_mode() == "tiny.en"


def test_faster_whisper_still_follows_the_accelerated_rule(monkeypatch):
    """SS-090 changed nothing for faster-whisper: CUDA still gets interims and
    CPU still does not, decided by accelerated() as before."""
    monkeypatch.setattr(whisper_engine, "selected_backend", lambda: "faster-whisper")
    assert "faster-whisper" not in streaming.PARTIAL_MODE_BY_BACKEND
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: True)
    assert streaming.default_partial_mode() == "tiny.en"
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: False)
    assert streaming.default_partial_mode() == "off"


def test_unanswerable_backend_selection_does_not_stop_startup(monkeypatch):
    """The safe direction is "off": never let selection be why the sidecar
    cannot start."""

    def boom():
        raise RuntimeError("vulkan probe exploded")

    monkeypatch.setattr(whisper_engine, "selected_backend", boom)
    monkeypatch.setattr(whisper_engine, "accelerated", lambda: True)
    assert streaming.default_partial_mode() == "off"


def test_the_machine_default_applies_when_nothing_is_stored(monkeypatch):
    store = _Store()
    assert _apply(monkeypatch, store, accelerated=False) == "off"
    # Nothing was written: the install follows the code default from here on,
    # including if the machine later gains a GPU.
    assert store.data == {}


def test_a_persisted_main_is_migrated_once(monkeypatch):
    from api import transcription as api

    store = _Store(**{api.PARTIALS_SETTING: "main"})
    assert _apply(monkeypatch, store, accelerated=True) == "tiny.en"
    assert store.data[api.PARTIALS_SETTING] is None
    assert store.data[api.PARTIALS_MIGRATION_SETTING] == api.PARTIALS_MIGRATION


def test_main_chosen_after_the_migration_is_kept(monkeypatch):
    """Operators can still pick it. SS-078 showed "main" was being written
    unconditionally at every startup, which is why a stored "main" is treated
    as a default rather than a choice — but only until the migration has run."""
    from api import transcription as api

    store = _Store(**{
        api.PARTIALS_SETTING: "main",
        api.PARTIALS_MIGRATION_SETTING: api.PARTIALS_MIGRATION,
    })
    assert _apply(monkeypatch, store, accelerated=False) == "main"


def test_any_other_explicit_choice_survives(monkeypatch):
    from api import transcription as api

    store = _Store(**{api.PARTIALS_SETTING: "base.en"})
    assert _apply(monkeypatch, store, accelerated=False) == "base.en"
    assert api.PARTIALS_MIGRATION_SETTING not in store.data


def test_a_broken_store_falls_back_to_the_machine_default(monkeypatch):
    class Broken:
        def get_setting(self, key, default=None):
            raise OSError("app.db is locked")

        def set_setting(self, key, value):
            raise OSError("app.db is locked")

    assert _apply(monkeypatch, Broken(), accelerated=True) == "tiny.en"


def test_a_slow_cpu_still_gets_told_it_cannot_keep_up(monkeypatch):
    """SS-082 turns interims off on CPU; the warning that says why must stay."""
    monkeypatch.setattr(whisper_engine, "_rtf_samples", [1.02, 0.98, 1.10])
    monkeypatch.setattr(whisper_engine, "_accelerated", lambda: False)
    streaming.streaming_transcriber.set_partial_mode("off")
    warning = whisper_engine.latency_warning()
    assert warning is not None and "slow" in warning
