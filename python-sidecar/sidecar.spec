# PyInstaller spec for the SermonSync Python sidecar (SS-056).
#
# Freezes the FastAPI sidecar into an ONEDIR bundle (no per-launch unpacking)
# at src-tauri/resources/sidecar/, shipped as a Tauri resource and launched by
# src-tauri/src/sidecar.rs.
#
# Build: scripts/build-sidecar.sh
#
# SS-087: this is now every platform's path. macOS was configured for
# `externalBin` (src-tauri/binaries/python-sidecar-<target-triple>), but the
# only file ever placed there was a dev shim, so the resource path replaced
# it; see src-tauri/src/sidecar.rs.

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

datas = [("data/bible.db", "data"), ("data/bible_books.json", "data")]
binaries = []
hiddenimports = []

# SS-087: the Silero v5 ONNX classifier. engine/audio/vad.py resolves it from
# parents[2] of its own __file__, which in a onedir bundle is _internal/, so
# "models" here lands exactly where model_path() looks. Without it every
# frozen build logged `VAD: energy (no Silero model at ...)` and ran the
# energy detector — the thing Silero exists to replace, because energy alone
# cannot separate speech from HVAC and room tone. The file is gitignored, so
# a checkout may not have it; scripts/build-sidecar.sh refuses to build
# without it rather than let a release ship energy VAD in silence.
_silero = Path("models/silero_vad.onnx")
if _silero.is_file():
    datas += [(str(_silero), "models")]

# Collect packages that PyInstaller can't fully trace statically.
# SS-079: mlx_whisper is imported lazily, inside the engine methods, so
# PyInstaller's static analysis never sees it and a frozen macOS sidecar
# shipped without the Metal backend — falling back to faster-whisper on CPU,
# which is the exact regression SS-079 exists to fix. collect_all is wrapped
# below, so Windows and Linux builds (where the requirements marker resolves
# mlx-whisper away) skip it without error. torch stays excluded: it ships
# inside mlx-whisper's dependencies but is only used by its HF checkpoint
# converter, never on the transcription path.
for pkg in ("faster_whisper", "ctranslate2", "chromadb", "uvicorn", "fastapi",
            "sounddevice", "onnxruntime", "mlx", "mlx_whisper"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        # Package not installed in this build env — skip (e.g. optional deps).
        pass

# SS-087: MLX finds its Metal shader library next to the dylib that asks for
# it. collect_all("mlx") puts mlx.metallib under mlx/lib/, but PyInstaller
# hoists libmlx.dylib to the bundle root, so the lookup misses and
# mlx::core::metal::Device::Device() aborts the process — SIGTRAP, exit 133,
# during lifespan startup, with nothing after "Waiting for application
# startup." in the log. Moving it to the root is what makes a frozen macOS
# sidecar reach `backend=mlx-whisper device=metal` instead of dying.
#
# It is *moved*, not copied: the file is 224 MB, and shipping both places puts
# the bundle over a gigabyte for a copy that nothing reads — verified by
# running the frozen sidecar with the root copy alone.
_mlx_spec = importlib.util.find_spec("mlx")
if _mlx_spec and _mlx_spec.submodule_search_locations:
    _metallib = Path(_mlx_spec.submodule_search_locations[0]) / "lib" / "mlx.metallib"
    if _metallib.is_file():
        datas = [
            entry for entry in datas
            if Path(entry[0]).name != "mlx.metallib"
        ]
        datas += [(str(_metallib), ".")]

# uvicorn loads its protocol/loop implementations by string name.
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "torch", "pandas", "IPython", "notebook", "PIL.ImageTk"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="python-sidecar",
    console=True,
    upx=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="sidecar",
)
