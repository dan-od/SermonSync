"""Transcription engine info/control endpoints (SS-013)."""

from __future__ import annotations

import logging

from engine.config.store import get_store
from engine.transcription import whisper_engine
from engine.transcription.streaming import (
    PARTIAL_MODES,
    default_partial_mode,
    streaming_transcriber,
)
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger("sermonsync.transcription")

PARTIALS_SETTING = "transcription_partials"
# SS-082: one-time migration of installs carrying the old "main" default.
PARTIALS_MIGRATION_SETTING = "transcription_partials_migrated"
PARTIALS_MIGRATION = "ss082-device-default"

router = APIRouter(prefix="/api/transcription", tags=["transcription"])


@router.get("/engine")
def engine_info() -> dict:
    """Report the transcription engine's configured + loaded state.

    Does NOT load the model. It used to call get_engine(), so merely polling
    this endpoint would download gigabytes of weights on a cold sidecar.
    """
    status = whisper_engine.engine_status()
    return {
        # `model` stays the loaded model when there is one, falling back to the
        # configured name, so existing callers keep working.
        "model": status["loaded_model"] or status["configured_model"],
        "configured_model": status["configured_model"],
        "loaded_model": status["loaded_model"],
        "loaded": status["loaded"],
        "degraded": status["degraded"],
        "model_source": status["model_source"],
        "device": status["device"],
        "compute_type": status["compute_type"],
        "is_mock": status["is_mock"],
        "load_error": status["load_error"],
        "streaming": streaming_transcriber._running,
        "max_chunk_seconds": streaming_transcriber.max_chunk_seconds,
        "silence_flush_seconds": streaming_transcriber.silence_flush_seconds,
        "partials": streaming_transcriber.partial_mode,
        "partial_modes": list(PARTIAL_MODES),
    }


class PartialsRequest(BaseModel):
    mode: str


@router.put("/partials")
def set_partials(req: PartialsRequest) -> dict:
    """Interim transcription: "main" re-runs the main model about every
    second, "off" disables interim text, "tiny.en"/"base.en" run it on a small
    model so finals keep the compute. Persisted across restarts."""
    try:
        streaming_transcriber.set_partial_mode(req.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    get_store().set_setting(PARTIALS_SETTING, req.mode)
    return {"partials": req.mode}


def apply_persisted_partials() -> None:
    """Choose this machine's interim mode, then let a stored choice override it.

    SS-078: fall back to the transcriber's own default, never to a literal.
    A hardcoded "main" here was applied unconditionally at every startup, so
    it overwrote the code default on any install that had never set the
    mode by hand — which is how SS-077's measured "tiny.en" default shipped
    without ever taking effect. Only a stored choice may override the code.

    SS-082: the code default is now per machine (default_partial_mode), and it
    is resolved here rather than in the constructor because the probe it needs
    must not run at import time. Installs still carrying "main" — the value
    SS-078 found was being written unconditionally, so it is a default that
    looks like a choice — are migrated once to this machine's default. The
    migration is recorded, so an operator who picks "main" again afterwards
    keeps it: that is a real choice and nothing undoes it.
    """
    mode = None
    try:
        store = get_store()
        mode = store.get_setting(PARTIALS_SETTING, None)
        if mode == "main" and store.get_setting(PARTIALS_MIGRATION_SETTING) != PARTIALS_MIGRATION:
            logger.info(
                "SS-082: clearing the persisted interim mode 'main'; "
                "this machine's default applies instead"
            )
            store.set_setting(PARTIALS_SETTING, None)
            store.set_setting(PARTIALS_MIGRATION_SETTING, PARTIALS_MIGRATION)
            mode = None
    except Exception:
        # The safe direction is the measured default for this machine.
        logger.exception("could not read the persisted interim mode")
        mode = None
    streaming_transcriber.set_partial_mode(
        mode if mode in PARTIAL_MODES else default_partial_mode()
    )
