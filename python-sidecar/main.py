"""SermonSync AI sidecar — FastAPI app.

Launched by the Tauri app as a sidecar process. Hosts the real-time audio →
transcription → scripture-matching pipeline: audio capture/VAD/worship
detection, Whisper streaming transcription, and the Bible database API.
"""

import logging
import multiprocessing
import os
import re
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from api.archive import router as archive_router
from api.audio import router as audio_router
from api.bible import router as bible_router
from api.camera import router as camera_router
from api.engine import router as engine_router
from api.groq import router as groq_router
from api.output import page_router as overlay_page_router
from api.output import router as output_router
from api.pipeline import router as pipeline_router
from api.presets import router as presets_router
from api.session import router as session_router
from api.settings import router as settings_router
from api.system import router as system_router
from api.transcription import router as transcription_router
from api.units import router as units_router
from engine.startup import start_pipeline, stop_pipeline
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from ws_hub import manager

if os.name == "nt":
    # Windows gives the process the console codepage -- cp1252 on this machine --
    # so logging a non-ASCII character destroys it before it is ever written. The
    # frozen sidecar logged "No CUDA found <U+FFFD> running Whisper on CPU": the em dash
    # in the source became a replacement character on the way out. UTF-8 here
    # keeps log text intact; errors="replace" means a stream that still cannot
    # take a character degrades the line instead of raising inside logging.
    # Windows only, so the macOS and Linux paths keep the encodings they have.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            # No console at all (pythonw, a detached service): nothing to fix.
            pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("sermonsync.sidecar")

ENGINE = "sermonsync-ai"
VERSION = "0.1.0"
PIPELINE_STAGES = 4

# Backs /api/logs, which the LaunchScreen polls to know when the sidecar has
# finished booting. Without this the launch screen never proceeds (SS-boot).
_LOG_BUFFER_MAXLEN = 200
_log_buffer: deque[dict] = deque(maxlen=_LOG_BUFFER_MAXLEN)
_pipeline_ready = False


