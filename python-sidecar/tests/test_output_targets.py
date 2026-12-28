"""SS-088: the output layer's sidecar half — live state and the overlay page."""

from __future__ import annotations

import re

import pytest
from engine.output.live_state import EVENT_TYPE, OverlayLiveState, get_live_state
from engine.output.overlay_page import TEST_VERSE, parse_options, render_overlay
from fastapi.testclient import TestClient
from main import app
from ws_hub import manager

LONG_VERSE = (
    "Therefore I say to you, do not worry about your life, what you will eat or what "
    "you will drink; nor about your body, what you will put on. Is not life more than "
    "food and the body more than clothing? Look at the birds of the air, for they "
    "neither sow nor reap nor gather into barns; yet your heavenly Father feeds them. "
    "Are you not of more value than they?"
)


@pytest.fixture
def client():
    reset = get_live_state()
    reset.clear()
    yield TestClient(app)
    reset.clear()


@pytest.fixture
def broadcasts():
    """Capture what the hub fans out, the way the SS-072 recorder does."""
    seen: list[dict] = []
    manager.add_listener(seen.append)
    yield seen
    manager.remove_listener(seen.append)


# --- live state ------------------------------------------------------------

def test_show_and_clear_move_the_live_state():
    state = OverlayLiveState()
    assert state.as_payload() == {"type": EVENT_TYPE, "live": None, "revision": 0}

    payload = state.show("John 3:16", "For God so loved the world", "NKJV")
    assert payload["live"]["reference"] == "John 3:16"
    assert payload["live"]["text"] == "For God so loved the world"
    assert payload["live"]["version"] == "NKJV"
    assert payload["live"]["verse_end"] is None
    assert payload["revision"] == 1

    cleared = state.clear()
    assert cleared["live"] is None
    assert cleared["revision"] == 2


def test_a_range_keeps_its_last_verse():
    state = OverlayLiveState()
    payload = state.show("Luke 6:13", "And when it was day", "NKJV", verse_end=16)
    assert payload["live"]["verse_end"] == 16


def test_show_broadcasts_and_clear_broadcasts(client, broadcasts):
    client.put("/api/output/live", json={
        "reference": "Romans 8:28", "text": "And we know", "version": "NKJV",
    })
    client.delete("/api/output/live")

    assert [event["type"] for event in broadcasts] == [EVENT_TYPE, EVENT_TYPE]
    assert broadcasts[0]["live"]["reference"] == "Romans 8:28"
    assert broadcasts[1]["live"] is None


def test_a_reconnecting_target_can_read_the_current_verse(client):
    """A browser source reloads mid-service; it must not come back blank."""
    client.put("/api/output/live", json={
        "reference": "Psalms 27:1", "text": "The LORD is my light", "version": "NKJV",
    })

    recovered = client.get("/api/output/live").json()
    assert recovered["live"]["reference"] == "Psalms 27:1"
    assert recovered["live"]["text"] == "The LORD is my light"
    # And a reconnect after a clear recovers the cleared state, not the verse.
    client.delete("/api/output/live")
    assert client.get("/api/output/live").json()["live"] is None


def test_the_ws_endpoint_registers_a_client_for_the_fan_out(client):
    before = manager.client_count
    with client.websocket_connect("/ws/audio") as socket:
        assert socket.receive_json() == {"type": "ack", "message": "connected"}
        assert manager.client_count == before + 1


# --- the overlay page's URLs ------------------------------------------------

def test_overlay_urls_name_the_loopback_and_the_test_pattern(client):
    urls = client.get("/api/output/overlay").json()
    assert urls["path"] == "/overlay"
    assert urls["local_url"].endswith("/overlay")
    assert urls["test_url"].endswith("/overlay?test=1")
    # The LAN address is absent on a machine with no route, and never loopback.
    assert urls["lan_address"] is None or not urls["lan_address"].startswith("127.")
    # Honest about the bind: the sidecar listens on loopback, so a LAN URL is
    # reported for later, not promised now.
    assert urls["lan_reachable"] is False


# --- query-string options ---------------------------------------------------

