"""whisper.cpp + Vulkan backend (SS-090).

A GPU path for Windows and Linux machines with no NVIDIA card. CTranslate2, which
faster-whisper is built on, has a CUDA backend and nothing else — no ROCm, no
Vulkan — so on an AMD or Intel integrated GPU faster-whisper runs on the CPU and,
measured on a Ryzen 9 6900HS, sits at a real-time factor of about 1.0 with no
headroom. whisper.cpp's Vulkan backend on the same machine's Radeon 680M runs the
same audio at roughly 0.44.

whisper.cpp is driven as a child ``whisper-server`` process over HTTP rather than
by binding ``whisper.dll`` in process. Both were built and measured on the same
70 chunks; in-process was 2.1% faster (2583 ms against 2639 ms at the median) and
produced byte-identical transcripts, so the choice did not turn on speed. It
turned on two things a shared-address-space binding cannot give:

* A Vulkan driver fault, a device-lost event or an allocation failure inside
  ``ggml-vulkan`` kills the child, not the sidecar. The service keeps its VAD,
  its matching and its overlay feed and falls back to faster-whisper on CPU.
* ``whisper_full_params`` is 58 scalar fields, 3 nested structs and 10 function
  pointers, and whisper.cpp adds to it freely. A ctypes mirror that drifts does
  not raise; it passes garbage decode parameters, at the first transcription of
  a live service.

Running whisper-cli once per chunk was ruled out: model load alone is 3815 ms
here, which on a 6 s chunk costs more than the faster-whisper CPU path this
backend exists to beat.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
import zlib

logger = logging.getLogger("sermonsync.transcription.whispercpp")

DIR_ENV = "SERMONSYNC_WHISPERCPP_DIR"
MODEL_ENV = "SERMONSYNC_WHISPERCPP_MODEL"
SAMPLE_RATE = 16000

# How long the server gets to load its model and open its port. A cold
# large-v3-turbo load measured 3.8 s here; a first read off a slow disk is
# several times that.
STARTUP_TIMEOUT_S = 180.0
# Deliberately short. A chunk is a few seconds of speech; a backend that has
# not answered in this long is not going to be useful to a live service, and
# waiting is worse than falling back. Generous enough for the slow tier, where
# a single faster-whisper pass over 6 s can itself take 17 s.
REQUEST_TIMEOUT_S = 60.0

# Fields of the segment contract that whisper.cpp cannot supply. Reported by
# `/api/engine/status` so a filter that silently stopped working is visible
# rather than inferred.
#
# `compression_ratio` is NOT in this list: whisper.cpp does not report it, but
# faster-whisper computes it as len(utf8) / len(zlib.compress(utf8)) over the
# segment text alone, so the identical value is recomputed here.
#
# `temperature` is genuinely gone. whisper.cpp has no getter for the temperature
# a segment finally decoded at — whisper-server echoes the *requested* value, so
# it is a constant, not the retry signal SS-078 added it for. Reporting the echo
# would be worse than reporting nothing: SS-079 exists because that field
# silently stopped measuring anything on the Mac, and this would do it again.
MISSING_FIELDS = ("temperature",)


# ---------------------------------------------------------------------------
# Locating the build
# ---------------------------------------------------------------------------

def _candidate_dirs() -> list[str]:
    dirs = []
    configured = os.environ.get(DIR_ENV)
    if configured:
        dirs.append(configured)
    # Alongside the bundled faster-whisper models, where packaging would put it.
    bundled = os.environ.get("SERMONSYNC_WHISPER_DIR")
    if bundled:
        dirs.append(os.path.join(bundled, "whispercpp"))
    return dirs


def find_server_binary() -> str | None:
    """Path to whisper-server, or None when this machine has no build."""
    name = "whisper-server.exe" if sys.platform == "win32" else "whisper-server"
    for base in _candidate_dirs():
        for relative in ("", "build/bin/Release", "build/bin", "bin"):
            candidate = os.path.join(base, relative, name) if relative else os.path.join(base, name)
            if os.path.isfile(candidate):
                return candidate
    found = shutil.which(name)
    return found


def find_model_file(model: str) -> str | None:
    """Path to the ggml weights for `model`, or None.

    ggml is not CTranslate2: the faster-whisper cache is no use here, so the
    file has to be found or shipped separately. See the packaging notes.
    """
    explicit = os.environ.get(MODEL_ENV)
    if explicit and os.path.isfile(explicit):
        return explicit
    filename = f"ggml-{model}.bin"
    for base in _candidate_dirs():
        for relative in ("models", "", "share/whisper.cpp"):
            candidate = (
                os.path.join(base, relative, filename)
                if relative else os.path.join(base, filename)
            )
            if os.path.isfile(candidate):
                return candidate
    return None


THREADS_ENV = "SERMONSYNC_WHISPERCPP_THREADS"
# whisper-server's own default is min(4, hardware_concurrency), and 4 threads
# cost 1.9x here even with the GPU carrying the matrix work — the mel front end
# and the parts of the graph that stay on the CPU are still threaded. Measured
# on the Ryzen 9 6900HS: 4950 ms a chunk at the default against 2580 ms at 8.
#
# Capped at 8 rather than taken from the logical count, because whisper.cpp
# loses to oversubscription: on this 8-core/16-thread part its CPU backend was
# 14% *slower* at 16 threads than at 8 (12517 ms against 10941). Thread settings
# do not transfer between engines either — faster-whisper went the other way on
# the same CPU, 7% faster from 8 to 16 — so this number is whisper.cpp's alone.
THREAD_CAP = 8


def _thread_count() -> int:
    override = os.environ.get(THREADS_ENV)
    if override:
        try:
            return max(1, int(override))
        except ValueError:
            logger.warning("ignoring unreadable %s=%r", THREADS_ENV, override)
    return max(1, min(THREAD_CAP, os.cpu_count() or 4))


def _free_port() -> int:
    """An ephemeral port the server can have.

    Bound and released rather than hardcoded: 8080 is a busy port on a machine
    that also runs streaming software, and the sidecar already learned on 8000
    what a squatter costs (SS-089).
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# Decode options
# ---------------------------------------------------------------------------

