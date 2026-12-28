"""The verse that is currently live, held in the sidecar (SS-088).

The overlay page (and any future sidecar-side target) learns about a verse
through a `output_state` broadcast on /ws/audio. A browser source reconnects
whenever OBS reloads it, mid-service and without warning, and a target that
only ever hears about *changes* comes back blank until the operator happens to
send the next verse. So the sidecar keeps the current state and serves it from
`GET /api/output/live`: the page reads it on connect and is correct
immediately.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger("sermonsync.output")

#: WS event carrying the whole live state. One event covers show and clear so
#: a client has exactly one code path and the payload matches the REST state.
EVENT_TYPE = "output_state"


class LiveVerse:
    """A verse on its way to an output target."""

    def __init__(
        self,
        reference: str,
        text: str,
        version: str = "",
        verse_end: Optional[int] = None,
    ) -> None:
        self.reference = reference
        self.text = text
        self.version = version
        self.verse_end = verse_end
        self.shown_at = time.time()

    def as_dict(self) -> dict:
        return {
            "reference": self.reference,
            "text": self.text,
            "version": self.version,
            "verse_end": self.verse_end,
            "shown_at": self.shown_at,
        }


class OverlayLiveState:
    """Single source of truth for "what is live" on the sidecar side."""

    def __init__(self) -> None:
        self._live: Optional[LiveVerse] = None
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    def show(
        self,
        reference: str,
        text: str,
        version: str = "",
        verse_end: Optional[int] = None,
    ) -> dict:
        self._live = LiveVerse(reference, text, version, verse_end)
        self._revision += 1
        return self.as_payload()

    def clear(self) -> dict:
        self._live = None
        self._revision += 1
        return self.as_payload()

    def as_payload(self) -> dict[str, Any]:
        return {
            "type": EVENT_TYPE,
            "live": self._live.as_dict() if self._live else None,
            "revision": self._revision,
        }


_state = OverlayLiveState()


def get_live_state() -> OverlayLiveState:
    return _state