def test_defaults():
    options = parse_options({})
    assert options == {
        "size": 44, "align": "flex-end", "maxwidth": 80,
        "theme": "light", "ref": True, "version": True, "test": False,
    }


@pytest.mark.parametrize(
    ("align", "justify"),
    [("bottom", "flex-end"), ("centre", "center"), ("center", "center"),
     ("top", "flex-start"), ("TOP", "flex-start"), ("sideways", "flex-end")],
)
def test_align_option(align, justify):
    assert parse_options({"align": align})["align"] == justify


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("64", 64), ("64px", 64), ("0", 10), ("9999", 200), ("", 44), ("huge", 44)],
)
def test_size_option_is_clamped_not_rejected(raw, expected):
    """Churches type these by hand into OBS; a typo must not 400 the page."""
    assert parse_options({"size": raw})["size"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("50", 50), ("50%", 50), ("5", 10), ("400", 100), ("wide", 80)],
)
def test_maxwidth_option_is_clamped(raw, expected):
    assert parse_options({"maxwidth": raw})["maxwidth"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"), [("light", "light"), ("dark", "dark"), ("purple", "light")],
)
def test_theme_option(raw, expected):
    assert parse_options({"theme": raw})["theme"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("off", False), ("0", False), ("false", False), ("no", False),
     ("on", True), ("1", True), ("true", True)],
)
def test_ref_and_version_options(raw, expected):
    assert parse_options({"ref": raw})["ref"] is expected
    assert parse_options({"version": raw})["version"] is expected


def test_options_reach_the_document(client):
    page = client.get("/overlay?size=72&align=top&maxwidth=55&theme=dark&ref=off&version=off").text
    assert "font-size: 72px" in page
    assert "justify-content: flex-start" in page
    assert "max-width: 55%" in page
    assert "#0b0d10" in page          # dark text
    assert '"showRef": false' in page
    assert '"showVersion": false' in page


# --- the page itself --------------------------------------------------------

def test_the_page_is_genuinely_transparent(client):
    page = client.get("/overlay").text
    assert "html, body { background: transparent !important;" in page
    # Nothing may paint a background anywhere: a single opaque rule turns the
    # whole browser source black over the church's video.
    declared = re.findall(r"background:\s*([^;]+);", page)
    opaque = [value for value in declared if not value.startswith("transparent")]
    assert opaque == [], opaque
    assert "background-color" not in page


def test_the_page_fades_and_shrinks_long_verses_rather_than_scrolling(client):
    page = client.get("/overlay").text
    assert "transition: opacity 180ms" in page
    assert "overflow: hidden" in page
    # Shrink-to-fit: a browser source has no reachable scrollbar.
    assert "scrollHeight > limit" in page
    assert "overflow-y: scroll" not in page


def test_the_page_updates_over_the_websocket_and_never_polls(client):
    page = client.get("/overlay").text
    assert "/ws/audio" in page
    assert 'data.type === "output_state"' in page
    # Recovery is one fetch on connect, not an interval.
    assert "/api/output/live" in page
    assert "setInterval" not in page


def test_the_page_recovers_on_reconnect(client):
    page = client.get("/overlay").text
    assert "socket.onopen" in page and "recover()" in page
    assert "socket.onclose" in page  # with backoff, so OBS reloads reconnect


def test_test_mode_renders_a_sample_verse(client):
    page = client.get("/overlay?test=1").text
    assert TEST_VERSE["reference"] in page
    assert TEST_VERSE["version"] in page
    assert '"test": true' in page


def test_a_long_verse_is_rendered_whole(client):
    """Nothing truncates server-side — the page shrinks it to fit instead."""
    options = parse_options({})
    options_with_long = dict(options)
    page = render_overlay(options_with_long)
    assert "scrollHeight" in page
    # And the live payload carries the whole text, however long.
    state = OverlayLiveState()
    payload = state.show("Matthew 6:25", LONG_VERSE, "NKJV")
    assert payload["live"]["text"] == LONG_VERSE


def test_the_page_is_not_cached_by_a_browser_source(client):
    assert client.get("/overlay").headers["cache-control"] == "no-store"