def _temperature_arguments(ladder) -> tuple[float, float]:
    """Map a faster-whisper temperature *list* onto whisper.cpp's increment.

    whisper.cpp has no ladder. It walks `t = temperature; t < 1.0 + eps; t +=
    temperature_inc` and cannot be told to stop early, so the increment fixes
    both the rung values and how many there are, and the two cannot be matched
    at once.

    The ladder's own step wins. SS-078's [0.0, 0.4] becomes temperature 0.0 with
    an increment of 0.4, which decodes at 0.0, 0.4 and then 0.8 — the shared
    rungs keep faster-whisper's values, at the cost of one more retry than
    SS-078 budgeted. The alternative, choosing the increment that gives exactly
    two rungs, puts the second one at 1.0: a retry at maximum temperature is a
    worse thing to ship than a third retry that only runs when the first two
    have both failed their checks.

    A single-entry ladder disables the fallback, which is what an increment of
    zero means here — whisper.cpp only enters the loop when it is positive.
    """
    values = [float(v) for v in (ladder or [0.0])]
    start = values[0]
    if len(values) < 2:
        return start, 0.0
    return start, round(values[1] - values[0], 4)


def _request_fields(options: dict, language: str | None, prompt: str | None) -> dict[str, str]:
    temperature, temperature_inc = _temperature_arguments(options.get("temperature"))
    fields = {
        # verbose_json is the only format that carries avg_logprob and
        # no_speech_prob, and the next two fields are what make it affordable.
        "response_format": "verbose_json",
        # Measured: 5105 ms a chunk against 2655 ms with this on — 1.92x, enough
        # to have turned this backend's 2.4x win into 1.2x. whisper-server
        # computes language probabilities for verbose_json by default, which is
        # a whole extra encode and decode of the window to answer a question we
        # already answered by pinning the language below.
        "no_language_probabilities": "true",
        # Nothing reads per-token times; both engines pass word_timestamps=False.
        # Free on this build, but it is DTW work on others.
        "token_timestamps": "false",
        "language": language or "en",
        "temperature": f"{temperature}",
        "temperature_inc": f"{temperature_inc}",
        "no_timestamps": "false",
        # beam_size <= 1 selects greedy in whisper-server, matching
        # faster-whisper's beam_size=1; best_of follows it.
        "beam_size": "1",
        "best_of": "1",
        "logprob_thold": f"{options.get('log_prob_threshold', -1.0)}",
        "no_speech_thold": f"{options.get('no_speech_threshold', 0.6)}",
        # Not the same test. faster-whisper's compression_ratio_threshold is a
        # zlib ratio over the decoded text; whisper.cpp's entropy_thold is token
        # entropy. They share the number 2.4 by coincidence of defaults, so the
        # value carries over and the criterion does not.
        "entropy_thold": f"{options.get('compression_ratio_threshold', 2.4)}",
    }
    if prompt:
        fields["prompt"] = prompt
    return fields
    # condition_on_previous_text is not sent: whisper-server hardcodes
    # no_context = true, which is the same thing as our False. `hotwords` has no
    # equivalent and is dropped.


