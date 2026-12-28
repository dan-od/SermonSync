#!/usr/bin/env bash
# Freezes the Python sidecar (onedir) and stages the Whisper base model.
# Output: src-tauri/resources/{sidecar,whisper}.
#
# SS-087: macOS uses this too. It used to be the Linux RPM's step alone, and
# the macOS release relied on an externalBin that was never anything but a dev
# shim, so a Mac release build has never run a frozen sidecar.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root/python-sidecar"

# SS-087: refuse to build without the Silero model. sidecar.spec only bundles
# it when it is present, and a bundle without it silently runs the energy VAD
# instead — which is how every frozen build so far shipped. models/ is
# gitignored, so a fresh checkout does not have it.
if [ ! -f models/silero_vad.onnx ]; then
  echo "error: python-sidecar/models/silero_vad.onnx is missing." >&2
  echo "       A bundle built without it falls back to the energy VAD." >&2
  echo "       Fetch silero_vad.onnx (v5) from https://github.com/snakers4/silero-vad" >&2
  echo "       into python-sidecar/models/, or set SILERO_VAD_PATH for a dev run." >&2
  exit 1
fi

[ -d .build-venv ] || python3 -m venv .build-venv
.build-venv/bin/pip install --quiet --upgrade pip
.build-venv/bin/pip install --quiet pyinstaller -r requirements.txt

rm -rf build dist
.build-venv/bin/pyinstaller sidecar.spec --noconfirm --clean

out="$root/src-tauri/resources"
rm -rf "$out/sidecar" "$out/whisper"
mkdir -p "$out/whisper"
cp -r dist/sidecar "$out/sidecar"

# Both directories are tracked by a .gitkeep placeholder with their contents
# gitignored, which is what lets `npm run tauri dev` build from a fresh clone
# with no packaging step: the Tauri config maps both as resource paths, and a
# missing directory fails even `cargo check`. The rm -rf above takes the
# placeholders with it, so put them back -- otherwise this script leaves two
# deletions in `git status`, and committing those breaks fresh-clone dev again.
touch "$out/sidecar/.gitkeep" "$out/whisper/.gitkeep"

# Stage the base model once in HF cache layout (download_root-compatible).
.build-venv/bin/python - "$out/whisper" <<'PY'
import sys
from huggingface_hub import snapshot_download
snapshot_download("Systran/faster-whisper-base", cache_dir=sys.argv[1])
PY
# SS-087: huggingface_hub writes its blobs read-only (444). Tauri copies the
# resource tree into target/ preserving the mode, so the second build onwards
# fails trying to overwrite its own staged copy:
#   resources/whisper/blobs/0c/0c4d...  Permission denied (os error 13)
# and the whole bundle step dies with "failed to build app". Staging them
# writable is enough; nothing reads these as a guarantee of immutability.
chmod -R u+w "$out/sidecar" "$out/whisper"

du -sh "$out/sidecar" "$out/whisper"
