"""The transparent overlay page served at GET /overlay (SS-088).

Target C in the middleware-mode spec: a browser source any streaming tool can
point at (OBS, vMix, Resolume, Companion). OBS composites a browser source's
alpha natively, so nothing here is keyed — but that only works if *no* element
paints a background. `html` and `body` are explicitly transparent and no rule
below sets a background colour; a stray `background: #000` anywhere turns the
whole frame black over the video, which is the one failure mode of this page.

The markup is a Python string rather than a data file on purpose: the release
sidecar is PyInstaller-frozen, and a template file would have to be declared as
a bundled resource and found again at runtime under three different layouts
(dev, onedir on Linux, externalBin elsewhere). A string is bundled with the
module and cannot go missing.
"""

from __future__ import annotations

import json
from typing import Optional

#: The sample `?test=1` paints so a church can position the source dry.
TEST_VERSE = {
    "reference": "John 3:16",
    "text": (
        "For God so loved the world that He gave His only begotten Son, that "
        "whoever believes in Him should not perish but have everlasting life."
    ),
    "version": "NKJV",
    "verse_end": None,
}

_ALIGN = {"bottom": "flex-end", "centre": "center", "center": "center", "top": "flex-start"}
_THEMES = {
    # theme names the *text*, not the background: "light" is light text for
    # dark or busy video, "dark" is dark text for a bright plate.
    "light": {"fg": "#ffffff", "muted": "rgba(255,255,255,0.78)", "shadow": "rgba(0,0,0,0.85)"},
    "dark": {"fg": "#0b0d10", "muted": "rgba(11,13,16,0.72)", "shadow": "rgba(255,255,255,0.8)"},
}

_SIZE_MIN = 10
_SIZE_MAX = 200
_SIZE_DEFAULT = 44
_MAXWIDTH_MIN = 10
_MAXWIDTH_MAX = 100
_MAXWIDTH_DEFAULT = 80


def _clamp_int(raw: Optional[str], default: int, low: int, high: int) -> int:
    """Query strings are typed by hand into OBS — never 400 on a typo."""
    try:
        value = int(float(str(raw).strip().rstrip("%").rstrip("px")))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _flag(raw: Optional[str], default: bool) -> bool:
    if raw is None:
        return default
    return str(raw).strip().lower() not in ("0", "off", "false", "no", "")


def parse_options(params: dict) -> dict:
    """Read the documented query string into a settled options dict."""
    align = str(params.get("align", "bottom")).strip().lower()
    theme = str(params.get("theme", "light")).strip().lower()
    return {
        "size": _clamp_int(params.get("size"), _SIZE_DEFAULT, _SIZE_MIN, _SIZE_MAX),
        "align": _ALIGN.get(align, "flex-end"),
        "maxwidth": _clamp_int(
            params.get("maxwidth"), _MAXWIDTH_DEFAULT, _MAXWIDTH_MIN, _MAXWIDTH_MAX
        ),
        "theme": theme if theme in _THEMES else "light",
        "ref": _flag(params.get("ref"), True),
        "version": _flag(params.get("version"), True),
        "test": _flag(params.get("test"), False),
    }


def render_overlay(options: dict) -> str:
    """Build the overlay document for an already-parsed options dict."""
    palette = _THEMES[options["theme"]]
    config = {
        "size": options["size"],
        "align": options["align"],
        "maxwidth": options["maxwidth"],
        "showRef": options["ref"],
        "showVersion": options["version"],
        "test": options["test"],
        "testVerse": TEST_VERSE,
    }
    return _TEMPLATE % {
        "config": json.dumps(config),
        "fg": palette["fg"],
        "muted": palette["muted"],
        "shadow": palette["shadow"],
        "size": options["size"],
        "align": options["align"],
        "maxwidth": options["maxwidth"],
    }


