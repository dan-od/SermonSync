"""Measured backend selection (SS-090).

"A Vulkan device exists" is not evidence that whisper.cpp is faster there. On a
Radeon 680M — a 2022 RDNA2 part in a gaming laptop — it is 2.4x faster than
faster-whisper on CPU. On a 2016 Intel HD it is very probably slower: whisper.cpp
*on CPU* is already 1.8x slower than faster-whisper on CPU (measured: 1824 ms per
second of audio at 8 threads, 2086 at 16, against faster-whisper's 1032), so a
weak iGPU has to make up a large deficit before it wins at all. Picking the
backend from a capability check would quietly regress the weakest machines, which
are the ones with the least room to lose.

So the choice is measured, once per device, and remembered:

1. Enumerate Vulkan devices out of process (``vulkan_probe``). None → faster-whisper.
2. Look up a stored verdict for (device, model). Found → use it.
3. None → race the two backends on a short fixed sample, each arm in its own
   subprocess, and store the winner against that device.

The race runs in the background at startup and its verdict applies from the
*next* start. Two reasons: a ~30 s race must never sit in front of the first
service of a Sunday morning, and this codebase already refuses to swap engines
mid-stream (see ``RTF_WARNING_THRESHOLD`` — "Reported, never acted on"). The cost
is that a newly installed machine runs its first service on faster-whisper even
where the GPU would have been faster. An operator who does not want to wait can
force a backend; see ``forced_backend()``.
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import sys
import threading
import time
from dataclasses import asdict, dataclass

from engine.transcription.vulkan_probe import VulkanDevice, enumerate_safely, pick_device

logger = logging.getLogger("sermonsync.transcription.probe")

SETTING_KEY = "whisper.backend_probe"
FORCE_ENV = "SERMONSYNC_WHISPER_BACKEND"
WHISPERCPP_DIR_ENV = "SERMONSYNC_WHISPERCPP_DIR"

BACKEND_WHISPERCPP = "whisper.cpp"
BACKEND_FASTER_WHISPER = "faster-whisper"

PROBE_SECONDS = 6
PROBE_REPS = 3
SAMPLE_RATE = 16000
# Generous: on the tier this protects, one faster-whisper pass over 6 s of audio
# can itself take 17 s, and the probe does three.
ARM_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class Verdict:
    winner: str
    device_key: str | None
    device_name: str | None
    model: str
    whispercpp_ms: float | None
    faster_whisper_ms: float | None
    reason: str
    probed_at: float

    @property
    def speedup(self) -> float | None:
        if not self.whispercpp_ms or not self.faster_whisper_ms:
            return None
        return round(self.faster_whisper_ms / self.whispercpp_ms, 3)


# ---------------------------------------------------------------------------
# The probe sample
# ---------------------------------------------------------------------------

def probe_sample():
    """A fixed synthetic sample for the race. Deterministic, ships as no bytes.

    It is not speech. Measured on the Radeon 680M it ranks the two backends the
    same way real speech does — whisper.cpp:faster-whisper came out at 0.151 on
    this buffer against 0.148 on a 6 s clip of the eval sermon, a 2% difference
    on a 6.6x gap — because the encoder, which dominates both backends, does the
    same work whatever the content.

    A real speech clip would exercise the decoder more faithfully. Shipping one
    means sourcing audio we have the right to redistribute, which belongs with
    the rest of the packaging work rather than here.
    """
    import numpy as np

    rng = np.random.default_rng(90)
    n = SAMPLE_RATE * PROBE_SECONDS
    noise = rng.standard_normal(n).astype("float32")
    # Band-limit to roughly where speech lives, with two moving averages rather
    # than a filter dependency: smooth away the top, subtract a slower average
    # to take out the bottom.
    noise = np.convolve(noise, np.ones(5, dtype="float32") / 5, mode="same")
    noise = noise - np.convolve(noise, np.ones(53, dtype="float32") / 53, mode="same")
    t = np.arange(n, dtype="float32") / SAMPLE_RATE
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t).astype("float32")
    out = noise * envelope
    return (out / (float(np.abs(out).max()) + 1e-9) * 0.3).astype("float32")


# ---------------------------------------------------------------------------
# Stored verdicts
# ---------------------------------------------------------------------------

def _store():
    from engine.config.store import get_store
    return get_store()


def cached_verdict(device_key: str | None, model: str) -> Verdict | None:
    """The stored verdict for this device and model, or None.

    Keyed on both: a verdict for `small` says nothing about `large-v3-turbo`,
    whose decoder is a different shape, and a verdict for one GPU says nothing
    about another.
    """
    try:
        raw = _store().get_setting(SETTING_KEY)
    except Exception as exc:
        logger.debug("could not read %s (%s)", SETTING_KEY, exc)
        return None
    if not isinstance(raw, dict):
        return None
    entry = raw.get(_entry_key(device_key, model))
    if not isinstance(entry, dict):
        return None
    try:
        return Verdict(**entry)
    except TypeError:
        # A verdict written by an older build. Drop it rather than guess.
        logger.info("discarding an unreadable stored backend verdict")
        return None


def store_verdict(verdict: Verdict) -> None:
    try:
        store = _store()
        raw = store.get_setting(SETTING_KEY)
        table = raw if isinstance(raw, dict) else {}
        table[_entry_key(verdict.device_key, verdict.model)] = asdict(verdict)
        store.set_setting(SETTING_KEY, table)
    except Exception as exc:
        # Losing the verdict costs a re-race next start, not correctness.
        logger.warning("could not store the backend verdict (%s)", exc)


def _entry_key(device_key: str | None, model: str) -> str:
    return f"{device_key or 'none'}|{model}"


def clear_verdicts() -> None:
    """Forget every measured verdict, so the next start re-races."""
    try:
        _store().set_setting(SETTING_KEY, {})
    except Exception as exc:
        logger.warning("could not clear backend verdicts (%s)", exc)


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------

def forced_backend() -> str | None:
    """An operator override, or None. Env first, then the settings store."""
    value = os.environ.get(FORCE_ENV)
    if not value:
        try:
            value = _store().get_setting("whisper.backend")
        except Exception:
            value = None
    if not value:
        return None
    value = str(value).strip().lower()
    aliases = {
        "whisper.cpp": BACKEND_WHISPERCPP,
        "whispercpp": BACKEND_WHISPERCPP,
        "whisper-cpp": BACKEND_WHISPERCPP,
        "faster-whisper": BACKEND_FASTER_WHISPER,
        "faster_whisper": BACKEND_FASTER_WHISPER,
        "fasterwhisper": BACKEND_FASTER_WHISPER,
    }
    backend = aliases.get(value)
    if backend is None:
        logger.warning("ignoring unknown forced backend %r", value)
    return backend


def whispercpp_available() -> bool:
    """Whether the whisper.cpp binaries are present at all."""
    from engine.transcription.whispercpp_server import find_server_binary
    try:
        return find_server_binary() is not None
    except Exception:
        return False


def decide(model: str) -> tuple[str, Verdict | None, list[VulkanDevice]]:
    """Which backend to use now. Reads only; never races, never loads a model.

    Returns (backend, verdict, enumerated_devices). The verdict is None when the
    choice did not come from a measurement — which the caller must be able to
    say out loud, because an unmeasured whisper.cpp would be exactly the guess
    this module exists to avoid.
    """
    forced = forced_backend()
    if forced:
        return forced, None, []
    if sys.platform not in ("win32", "linux"):
        return BACKEND_FASTER_WHISPER, None, []
    if not whispercpp_available():
        return BACKEND_FASTER_WHISPER, None, []
    devices = enumerate_safely()
    device = pick_device(devices)
    if device is None:
        return BACKEND_FASTER_WHISPER, None, devices
    verdict = cached_verdict(device.key, model)
    if verdict is None:
        # Unmeasured: run on the backend we know the floor of.
        return BACKEND_FASTER_WHISPER, None, devices
    return verdict.winner, verdict, devices


def probe_state(model: str) -> dict:
    """What `/api/engine/status` needs to say about the measured choice."""
    forced = forced_backend()
    devices = [] if forced else (enumerate_safely() if sys.platform != "darwin" else [])
    device = pick_device(devices)
    verdict = cached_verdict(device.key, model) if device else None
    if forced:
        state = "forced"
    elif sys.platform not in ("win32", "linux"):
        state = "not-applicable"
    elif not whispercpp_available():
        state = "unavailable"
    elif device is None:
        state = "no-vulkan-device"
    elif verdict is None:
        state = "pending"
    else:
        state = "measured"
    return {
        "state": state,
        "forced_backend": forced,
        "vulkan_devices": [
            {"name": d.name, "type": d.device_type} for d in devices
        ],
        "candidate_device": device.name if device else None,
        "verdict": asdict(verdict) if verdict else None,
        "speedup": verdict.speedup if verdict else None,
    }


# ---------------------------------------------------------------------------
# The race
# ---------------------------------------------------------------------------

_probe_thread: threading.Thread | None = None


def start_background_probe(model: str) -> bool:
    """Race the backends in the background if this device has no verdict yet.

    Returns True if a race was started. Safe to call more than once; only one
    race runs at a time.
    """
    global _probe_thread
    if _probe_thread is not None and _probe_thread.is_alive():
        return False
    backend, verdict, devices = decide(model)
    if forced_backend() or verdict is not None:
        return False
    device = pick_device(devices)
    if device is None:
        return False

    def _run() -> None:
        try:
            result = run_race(device, model)
            store_verdict(result)
            logger.warning(
                "WHISPER BACKEND MEASURED: device=%s model=%s winner=%s "
                "whisper.cpp=%s ms faster-whisper=%s ms (%s) — applies at the next start",
                device.name, model, result.winner,
                _fmt(result.whispercpp_ms), _fmt(result.faster_whisper_ms), result.reason,
            )
        except Exception as exc:  # pragma: no cover - the thread must not escape
            logger.warning("backend probe failed (%s); staying on faster-whisper", exc)

    _probe_thread = threading.Thread(target=_run, name="whisper-backend-probe", daemon=True)
    _probe_thread.start()
    logger.info("racing whisper backends on %s in the background", device.name)
    return True


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f}"


def run_race(device: VulkanDevice, model: str) -> Verdict:
    """Time both backends on the probe sample. Always returns a verdict.

    Each arm runs as a subprocess: a broken Vulkan driver is one of the things
    this is trying to find out about, and in process it would take the sidecar
    with it.
    """
    wcpp = _run_arm(BACKEND_WHISPERCPP, model)
    fw = _run_arm(BACKEND_FASTER_WHISPER, model)

    if fw is None:
        # Nothing to compare against, and faster-whisper is the fallback: if it
        # cannot run the probe, whisper.cpp is not the thing to blame.
        reason = "faster-whisper arm failed; not switching on one number"
        winner = BACKEND_FASTER_WHISPER
    elif wcpp is None:
        reason = "whisper.cpp arm failed to run on this device"
        winner = BACKEND_FASTER_WHISPER
    elif wcpp < fw:
        reason = f"whisper.cpp {fw / wcpp:.2f}x faster on this device"
        winner = BACKEND_WHISPERCPP
    else:
        reason = f"whisper.cpp {wcpp / fw:.2f}x slower on this device"
        winner = BACKEND_FASTER_WHISPER

    return Verdict(
        winner=winner,
        device_key=device.key,
        device_name=device.name,
        model=model,
        whispercpp_ms=wcpp,
        faster_whisper_ms=fw,
        reason=reason,
        probed_at=time.time(),
    )


def _run_arm(backend: str, model: str) -> float | None:
    """Time one backend out of process. None if it could not be measured."""
    import subprocess

    cmd = [
        sys.executable, "-m", "engine.transcription.backend_probe",
        "--arm", backend, "--model", model, "--reps", str(PROBE_REPS),
    ]
    env = dict(os.environ)
    env["SERMONSYNC_PROBE_ARM"] = "1"
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=ARM_TIMEOUT_S, env=env, cwd=_package_root(),
        )
    except Exception as exc:
        logger.warning("probe arm %s could not run (%s)", backend, exc)
        return None
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        logger.warning(
            "probe arm %s failed (%s)", backend, stderr[-1] if stderr else f"exit {proc.returncode}"
        )
        return None
    try:
        return float(json.loads(proc.stdout.decode("utf-8", "replace"))["median_ms"])
    except Exception as exc:
        logger.warning("probe arm %s returned unusable output (%s)", backend, exc)
        return None


def _package_root() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


# ---------------------------------------------------------------------------
# Arm entry point (runs as `python -m engine.transcription.backend_probe`)
# ---------------------------------------------------------------------------

def _time_arm(backend: str, model: str, reps: int) -> float:
    audio = probe_sample()
    if backend == BACKEND_WHISPERCPP:
        from engine.transcription.whispercpp_server import WhisperCppEngine
        engine = WhisperCppEngine.load([model])
    else:
        from engine.transcription.whisper_engine import FasterWhisperEngine
        engine = FasterWhisperEngine.load([model])
    # One rung, no temperature fallback. The sample is synthetic, so both
    # backends' compression/entropy and logprob checks fail on it and both
    # would retry — but not the same number of times, and not on the same
    # criterion (zlib ratio against token entropy). Timing a single pass of
    # each is the comparison the race is actually trying to make.
    single_rung = [0.0]
    try:
        # One warm-up pass that is not timed: the first call pays for lazily
        # built kernels and a cold cache on both backends.
        engine.transcribe(audio, language="en", temperature=single_rung)
        times = []
        for _ in range(reps):
            started = time.perf_counter()
            engine.transcribe(audio, language="en", temperature=single_rung)
            times.append((time.perf_counter() - started) * 1000.0)
        return statistics.median(times)
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()


def _main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="time one Whisper backend")
    parser.add_argument(
        "--arm", required=True, choices=[BACKEND_WHISPERCPP, BACKEND_FASTER_WHISPER]
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--reps", type=int, default=PROBE_REPS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    median = _time_arm(args.arm, args.model, args.reps)
    print(json.dumps({"backend": args.arm, "model": args.model, "median_ms": median}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
