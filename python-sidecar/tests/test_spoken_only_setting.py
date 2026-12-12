"""SS-075: spoken-only matching is the default and is switched by a setting."""

from __future__ import annotations

import pytest
from engine.matching import orchestrator as orch_mod
from engine.matching.orchestrator import PipelineOrchestrator, setting_as_bool


class _Store:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})

    def set_setting(self, k, v):
        self.stored[k] = v

    def get_setting(self, k, default=None):
        return self.stored.get(k, default)


@pytest.fixture
def live_orchestrator():
    orch = orch_mod.get_orchestrator()
    before = orch.spoken_only
    yield orch
    orch.spoken_only = before


def test_spoken_only_is_the_default():
    assert PipelineOrchestrator().spoken_only is True
    assert orch_mod.get_orchestrator().spoken_only is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, True), (False, False), ("false", False), ("0", False), ("off", False),
     ("true", True), (1, True), (0, False)],
)
def test_setting_as_bool(value, expected):
    assert setting_as_bool(value) is expected


def test_settings_put_toggles_the_live_orchestrator(monkeypatch, live_orchestrator):
    from api import settings as api

    store = _Store()
    monkeypatch.setattr(api, "get_store", lambda: store)
    api.put_setting(api.SettingUpdate(key="matching.spoken_only", value=False))
    assert live_orchestrator.spoken_only is False
    assert store.stored == {"matching.spoken_only": False}
    api.put_setting(api.SettingUpdate(key="matching.spoken_only", value=True))
    assert live_orchestrator.spoken_only is True


def test_unrelated_setting_leaves_mode_alone(monkeypatch, live_orchestrator):
    from api import settings as api

    monkeypatch.setattr(api, "get_store", lambda: _Store())
    api.put_setting(api.SettingUpdate(key="vad_sensitivity", value=0.2))
    assert live_orchestrator.spoken_only is True


def test_apply_persisted_restores_the_setting(monkeypatch, live_orchestrator):
    from engine.config import store as store_mod

    monkeypatch.setattr(store_mod, "get_store", lambda: _Store({"matching.spoken_only": False}))
    orch_mod.apply_persisted_spoken_only()
    assert live_orchestrator.spoken_only is False

    monkeypatch.setattr(store_mod, "get_store", lambda: _Store())
    orch_mod.apply_persisted_spoken_only()
    assert live_orchestrator.spoken_only is True


def test_apply_persisted_keeps_spoken_only_when_the_store_fails(monkeypatch, live_orchestrator):
    from engine.config import store as store_mod

    def broken():
        raise RuntimeError("app.db unavailable")

    live_orchestrator.spoken_only = False
    monkeypatch.setattr(store_mod, "get_store", broken)
    orch_mod.apply_persisted_spoken_only()
    assert live_orchestrator.spoken_only is True


def test_spoken_only_session_makes_no_network_calls(monkeypatch):
    """SS-080 (Step 3c): sermon text must not leave the machine.

    The startup log says "Stage 3 routed to Groq cloud fallback" whenever a key
    is stored, which reads like the cloud matcher is live. It is not: with
    `spoken_only` on, both `match()` and `match_and_emit()` return at the
    spoken-only check and stages 1-4 never run, so that line is configuration
    logging rather than a call. This pins it, because the log is the only thing
    an operator sees and a regression here would be silent.
    """
    import asyncio
    import socket
    import urllib.request

    from engine.matching.orchestrator import PipelineOrchestrator

    calls: list[str] = []

    def no_urlopen(*args, **kwargs):
        target = args[0] if args else kwargs.get("url")
        calls.append(f"urlopen {getattr(target, 'full_url', target)}")
        raise AssertionError("a spoken-only session must not open a connection")

    def no_socket(*args, **kwargs):
        calls.append("socket.create_connection")
        raise AssertionError("a spoken-only session must not open a socket")

    monkeypatch.setattr(urllib.request, "urlopen", no_urlopen)
    monkeypatch.setattr(socket, "create_connection", no_socket)

    orch = PipelineOrchestrator(spoken_only=True)
    orch.reset_spoken()

    sentences = [
        "turn with me to John 3 16",                      # Stage 0 hits
        "the grace of God has appeared to all people",     # would reach 1-4
        "and so we press on toward the goal",              # would reach 1-4
        "Thank you.",                                      # filler
    ]
    for i, sentence in enumerate(sentences):
        asyncio.run(orch.match_and_emit(sentence, timestamp=5000.0 + i * 5))
        orch.match(sentence)

    assert calls == []
