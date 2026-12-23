"""Target-player capability resolution (plan §20.2).

Policy: every exposed function degrades gracefully — capabilities the
selected media_player does not support are simply *not offered* (menu
items hidden), never an error and never a dead menu entry.

Detection is attribute/state-based rather than brand-based, so any
integration works; the platform string is only a fast path.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


@dataclass
class Capabilities:
    """What the selected target media_player supports."""

    shuffle: bool = False
    repeat: bool = False
    queue: bool = False        # queue browsing + jump (LMS)
    playlists: bool = False    # saved-playlist menu (LMS)
    favorites: bool = False    # play_media URL favorites (LMS OPML)
    prev_next: bool = False    # physical buttons: guarded, log-only

    def signature(self) -> tuple:
        return (
            self.shuffle, self.repeat, self.queue,
            self.playlists, self.favorites, self.prev_next,
        )


def resolve(hass: HomeAssistant, entity_id: str,
            platform: str | None) -> Capabilities:
    """Resolve capabilities of the target media_player.

    Entity not in the state machine yet (cold start) → fall back to the
    platform heuristic so LMS targets keep their full menus immediately;
    attribute-based detection takes over once the entity appears and the
    bridge re-resolves (§20.2 rule 2).
    """
    lms = platform == "squeezebox"
    state = hass.states.get(entity_id)
    if state is None:
        return Capabilities(
            shuffle=lms, repeat=lms, queue=lms,
            playlists=lms, favorites=lms, prev_next=lms,
        )

    attrs = state.attributes
    return Capabilities(
        shuffle="shuffle" in attrs,
        repeat="repeat" in attrs,
        # M1: queue/playlist browsing is LMS-shaped (plan §20.3 notes
        # other brands may gain browse support later via SUPPORT_BROWSE_MEDIA)
        queue=lms,
        playlists=lms,
        favorites=lms,
        # Physical transport buttons cannot be hidden; guarded service
        # calls catch failures instead (plan §20.2 rule 3)
        prev_next=True,
    )