class _BufferingLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        _log_buffer.append(
            {
                "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
        )


logging.getLogger().addHandler(_BufferingLogHandler())


@asynccontextmanager
async def lifespan(app: FastAPI):
    status_task = await start_pipeline()
    global _pipeline_ready
    _pipeline_ready = True
    logger.info("sidecar pipeline ready")
    yield
    await stop_pipeline(status_task)


app = FastAPI(title="SermonSync AI Sidecar", version=VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:1420",
        "http://127.0.0.1:1420",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(bible_router)
app.include_router(engine_router)
app.include_router(audio_router)
app.include_router(camera_router)
app.include_router(transcription_router)
app.include_router(system_router)
app.include_router(pipeline_router)
app.include_router(session_router)
app.include_router(archive_router)
app.include_router(presets_router)
app.include_router(units_router)
app.include_router(settings_router)
app.include_router(groq_router)
app.include_router(output_router)
# SS-088: operator-facing, so it keeps the short root path rather than /api.
app.include_router(overlay_page_router)

# SS-072: dev-only live-feed test harness (file/YouTube -> live pipeline).
from engine.eval.feed import dev_feed_enabled  # noqa: E402

if dev_feed_enabled():
    from api.dev_feed import router as test_feed_router

    app.include_router(test_feed_router)
    logger.warning("DEV TEST FEED ENABLED (SERMONSYNC_DEV_FEED=1)")


@app.get("/health")
async def health() -> dict:
    """Liveness probe the Tauri backend hits to confirm the sidecar is up."""
    return {"status": "ok"}


@app.get("/api/template-video/{filename}")
async def template_video(filename: str) -> FileResponse:
    """Stream a prepared template background with HTTP byte ranges."""
    if not re.fullmatch(r"[0-9a-f]{16}\.mp4", filename):
        raise HTTPException(status_code=404)
    cache_dir = Path(os.environ.get(
        "SERMONSYNC_VIDEO_CACHE_DIR",
        Path.home() / ".config" / "com.sermonsync.app" / "video-cache",
    ))
    video = cache_dir / filename
    if not video.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(video, media_type="video/mp4")


@app.get("/api/media-video/{asset_id}/playback.mp4")
async def managed_video(asset_id: str) -> FileResponse:
    """Serve only committed managed videos, including HTTP range requests."""
    if not re.fullmatch(r"[0-9a-f]{64}-sermonsync-playback-v1", asset_id):
        raise HTTPException(status_code=404)
    directory = Path(os.environ.get(
        "SERMONSYNC_MANAGED_VIDEO_DIR",
        Path.home() / ".local" / "share" / "com.sermonsync.app" / "media" / "videos" / "assets",
    ))
    video = directory / asset_id / "playback.mp4"
    if not video.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(video, media_type="video/mp4")


@app.get("/api/media-video/{asset_id}/poster.jpg")
async def managed_video_poster(asset_id: str) -> FileResponse:
    """Serve the generated snapshot through the same loopback origin as playback."""
    if not re.fullmatch(r"[0-9a-f]{64}-sermonsync-playback-v1", asset_id):
        raise HTTPException(status_code=404)
    directory = Path(os.environ.get(
        "SERMONSYNC_MANAGED_VIDEO_DIR",
        Path.home() / ".local" / "share" / "com.sermonsync.app" / "media" / "videos" / "assets",
    ))
    poster = directory / asset_id / "poster.jpg"
    if not poster.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(poster, media_type="image/jpeg")


@app.get("/api/media-audio/{asset_id}/playback.mp3")
async def managed_audio(asset_id: str) -> FileResponse:
    """Serve only committed MP3 assets; FileResponse handles byte ranges."""
    if not re.fullmatch(r"[0-9a-f]{64}-sermonsync-audio-v1", asset_id):
        raise HTTPException(status_code=404)
    directory = Path(os.environ.get(
        "SERMONSYNC_MANAGED_AUDIO_DIR",
        Path.home() / ".local" / "share" / "com.sermonsync.app" / "media" / "audio" / "assets",
    ))
    audio = directory / asset_id / "playback.mp3"
    if not audio.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(audio, media_type="audio/mpeg")


@app.get("/api/status")
async def status() -> dict:
    """Engine metadata for the frontend SYS/engine-version displays."""
    return {
        "engine": ENGINE,
        "version": VERSION,
        "pipeline_stages": PIPELINE_STAGES,
    }


@app.get("/api/logs")
async def logs() -> dict:
    """Boot log buffer + readiness flag polled by the LaunchScreen."""
    return {
        "logs": list(_log_buffer),
        "ready": _pipeline_ready,
    }


@app.websocket("/ws/audio")
async def ws_audio(websocket: WebSocket) -> None:
    """Audio ingest channel.

    Accepts the connection, acks it, and registers the client with the shared
    broadcast hub so engine components can push events (audio levels, VAD state,
    transcription, suggestions, system status) to it.
    """
    await manager.connect(websocket)
    await websocket.send_json({"type": "ack", "message": "connected"})
    try:
        while True:
            message = await websocket.receive_text()
            logger.info("audio ws received: %s", message)
    except WebSocketDisconnect:
        await manager.disconnect(websocket)


if __name__ == "__main__":
    # SS-087: a frozen build re-executes this entry point for every process
    # multiprocessing spawns (huggingface_hub fans its downloads out over a
    # pool), and without this the child runs the whole module again — two
    # "Started server process" lines, the Whisper configuration logged twice,
    # two VAD builds, and on a cold model cache a third. freeze_support()
    # makes the child run its worker and exit. It is a no-op when not frozen,
    # so the dev path is unchanged. Must be the first statement here.
    multiprocessing.freeze_support()
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("SERMONSYNC_PORT", "8000")),
        log_level="info",
    )