def _encode_wav(audio) -> bytes:
    """float32 mono 16 kHz -> a 16-bit PCM WAV, which is what /inference takes."""
    import numpy as np

    samples = np.asarray(audio, dtype="float32")
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2").tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(pcm)
    return buffer.getvalue()


def _language_code(value: str | None) -> str | None:
    """whisper-server answers "english"; faster-whisper and the rest of the
    pipeline speak ISO codes, so "english" has to become "en".

    Only the languages the app offers are mapped by name; anything that is
    already a code passes through, and an unknown name is handed on unchanged
    rather than guessed at.
    """
    if not value:
        return None
    name = value.strip().lower()
    if len(name) <= 3:
        return name
    return {
        "english": "en",
        "spanish": "es",
        "french": "fr",
        "german": "de",
        "portuguese": "pt",
        "italian": "it",
        "dutch": "nl",
        "korean": "ko",
        "japanese": "ja",
        "chinese": "zh",
    }.get(name, name)


def _compression_ratio(text: str) -> float:
    """faster-whisper's own formula, recomputed from the text.

    See faster_whisper.transcribe.get_compression_ratio. The formula is
    identical; the span is not. faster-whisper computes it once over a decode
    window and stamps every segment in that window with the result, while this
    computes it per segment, so a chunk's segments get different values where
    faster-whisper's would share one. Nothing decides on the number — the
    hallucination filter never reads it and SS-087's loop detector only
    appends it to a log string — but the two backends' values are not
    interchangeable and should not be compared across a backend switch.
    """
    data = text.encode("utf-8")
    if not data:
        return 0.0
    return len(data) / len(zlib.compress(data))


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

