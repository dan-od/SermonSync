# Packaging SermonSync

The app needs a Python sidecar, a Bible database, and a Whisper model at runtime. The Tauri build configuration differs by platform.

## Linux RPM

The Linux configuration runs a PyInstaller `onedir` sidecar from Tauri resources. Build and stage it before packaging:

```bash
npm ci
npm run build:sidecar
npm run tauri build -- --config src-tauri/tauri.rpm.conf.json
```

The custom filename matters: Tauri loads `tauri.linux.conf.json` automatically for every Linux build, including CI. The RPM configuration should load only when the build command requests it.

`build:sidecar` creates `src-tauri/resources/sidecar/` and downloads the Whisper base model into `src-tauri/resources/whisper/`. Both directories are generated and ignored by Git. The RPM declares WebKitGTK, PortAudio, and GStreamer codec dependencies for media playback.

## macOS

Same shape as Linux: a PyInstaller `onedir` sidecar loaded from Tauri resources. `tauri.macos.conf.json` is picked up automatically, so no `--config` is needed.

```bash
npm ci
npm run build:sidecar
npm run tauri build
```

`build:sidecar` refuses to run without `python-sidecar/models/silero_vad.onnx`; a bundle built without it falls back to the energy VAD. It stages 837 MB of sidecar and 141 MB of Whisper cache, which Tauri turns into a 1.2 GB `SermonSync.app` and a 688 MB `SermonSync_0.1.0_aarch64.dmg`. 225 MB of the sidecar is `mlx.metallib`.

Verify after launching the built `.app` — not `npm run tauri dev`, which runs the source tree — that the sidecar's log reports both:

```
WHISPER ENGINE LOADED: backend=mlx-whisper model=large-v3-turbo device=metal compute_type=float16
VAD: Silero v5 (...)
```

`backend=faster-whisper`, `device=cpu` or `VAD: energy` in a Mac build means the bundle is wrong, not the machine. SS-087 fixed three such faults: `mlx.metallib` not sitting next to `libmlx.dylib` (which aborts the process with SIGTRAP during startup and logs nothing), the Silero model not being bundled at all, and `main.py` lacking `multiprocessing.freeze_support()`, which made a frozen build run its whole startup twice.

Check `health ok (attempt N)` too, and that N is in the teens: the probe polls `127.0.0.1:8000` unconditionally, so a stale sidecar left over from a dev run or an earlier launch answers it on attempt 1 while the app's own child is still loading — or has died. Clear port 8000 before trusting that line.

**No media engine yet.** `scripts/prepare-media-engine.mjs` has no pinned FFmpeg for macOS, so it warns and skips. The app builds and runs, but video and audio import report `MEDIA_ENGINE_MISSING`. Staging a verified arm64 build is outstanding.

Until SS-087, macOS was configured for `externalBin` at `src-tauri/binaries/python-sidecar-<target-triple>`, and the only file ever placed there was a dev shim that located the repository and ran its source under system `python3` — so no macOS release build ever ran a frozen sidecar. The file is left in place for reference; nothing on the release path reads it.

## Windows

The default Tauri configuration expects a frozen sidecar at `src-tauri/binaries/python-sidecar-<target-triple>.exe`, but the local NSIS build below uses the `onedir` resource path instead. The CI Tauri jobs use placeholder sidecars to check compilation and bundling; they don't produce usable installers. A release build still needs a frozen sidecar, model files, and an install test on each target OS.

## Local Windows bundle

The initial Windows bundle is a local NSIS installer, not a public release. Build it on Windows x64 so PyInstaller produces native Windows binaries:

```powershell
npm ci
npm run build:sidecar:windows
npm run tauri build -- --config src-tauri/tauri.windows.conf.json
```

The sidecar script stages the PyInstaller `onedir` output and Whisper base-model cache under `src-tauri/resources/`. Tauri bundles those resources and the verified Windows media engine; the app starts the sidecar from its resource directory and stores writable state in the current user's app-data directory. The installer is written under `src-tauri/target/release/bundle/nsis/`.

Install and launch the generated installer on the target Windows machine to verify the app and audio-device behavior. This local build is not signed or published.