# %(…)s placeholders only; every literal % in the CSS/JS below is doubled.
_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>SermonSync overlay</title>
<style>
  /* The whole point of this page. Nothing below may set a background. */
  html, body { background: transparent !important; margin: 0; padding: 0;
               width: 100%%; height: 100%%; overflow: hidden; }
  #stage {
    display: flex; flex-direction: column; justify-content: %(align)s;
    align-items: center; width: 100%%; height: 100%%;
    box-sizing: border-box; padding: 4vh 3vw;
    font-family: "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif;
  }
  #verse {
    /* The chosen size lives here, not on #text, so the reference line's
       em-relative size scales with it. */
    font-size: %(size)spx;
    max-width: %(maxwidth)s%%; text-align: center; color: %(fg)s;
    opacity: 0; transition: opacity 180ms ease-out;
    /* Legibility over bright video without a plate behind the text: a tight
       dark rim plus a soft drop. A background would break transparency. */
    text-shadow:
      0 0 2px %(shadow)s, 0 0 2px %(shadow)s,
      0 2px 10px %(shadow)s, 0 1px 2px %(shadow)s;
  }
  #verse.visible { opacity: 1; }
  #text { font-size: 1em; line-height: 1.28; font-weight: 600;
          margin: 0 0 0.4em; }
  #meta { font-size: 0.42em; letter-spacing: 0.08em; text-transform: uppercase;
          font-weight: 700; color: %(muted)s; margin: 0; }
  #meta.hidden, #version.hidden, #reference.hidden { display: none; }
  #version::before { content: " · "; }
</style>
</head>
<body>
<div id="stage">
  <div id="verse">
    <p id="text"></p>
    <p id="meta"><span id="reference"></span><span id="version"></span></p>
  </div>
</div>
<script>
(function () {
  var CONFIG = %(config)s;
  var verseEl = document.getElementById("verse");
  var textEl = document.getElementById("text");
  var metaEl = document.getElementById("meta");
  var refEl = document.getElementById("reference");
  var versionEl = document.getElementById("version");
  var stageEl = document.getElementById("stage");
  var current = null;
  var fadeTimer = null;

  if (!CONFIG.showRef) refEl.classList.add("hidden");
  if (!CONFIG.showVersion) versionEl.classList.add("hidden");

  /* Long verses shrink to fit rather than scroll: a browser source has no
     scrollbar anyone can reach, so text that overflows is simply lost. Step
     down from the chosen size until the block fits the frame. */
  function fit() {
    var limit = stageEl.clientHeight - (stageEl.clientHeight * 0.1);
    var size = CONFIG.size;
    verseEl.style.fontSize = size + "px";
    var guard = 0;
    while (verseEl.scrollHeight > limit && size > 10 && guard < 200) {
      size = size - 1;
      verseEl.style.fontSize = size + "px";
      guard += 1;
    }
  }

  function paint(live) {
    current = live;
    if (fadeTimer) { clearTimeout(fadeTimer); fadeTimer = null; }
    if (!live) {
      verseEl.classList.remove("visible");
      return;
    }
    var reference = live.reference || "";
    if (live.verse_end) reference = reference + "-" + live.verse_end;
    textEl.textContent = live.text || "";
    refEl.textContent = reference;
    versionEl.textContent = live.version || "";
    if (!CONFIG.showVersion || !live.version) versionEl.classList.add("hidden");
    else versionEl.classList.remove("hidden");
    var hasMeta = (CONFIG.showRef && reference) ||
                  (CONFIG.showVersion && live.version);
    metaEl.classList.toggle("hidden", !hasMeta);
    /* Fade out, swap, fade in — short enough that a verse change does not
       feel sluggish to an operator watching the stream. */
    verseEl.classList.remove("visible");
    fadeTimer = setTimeout(function () {
      fit();
      verseEl.classList.add("visible");
    }, 60);
  }

  window.addEventListener("resize", function () { if (current) fit(); });

  if (CONFIG.test) {
    paint(CONFIG.testVerse);
    return;
  }

  function apply(payload) {
    if (!payload) return;
    var live = payload.live || null;
    var same = current && live && current.reference === live.reference &&
               current.text === live.text && current.version === live.version;
    if (same) return;
    paint(live);
  }

  function recover() {
    fetch("/api/output/live")
      .then(function (r) { return r.json(); })
      .then(apply)
      .catch(function () { /* the socket will carry the next change */ });
  }

  var socket = null;
  var retry = 500;
  function connect() {
    try {
      socket = new WebSocket(
        (location.protocol === "https:" ? "wss://" : "ws://") +
        location.host + "/ws/audio"
      );
    } catch (err) {
      setTimeout(connect, retry);
      return;
    }
    socket.onopen = function () { retry = 500; recover(); };
    socket.onmessage = function (event) {
      var data;
      try { data = JSON.parse(event.data); } catch (err) { return; }
      if (data && data.type === "output_state") apply(data);
    };
    socket.onclose = function () {
      retry = Math.min(retry * 2, 8000);
      setTimeout(connect, retry);
    };
    socket.onerror = function () { try { socket.close(); } catch (err) {} };
  }
  connect();
})();
</script>
</body>
</html>
"""