class WhisperCppEngine:
    """Same contract as FasterWhisperEngine: load(), transcribe(), backend."""

    is_mock = False
    backend = "whisper.cpp"
    compute_type = "fp16"
    missing_fields = MISSING_FIELDS

    def __init__(self, model_size: str, device: str, binary: str, model_path: str) -> None:
        self.model_size = model_size
        self.device = device
        self.requested_model = model_size
        self.degraded = False
        self.decode_options = None  # set in load(), from the shared defaults
        self._binary = binary
        self._model_path = model_path
        self._process: subprocess.Popen | None = None
        self._port: int | None = None
        # Set when the server died and could not be brought back; the engine
        # then hands every call to faster-whisper rather than failing them.
        self.fell_back = False
        self.fallback_reason: str | None = None
        self._fallback_engine = None

    # -- lifecycle ---------------------------------------------------------

    @classmethod
    def load(cls, candidates: list[str] | None = None) -> WhisperCppEngine:
        from engine.transcription.whisper_engine import (
            DEFAULT_DECODE_OPTIONS,
            _build_fallback_chain,
            _configured_model,
        )

        binary = find_server_binary()
        if binary is None:
            raise RuntimeError(f"whisper-server not found (set {DIR_ENV})")

        chain = candidates or _build_fallback_chain(_configured_model())
        requested = chain[0]
        tried: list[str] = []
        for size in chain:
            if size in tried:
                continue
            tried.append(size)
            model_path = find_model_file(size)
            if model_path is None:
                logger.info("no ggml weights for '%s'; trying the next model", size)
                continue
            engine = cls(size, "vulkan", binary, model_path)
            engine.decode_options = dict(DEFAULT_DECODE_OPTIONS)
            try:
                engine._start()
            except Exception as exc:
                logger.warning("failed to start whisper-server with '%s': %s", size, exc)
                engine.close()
                continue
            engine.requested_model = requested
            engine.degraded = size != requested
            logger.warning(
                "WHISPER ENGINE LOADED: backend=whisper.cpp model=%s device=vulkan "
                "compute_type=fp16 port=%s%s",
                size, engine._port,
                f" (DEGRADED - requested '{requested}' failed)" if engine.degraded else "",
            )
            if MISSING_FIELDS:
                logger.warning(
                    "whisper.cpp does not report %s; those segment fields will be None",
                    ", ".join(MISSING_FIELDS),
                )
            return engine
        raise RuntimeError(f"no whisper.cpp model could be loaded (tried {tried})")

    def _start(self) -> None:
        port = _free_port()
        cmd = [
            self._binary,
            "-m", self._model_path,
            "-t", str(_thread_count()),
            "--host", "127.0.0.1",
            "--port", str(port),
        ]
        creationflags = 0
        if sys.platform == "win32":
            # No console window for a child of a windowed app. SS-089's Job
            # Object still owns it: it is a descendant of the Tauri process, so
            # it cannot outlive the app however it is killed.
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=os.path.dirname(self._binary) or None,
            creationflags=creationflags,
        )
        self._port = port
        self._drain_output(self._process)
        self._wait_until_ready()

    @staticmethod
    def _drain_output(process: subprocess.Popen) -> None:
        """Read the server's stdout forever, on a thread, and log it.

        Not optional. whisper-server prints a block per request, and a pipe
        nobody reads fills after about six of them on Windows — at which point
        the server blocks inside write() and simply stops answering. That looked
        exactly like a GPU hang: five chunks at 2.6 s and then a 300 s timeout.
        Draining it also keeps the backend's own diagnostics, which DEVNULL
        would throw away.
        """
        def _pump() -> None:
            stream = process.stdout
            if stream is None:
                return
            try:
                for line in iter(stream.readline, b""):
                    text = line.decode("utf-8", "replace").rstrip()
                    if text:
                        logger.debug("whisper-server: %s", text)
            except Exception:  # pragma: no cover - the pipe closed under us
                pass
            finally:
                with contextlib.suppress(Exception):
                    stream.close()

        threading.Thread(target=_pump, name="whisper-server-output", daemon=True).start()

    def _wait_until_ready(self) -> None:
        """Poll the port until it answers. The server opens it after the model
        is loaded, so a connection is proof the weights are resident."""
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        last: Exception | None = None
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                raise RuntimeError(
                    f"whisper-server exited with {self._process.returncode} during startup"
                )
            try:
                with socket.create_connection(("127.0.0.1", self._port), timeout=1.0):
                    return
            except OSError as exc:
                last = exc
                time.sleep(0.25)
        raise RuntimeError(f"whisper-server did not open port {self._port} ({last})")

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.terminate()
            process.wait(timeout=10)
        except Exception:
            # Already gone is the same outcome we wanted.
            with contextlib.suppress(Exception):  # pragma: no cover
                process.kill()

    # -- transcription -----------------------------------------------------

    def transcribe(
        self,
        audio,
        language: str | None = None,
        prompt: str | None = None,
        hotwords: str | None = None,
        temperature: tuple[float, ...] | list[float] | None = None,
    ) -> list[dict]:
        """Same contract as FasterWhisperEngine.transcribe.

        `hotwords` has no whisper.cpp equivalent and is ignored. A dead server
        is retried once; if it will not come back the engine falls back to
        faster-whisper for the rest of the process rather than failing chunks,
        because a live service losing its transcript is worse than losing its
        GPU.
        """
        if self.fell_back:
            return self._fallback().transcribe(
                audio, language=language, prompt=prompt, hotwords=hotwords,
                temperature=temperature,
            )

        options = dict(self.decode_options or {})
        if temperature is not None:
            options["temperature"] = list(temperature)

        try:
            payload = self._post(audio, options, language, prompt)
        except Exception as first:
            logger.warning("whisper-server call failed (%s); restarting it", first)
            try:
                self.close()
                self._start()
                payload = self._post(audio, options, language, prompt)
            except Exception as second:
                self._enter_fallback(f"{type(second).__name__}: {second}")
                return self._fallback().transcribe(
                    audio, language=language, prompt=prompt, hotwords=hotwords,
                    temperature=temperature,
                )
        return self._segments(payload, language)

    def _post(self, audio, options: dict, language: str | None, prompt: str | None) -> dict:
        boundary = "----sermonsync-whispercpp"
        parts: list[bytes] = []
        for name, value in _request_fields(options, language, prompt).items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )
        parts.append(
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="chunk.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n".encode()
        )
        parts.append(_encode_wav(audio))
        parts.append(f"\r\n--{boundary}--\r\n".encode())

        request = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/inference",
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            return json.loads(response.read().decode("utf-8", "replace"))

    def _segments(self, payload: dict, language: str | None) -> list[dict]:
        from engine.transcription.whisper_engine import _logprob_to_confidence

        detected = _language_code(payload.get("language")) or language or "en"
        results: list[dict] = []
        for segment in payload.get("segments") or []:
            text = (segment.get("text") or "").strip()
            avg_logprob = segment.get("avg_logprob")
            if avg_logprob is None:
                avg_logprob = -1.0
            no_speech_prob = segment.get("no_speech_prob")
            results.append(
                {
                    "text": text,
                    "start": round(float(segment.get("start") or 0.0), 3),
                    "end": round(float(segment.get("end") or 0.0), 3),
                    "confidence": _logprob_to_confidence(float(avg_logprob)),
                    "no_speech_prob": (
                        round(float(no_speech_prob), 4) if no_speech_prob is not None else None
                    ),
                    "avg_logprob": round(float(avg_logprob), 4),
                    # Recomputed, not reported: see MISSING_FIELDS.
                    "compression_ratio": round(_compression_ratio(text), 3),
                    # Deliberately None. whisper.cpp cannot say which rung the
                    # decode settled on, and the server echoes the request.
                    "temperature": None,
                    "language": detected,
                }
            )
        if not results and (payload.get("text") or "").strip():
            # verbose_json should always carry segments; if a build ever returns
            # only the flat text, pass it on rather than dropping the chunk.
            text = payload["text"].strip()
            results.append(
                {
                    "text": text,
                    "start": 0.0,
                    "end": 0.0,
                    "confidence": _logprob_to_confidence(-1.0),
                    "no_speech_prob": None,
                    "avg_logprob": -1.0,
                    "compression_ratio": round(_compression_ratio(text), 3),
                    "temperature": None,
                    "language": detected,
                }
            )
        return results

    # -- fallback ----------------------------------------------------------

    def _enter_fallback(self, reason: str) -> None:
        self.fell_back = True
        self.fallback_reason = reason
        self.degraded = True
        logger.error(
            "WHISPER BACKEND FELL BACK: whisper.cpp is not answering (%s) — "
            "the rest of this session runs on faster-whisper CPU", reason,
        )
        self.close()

    def _fallback(self):
        if self._fallback_engine is None:
            from engine.transcription.whisper_engine import FasterWhisperEngine
            self._fallback_engine = FasterWhisperEngine.load([self.model_size])
            # The operator reads `backend` to know what is running.
            self.backend = "faster-whisper (whisper.cpp fell back)"
            self.device = getattr(self._fallback_engine, "device", "cpu")
            self.compute_type = getattr(self._fallback_engine, "compute_type", "int8")
            self.missing_fields = ()
        return self._fallback_engine
