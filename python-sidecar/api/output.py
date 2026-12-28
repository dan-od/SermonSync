"""Output targets: the sidecar's half of the output layer (SS-088).

Two routers live here on purpose.

`router` keeps the house convention — one domain per file, mounted under
`/api/<domain>`. It holds the machine-facing endpoints: the current live verse,
and the URLs a church needs to point a browser source at this machine.

`page_router` has no prefix, because `GET /overlay` is read by a *person*, not
by the app. It gets typed or pasted into an OBS browser source, often on a
different computer, sometimes off a phone screen, and `/overlay?align=top` is a
URL somebody can retype after a mistake where `/api/output/overlay` is not.
"""

from __future__ import annotations

import logging
import os
import socket
from typing import Optional

from engine.output.live_state import get_live_state
from engine.output.overlay_page import parse_options, render_overlay
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from ws_hub import manager as ws_manager

logger = logging.getLogger("sermonsync.output")

router = APIRouter(prefix="/api/output", tags=["output"])
page_router = APIRouter(tags=["output"])


class ShowRequest(BaseModel):
    reference: str
    text: str
    version: str = ""
    verse_end: Optional[int] = None


def _port() -> int:
    return int(os.environ.get("SERMONSYNC_PORT", "8000"))


def lan_address() -> Optional[str]:
    """This machine's address on the LAN, or None when it has no route.

    OBS usually runs on another computer, so `127.0.0.1` is the one address
    that is guaranteed *not* to work for the church. The UDP socket is never
    sent on — connect() only picks the route — and the address it is pointed at
    is TEST-NET-1, which is reserved and unrouteable, so nothing leaves the
    machine either way.

    SS-088: the address is reported, not promised. `main.py` binds uvicorn to
    127.0.0.1, so nothing off this machine can reach it yet, and `lan_reachable`
    below says so rather than handing a church a URL that times out. Opening
    the bind would put an unauthenticated sidecar on a church network — the
    middleware spec names authentication as its own prerequisite — so it is a
    separate piece of work, not a side effect of adding an overlay page.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        address = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()
    if not address or address.startswith("127."):
        return None
    return address


#: The host uvicorn is bound to in `main.py`. Loopback today.
BIND_HOST = "127.0.0.1"


@router.get("/overlay")
def overlay_urls() -> dict:
    """The URLs to paste into a browser source, loopback and LAN."""
    port = _port()
    lan = lan_address()
    return {
        "port": port,
        "path": "/overlay",
        "local_url": f"http://127.0.0.1:{port}/overlay",
        "lan_address": lan,
        "lan_url": f"http://{lan}:{port}/overlay" if lan else None,
        "lan_reachable": BIND_HOST not in ("127.0.0.1", "localhost"),
        "test_url": f"http://127.0.0.1:{port}/overlay?test=1",
    }


@router.get("/live")
def live_state() -> dict:
    """What is live right now. A reconnecting target reads this first."""
    return get_live_state().as_payload()


@router.put("/live")
async def show(req: ShowRequest) -> dict:
    """Make a verse live and tell every connected target."""
    payload = get_live_state().show(req.reference, req.text, req.version, req.verse_end)
    await ws_manager.broadcast_json(payload)
    return payload


@router.delete("/live")
async def clear() -> dict:
    """Clear every target."""
    payload = get_live_state().clear()
    await ws_manager.broadcast_json(payload)
    return payload


@page_router.get("/overlay", response_class=HTMLResponse)
def overlay(request: Request) -> HTMLResponse:
    """The transparent overlay page itself."""
    html = render_overlay(parse_options(dict(request.query_params)))
    # no-store: OBS caches a browser source aggressively, and a church that
    # changes a query-string option should see it on the next refresh.
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
