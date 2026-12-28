# src-tauri/resources

`media-engine/` is committed. `sidecar/` and `whisper/` are **staged by the build
scripts** (`scripts/build-sidecar.sh`, `scripts/build-sidecar.ps1`) and are empty
in a fresh checkout apart from a `.gitkeep`.

The `.gitkeep` files are not decoration. Tauri resolves every path in
`bundle.resources` when it builds the Rust crate — in `tauri dev` as much as in
`tauri build` — and a missing directory stops the build before it starts:

    resource path `resources\sidecar` doesn't exist

Dev does not need a frozen sidecar (it runs `python-sidecar/main.py` from
source), so before SS-089 a fresh clone simply could not run `npm run tauri dev`
on Windows or macOS at all. Keeping the directories present fixes that.

Staging replaces these directories wholesale, so the placeholders never reach an
installer. A release built *without* staging would otherwise ship an app with no
sidecar, which is why `beforeBundleCommand` runs `scripts/check-sidecar-staged.mjs`
and fails the bundle when the real payload is absent.
