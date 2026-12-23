"""Fake target media_player entities (M2 L2 harness).

Each profile reproduces the *entity contract* of a real integration as
read from HA core sources (plan/m2_target_contracts.md):

  cast        — dynamic supported_features exactly per the cast integration
               (PLAY_MEDIA/TURN_ON/OFF always; VOLUME unless fixed;
               PAUSE/PLAY/STOP only while media active and app != Lovelace;
               PREV/NEXT only with queue_next; SEEK only with seek;
               never SHUFFLE/REPEAT/SELECT_SOURCE)
  spotify     — SUPPORT_SPOTIFY flag set; shuffle/repeat attributes are
               DROPPED while idle (the real integration's None-when-not-
               currently_playing behavior — finding F1); source_list =
               sorted Connect device names; native browse_media
  unavailable — entity permanently unavailable (exercises the guarded
               service-call path, §20.2 rule 3)

Controlled via the fake_targets.simulate service; inspected via
fake_targets.snapshot.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    RepeatMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import register_entity
from .const import CONF_PROFILES

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """media_player platform: one fake entity per configured profile."""
    async_add_entities([
        FakeTargetEntity(hass, entry, profile)
        for profile in entry.data[CONF_PROFILES]
    ])

# Mirrors spotify/media_player.py SUPPORT_SPOTIFY exactly
SUPPORT_SPOTIFY = (
    MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.REPEAT_SET
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.VOLUME_SET
)

# Mirrors cast/media_player.py's unconditional base flags
SUPPORT_CAST_BASE = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.TURN_ON
)

_NAMES = {
    "cast": "Fake Chromecast",
    "spotify": "Fake Spotify",
    "unavailable": "Fake Unavailable",
}

# Fake Spotify Connect devices for source_list fidelity
_FAKE_DEVICES = ("Kitchen", "Living Room", "Office")


class FakeTargetEntity(MediaPlayerEntity):
    """One fake target media_player emulating a brand profile."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry,
                 profile: str) -> None:
        self._hass = hass
        self._profile = profile
        self._entry = entry
        self._mode = "idle"          # idle | playing | paused | unavailable
        self._app: str | None = None
        self._volume_fixed = False
        self._queue_next = False
        self._seek = False
        self._shuffle = False
        self._repeat = RepeatMode.OFF
        self._volume = 0.3
        self._muted = False
        self._title = "Fake Track"
        self._artist = "Fake Artist"
        self._album = "Fake Album"

        self._attr_unique_id = f"{entry.entry_id}-{profile}"
        self._attr_name = _NAMES.get(profile, f"Fake {profile}")
        self._attr_should_poll = False
        register_entity(hass, profile, self)

    # ── control (fake_targets.simulate) ──────────────────────
    def simulate(self, mode: str = "idle", app: str | None = None,
                 volume_fixed: bool = False, queue_next: bool = False,
                 seek: bool = False, title: str | None = None,
                 artist: str | None = None,
                 album: str | None = None) -> None:
        self._mode = mode
        self._volume_fixed = volume_fixed
        self._queue_next = queue_next
        self._seek = seek
        if app is not None:
            self._app = app
        if title is not None:
            self._title = title
        if artist is not None:
            self._artist = artist
        if album is not None:
            self._album = album
        self._attr_available = self._available
        _LOGGER.info(
            "SIM %s: mode=%s app=%s volume_fixed=%s queue_next=%s seek=%s",
            self._profile, mode, self._app, volume_fixed, queue_next, seek,
        )
        self.async_write_ha_state()

    # ── contract properties ───────────────────────────────────
    @property
    def _content(self) -> bool:
        """True while the fake device has something playing. Spotify's
        shuffle/repeat/media attributes exist only in this state (F1)."""
        return self._mode in ("playing", "paused")

    @property
    def _available(self) -> bool:
        return self._mode != "unavailable"

    @property
    def state(self) -> MediaPlayerState:
        if not self._available:
            return MediaPlayerState.OFF
        if self._mode == "playing":
            return MediaPlayerState.PLAYING
        if self._mode == "paused":
            return MediaPlayerState.PAUSED
        return MediaPlayerState.OFF

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        if not self._available:
            return MediaPlayerEntityFeature(0)
        if self._profile == "spotify":
            f = SUPPORT_SPOTIFY
            if self._volume_fixed:
                f &= ~MediaPlayerEntityFeature.VOLUME_SET
            return f
        if self._profile == "cast":
            f = SUPPORT_CAST_BASE
            if not self._volume_fixed:
                f |= (MediaPlayerEntityFeature.VOLUME_MUTE
                      | MediaPlayerEntityFeature.VOLUME_SET)
            # cast special-cases the Lovelace app to "no media"
            if self._content and self._app != "Lovelace":
                f |= (MediaPlayerEntityFeature.PAUSE
                      | MediaPlayerEntityFeature.PLAY
                      | MediaPlayerEntityFeature.STOP)
                if self._queue_next:
                    f |= (MediaPlayerEntityFeature.PREVIOUS_TRACK
                          | MediaPlayerEntityFeature.NEXT_TRACK)
                if self._seek:
                    f |= MediaPlayerEntityFeature.SEEK
            return f
        return MediaPlayerEntityFeature(0)  # unavailable

    @property
    def shuffle(self) -> bool | None:
        # Spotify drops the attribute while idle (F1); cast never has one
        if self._profile == "spotify" and self._content:
            return self._shuffle
        return None

    @property
    def repeat(self) -> RepeatMode | None:
        if self._profile == "spotify" and self._content:
            return self._repeat
        return None

    @property
    def source_list(self) -> list[str] | None:
        # Spotify: sorted Connect device names (select_source = transfer)
        if self._profile == "spotify" and self._available:
            return sorted(_FAKE_DEVICES)
        return None

    @property
    def app_id(self) -> str | None:
        if self._profile == "cast" and self._content:
            return self._app
        return None

    @property
    def app_name(self) -> str | None:
        if self._profile == "cast" and self._content and self._app:
            return self._app
        return None

    @property
    def media_title(self) -> str | None:
        return self._title if self._content else None

    @property
    def media_artist(self) -> str | None:
        return self._artist if self._content else None

    @property
    def media_album_name(self) -> str | None:
        return self._album if self._content else None

    @property
    def media_content_type(self) -> str | None:
        return "track" if self._content else None

    @property
    def volume_level(self) -> float | None:
        if self._profile == "spotify" or (
            self._profile == "cast" and not self._volume_fixed
        ):
            return self._volume
        return None

    @property
    def is_volume_muted(self) -> bool | None:
        if self._profile == "spotify" or (
            self._profile == "cast" and not self._volume_fixed
        ):
            return self._muted
        return None

    # ── service-backed actions (what our bridge calls) ───────
    def media_play(self) -> None:
        # New-style granular transport services (media_player.media_play etc.)
        _LOGGER.info("CALL %s.media_play", self._profile)
        self._mode = "playing"
        self.async_write_ha_state()

    def media_pause(self) -> None:
        _LOGGER.info("CALL %s.media_pause", self._profile)
        self._mode = "paused"
        self.async_write_ha_state()

    def media_stop(self) -> None:
        _LOGGER.info("CALL %s.media_stop", self._profile)
        self._mode = "idle"
        self.async_write_ha_state()

    async def async_play_media(self, media_type, media_id: str,
                               **kwargs: Any) -> None:
        _LOGGER.info(
            "CALL %s.play_media: type=%s id=%r kwargs=%r",
            self._profile, media_type, media_id, kwargs,
        )
        if self._profile == "spotify":
            # Real integration strips query/fragment from the URI
            media_id = media_id.split("?")[0].split("#")[0]
            enqueue = kwargs.get("enqueue")
            if enqueue is not None and str(enqueue) in ("add", "enqueue"):
                if media_type not in ("track", "episode", "music"):
                    raise ValueError(
                        "Media type is not supported when enqueue is ADD"
                    )
                # add_to_queue equivalent: stay in current mode
                return
            self._mode = "playing"
            self.async_write_ha_state()
            return
        if self._profile == "cast" and media_type == "cast":
            # cast app-launch contract: media_id is a JSON blob
            try:
                app_data = json.loads(media_id)
            except (json.JSONDecodeError, TypeError):
                _LOGGER.error("Invalid JSON in media_content_id")
                raise
            if "app_id" in app_data:
                _LOGGER.info("CALL cast: launching app %s", app_data["app_id"])
            return
        # URL / other: record as playing content
        self._mode = "playing"
        self._title = f"played:{media_id}"[:255]
        self.async_write_ha_state()

    async def async_set_shuffle(self, shuffle: bool) -> None:
        _LOGGER.info("CALL %s.shuffle_set: %s", self._profile, shuffle)
        self._shuffle = shuffle
        self.async_write_ha_state()

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        _LOGGER.info("CALL %s.repeat_set: %s", self._profile, repeat)
        if repeat not in tuple(RepeatMode):
            raise ValueError(f"Unsupported repeat mode: {repeat}")
        self._repeat = repeat
        self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        # Spotify semantics: transfer playback to a Connect device
        _LOGGER.info("CALL %s.select_source: %s (transfer_playback)",
                     self._profile, source)
        if source not in _FAKE_DEVICES:
            raise ValueError(f"Unknown source: {source}")

    async def async_set_volume_level(self, volume: float) -> None:
        _LOGGER.info("CALL %s.volume_set: %.2f", self._profile, volume)
        self._volume = volume
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        _LOGGER.info("CALL %s.mute_volume: %s", self._profile, mute)
        self._muted = mute
        self.async_write_ha_state()

    async def async_browse_media(self, media_content_type=None,
                                 media_content_id=None) -> BrowseMedia:
        if self._profile != "spotify":
            raise NotImplementedError(
                "browse not emulated for this profile"
            )
        _LOGGER.info("CALL spotify.browse_media: type=%s id=%r",
                     media_content_type, media_content_id)
        # Tiny static tree — enough for Phase 3b plumbing tests
        playlists = [
            BrowseMedia(
                title="Fake Playlist 1", media_class="playlist",
                media_content_type="playlist",
                media_content_id="spotify:playlist:fake1",
                can_play=True, can_expand=False,
            ),
            BrowseMedia(
                title="Fake Playlist 2", media_class="playlist",
                media_content_type="playlist",
                media_content_id="spotify:playlist:fake2",
                can_play=True, can_expand=False,
            ),
        ]
        return BrowseMedia(
            title="Browse", media_class="directory",
            media_content_type=None, media_content_id="fake_spotify_root",
            can_play=False, can_expand=True, children=playlists,
        )
