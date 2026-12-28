$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$sidecarRoot = Join-Path $root "python-sidecar"
$resourceRoot = Join-Path $root "src-tauri/resources"
$venvPython = Join-Path $sidecarRoot ".build-venv/Scripts/python.exe"

# SS-089: refuse to build without the Silero model, as build-sidecar.sh already
# does. SS-087 added that guard to the bash script only, so the Windows path
# kept the defect it was meant to close: sidecar.spec bundles the model only
# `if _silero.is_file()`, models/ is gitignored, and a bundle built without it
# silently runs the energy VAD instead of Silero v5 -- with no error at build
# time and nothing in the installed app to say which VAD it ended up with.
$sileroModel = Join-Path $sidecarRoot "models/silero_vad.onnx"
if (-not (Test-Path $sileroModel)) {
    Write-Error @"
python-sidecar/models/silero_vad.onnx is missing.
       A bundle built without it falls back to the energy VAD.
       Fetch silero_vad.onnx (v5) from https://github.com/snakers4/silero-vad
       into python-sidecar/models/, or set SILERO_VAD_PATH for a dev run.
"@
    exit 1
}

if (-not (Test-Path $venvPython)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $sidecarRoot ".build-venv")
    } else {
        & python -m venv (Join-Path $sidecarRoot ".build-venv")
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not create the sidecar build environment." }
}

Push-Location $sidecarRoot
try {
    & $venvPython -m pip install --quiet --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "Could not upgrade pip." }
    & $venvPython -m pip install --quiet pyinstaller -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Could not install sidecar build dependencies." }

    foreach ($path in @("build", "dist")) {
        $resolved = Join-Path $sidecarRoot $path
        if (Test-Path $resolved) { Remove-Item -Recurse -Force $resolved }
    }
    & $venvPython -m PyInstaller sidecar.spec --noconfirm --clean
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed to build the sidecar." }
} finally {
    Pop-Location
}

$stagedSidecar = Join-Path $resourceRoot "sidecar"
$stagedWhisper = Join-Path $resourceRoot "whisper"
foreach ($path in @($stagedSidecar, $stagedWhisper)) {
    if (Test-Path $path) { Remove-Item -Recurse -Force $path }
}
New-Item -ItemType Directory -Force -Path $resourceRoot, $stagedWhisper | Out-Null
Copy-Item -Recurse (Join-Path $sidecarRoot "dist/sidecar") $stagedSidecar

& (Join-Path $sidecarRoot ".build-venv/Scripts/python.exe") -c `
    "from huggingface_hub import snapshot_download; import sys; snapshot_download('Systran/faster-whisper-base', cache_dir=sys.argv[1])" `
    $stagedWhisper
if ($LASTEXITCODE -ne 0) { throw "Could not stage the Whisper base model." }

# Both directories are tracked by a .gitkeep placeholder and have their
# contents gitignored, which is what lets `npm run tauri dev` build from a
# fresh clone with no packaging step (the Tauri config maps both as resource
# paths, and a missing directory fails even `cargo check`). Staging wipes the
# directories, so put the placeholders back -- otherwise this script leaves two
# deletions in `git status`, and committing those breaks fresh-clone dev again.
foreach ($keep in @((Join-Path $stagedSidecar ".gitkeep"), (Join-Path $stagedWhisper ".gitkeep"))) {
    if (-not (Test-Path $keep)) { New-Item -ItemType File -Path $keep | Out-Null }
}

Write-Host "Staged Windows sidecar and Whisper base model in src-tauri/resources."
