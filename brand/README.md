# SermonSync brand mark — "Pure Light"

A point of light (bottom left) throws a beam in the four Foursquare colours onto a screen, and the
colours carry on across it. It echoes the launch sequence: point of light, then the lit screen.
No text, Bible or cross on the screen.

## Two drawings — keep them separate

| File | Use |
| --- | --- |
| `icon.svg` | 44 px and up. Stained-glass panes, coloured screen. |
| `icon-small.svg` | 32 px and below. Light, beam, plain cream screen. |

The panes turn to mush below 44 px, which is why the small drawing exists. If these are ever
regenerated, redraw both — do not scale one source down to cover the other.

## Files

- `icon.svg`, `icon-small.svg` — the two icon drawings
- `header-on-dark.svg`, `header-on-light.svg` — mark plus wordmark lockup
- `one-colour-black.svg`, `one-colour-white.svg` — single-colour versions
- `app-icon-1024.png` — the 1024 px master the application icons were rendered from

The shipped application icons live in `src-tauri/icons/` and are listed in `tauri.conf.json`.
`public/favicon.svg` is `icon-small.svg`, because a browser tab draws it at 16–32 px.

**`icon.icns` is padded and `icon.ico` fills its frame, on purpose.** macOS expects an icon inset
inside the Dock's grid; Windows expects the artwork to fill. They are supposed to differ — do not
"correct" one to match the other.

## Colours

- Foursquare: Cross Red `#A61B24`, Dove Yellow `#F8D562`, Cup Blue `#4251A3`, Crown Purple `#795EBC`
- Background `#441475` / `#1B1438`, dark lines `#120B24`, light `#FFF3D0`
- Screen panes: `#E0767A`, `#FFE48F`, `#92A2E6`, `#C3AEF2`
- Wordmark: "Sermon" Inter 600, "Sync" Inter 400. On dark, white + `#F8D562`; on light, `#161528` + `#4251A3`.

## Not done yet

The application UI is still `#7b2ff7` purple and the launch-screen wordmark still uses lavender for
"Sync". Bringing the interface palette in line with these colours is its own piece of work; this
folder and the application icons are all that have changed.
