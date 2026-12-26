"""Bridge that translates between the NuvoNet Adapter and a HA media player."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable

from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from . import capabilities as caps_mod
from .const import (
    BTN_NEXT,
    BTN_OK,
    BTN_PLAYPAUSE,
    BTN_PREV,
    MODE_IDLE,
    MODE_PAUSED,
    MODE_PLAYING,
)
from .nna_protocol import (
    NNAEvent,
    NNAProtocol,
    cmd_dispinfo,
    cmd_displines,
    cmd_smenu,
    cmd_smenuitem,
    cmd_sname,
    cmd_sfavitem,
    cmd_sfavorites,
    cmd_zone_menu,
    cmd_zone_menuitem,
    cmd_zone_msg,
)

_LOGGER = logging.getLogger(__name__)

# Top-level menu item IDs (declared in identify(), max 10 per spec §2.2)
ITEM_QUEUE = 1
ITEM_SHUFFLE = 2
ITEM_REPEAT = 3
ITEM_PLAYLISTS = 4

# Transport button code → media_player service
TRANSPORT_SVC = {BTN_PREV: "media_previous_track",
                  BTN_NEXT: "media_next_track"}

# Zone-menu IDs we assign to submenus (0 = exit, 0xFFFFFFFF = top level)
MENU_QUEUE = 1
MENU_PLAYLISTS = 4
MENU_TOP = 0xFFFFFFFF

# Menu hierarchy for the pad's back button (MENUREQ up=1 asks for the
# parent of the currently displayed menu; verified on hardware 2026-12-22:
# ignoring these left the pad stuck in the submenu with no way out).
MENU_PARENT = {MENU_QUEUE: MENU_TOP, MENU_PLAYLISTS: MENU_TOP}

# LMS CLI status tags used by pysqueezebox 0.14 (include playlist_loop)
LMS_STATUS_TAGS = "acdIKlNorTuxQ"

REPEAT_CYCLE = ("off", "all", "one")

LMS_QUERY_TIMEOUT = 2.0        # s to wait for an LMS query_result change
FAVORITES_WAIT_TIMEOUT = 180   # s to wait for the target entity to appear

# On-screen feedback messages (spec §3.12 MSG) after top-level menu actions
SHUFFLE_MSG = "Shuffling songs..."
REPEAT_MSGS = {
    "off": "Repeat is off...",
    "all": "Repeating all songs...",
    "one": "Repeating current song...",
}
MAX_BLOCK = 20  # spec §3.14: ≤20 items per menu block


class NuvoBridge:
    """Translates NNA source events ↔ HA media player state.

    NNA → HA:  keypad buttons → media_player service calls
    HA → NNA:  state/metadata changes → DISPINFO + DISPLINES
    """

    def __init__(self, hass: HomeAssistant, protocol: NNAProtocol,
                 source_num: int, target_player: str,
                 source_name: str = "Home Assistant", status=None):
        self._hass = hass
        self._protocol = protocol
        self._s = source_num
        self._target = target_player
        self._name = source_name[:16]  # spec §3.7: max 16 chars
        self._status = status
        self._unsub_state: Callable[[], None] | None = None
        self._unsub_loaded: Callable[[], None] | None = None
        self._last_metadata: dict = {}
        self._last_state: str | None = None
        # Identity of the currently-tracked song (see _track_sig); used to
        # detect track changes so the NNA position counter resets to 0.
        self._last_track_sig: tuple | None = None
        self._last_btn_sig: tuple | None = None
        self._last_btn_time: float = 0.0
        # (zone, menuid) -> {"items": [(itemid, label)], "desc": str}
        self._menus: dict[tuple[int, int], dict] = {}
        self._fav_count: int = 0
        self._fav_refresh_task: asyncio.Task | None = None
        self._redeclare_task: asyncio.Task | None = None
        # Mirror of the declared NNA favorites: [{"id": int, "name": str,
        # "url": str}] — id == the FAVORITESITEM id we announced
        self._favorites: list[dict] = []
        # Detect the target player's platform (e.g. "squeezebox") so we can
        # use integration-specific services (queue browsing) when available.
        # Done here (not start()) because identify() runs before start().
        entry = er.async_get(hass).async_get(self._target)
        self._target_platform: str | None = entry.platform if entry else None
        # Target-player capabilities (§20.2): drive which menu items are
        # declared. Re-resolved on every target state change; if the menu
        # signature changes, the source menu is re-declared live.
        self._caps = caps_mod.resolve(hass, self._target, self._target_platform)
        self._caps_sig = self._caps.signature()
        # NNA event dispatch table (event type → handler)
        self._event_handlers: dict[str, Callable] = {
            "button": self._handle_button,
            "menu_req": self._handle_menu_request,
            "menu_active": self._handle_menu_active,
            "favorite": self._handle_favorite,
            "ok": self._handle_ack,
        }
        # Fresh-content fetchers for zone submenus (menuid → fetcher)
        self._menu_fetchers: dict[int, Callable] = {
            MENU_QUEUE: self._fetch_queue_snapshot,
            MENU_PLAYLISTS: self._fetch_playlists_snapshot,
        }

    def _top_menu_items(self) -> list[tuple[int, str]]:
        """Top-level menu items the target player actually supports.

        Graceful degradation rule (plan §20): capabilities the selected
        player lacks are simply not offered — never a dead menu entry.
        """
        c = self._caps
        items: list[tuple[int, str]] = []
        if c.queue:
            items.append((ITEM_QUEUE, "Queue"))
        if c.shuffle:
            items.append((ITEM_SHUFFLE, "Shuffle"))
        if c.repeat:
            items.append((ITEM_REPEAT, "Repeat"))
        if c.playlists:
            items.append((ITEM_PLAYLISTS, "Playlists"))
        return items

    async def start(self) -> None:
        """Wire up event listeners on the HA side."""

        _LOGGER.info(
            "Target player %s platform: %s",
            self._target, self._target_platform,
        )

        # 1. Watch for state changes on the target media player
        #    (synchronous helper; returns an unsubscribe callable)
        self._unsub_state = async_track_state_change_event(
            self._hass,
            self._target,
            self._on_player_state_change,
        )

        # Seed the track identity from the current player state so the
        # first state-change event after (re)connect isn't mistaken for a
        # new song (which would reset the pad's elapsed counter mid-track).
        state = self._hass.states.get(self._target)
        self._last_track_sig = (
            self._track_sig(state.attributes) if state is not None else None
        )

        _LOGGER.info(
            "Bridge started: source %d → %s", self._s, self._target
        )

    async def stop(self) -> None:
        """Unsubscribe HA event listeners."""
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        if self._fav_refresh_task is not None:
            self._fav_refresh_task.cancel()
            self._fav_refresh_task = None

    # ── NNA → HA: handle keypad events ───────────────────────
    async def handle_nna_event(self, event: NNAEvent) -> None:
        """Dispatch a routed NNA event (coordinator guarantees this
        bridge's source number; ping/restart/version are link-level and
        handled by the coordinator)."""

        handler = self._event_handlers.get(event.type)
        if handler is None:
            _LOGGER.debug("Ignoring NNA event type %r: %s", event.type, event.raw)
            return
        await handler(event)

    async def _handle_menu_active(self, event: NNAEvent) -> None:
        """Invalidate this zone's cached menu snapshots when the pad
        leaves its menu, so the next open fetches fresh LMS content
        (otherwise snapshots went stale for the whole HA session)."""
        if not event.data.get("exit"):
            return  # menu kept alive; nothing to do
        zone = event.zone
        stale = [k for k in self._menus if zone is None or k[0] == zone]
        for key in stale:
            del self._menus[key]
        _LOGGER.debug(
            "Control pad exited menu; invalidated %d cached menu snapshot(s)",
            len(stale),
        )

    async def _handle_ack(self, event: NNAEvent) -> None:
        _LOGGER.debug("NNA ack: #OK")

    async def _handle_button(self, event: NNAEvent) -> None:
        """Translate a Nuvo keypad button press into an HA service call."""
        btn = event.data["button"]
        zone = event.zone
        action = event.data["action"]  # 0=DOWNUP, 1=DOWN, 2=UP

        # Real FWv1.08 hardware never sends action=0: every press arrives
        # as a DOWN (1) + UP (2) pair. Act on DOWNUP/DOWN only, so each
        # physical press fires exactly one service call.
        if action not in (0, 1):
            return

        # The NNA sometimes delivers the same event twice (e.g. both
        # "#Z2S2BUTTON1,..." and "#Z2S2BUTTONTWO1,..." in the same ms).
        # Collapse exact duplicates arriving within 250 ms.
        sig = (btn, event.data["menuid"], event.data["itemid"],
               event.data["itemindex"])
        now = time.monotonic()
        if sig == self._last_btn_sig and now - self._last_btn_time < 0.25:
            _LOGGER.debug("Suppressing duplicate button event: %s", sig)
            return
        self._last_btn_sig = sig
        self._last_btn_time = now

        _LOGGER.info(
            "Button %s (zone %d) → %s", btn, zone, self._target
        )

        if btn == BTN_OK:
            # OK button: select the highlighted menu item; the
            # menuid/itemid/itemindex from the event say which [1].
            menuid = event.data.get("menuid", 0)
            itemid = event.data.get("itemid", 0)
            itemindex = event.data.get("itemindex", 0)
            _LOGGER.info(
                "OK: menu=%d item=%d index=%d", menuid, itemid, itemindex
            )
            await self._handle_menu_selection(menuid, itemid, itemindex, zone)
            return

        # Transport buttons → media_player service. Play/pause toggles
        # based on the current player state; prev/next are fixed.
        if btn == BTN_PLAYPAUSE:
            state = self._hass.states.get(self._target)
            svc = ("media_pause"
                   if state and state.state == MediaPlayerState.PLAYING
                   else "media_play")
        else:
            svc = TRANSPORT_SVC.get(btn)
        if svc is None:
            _LOGGER.warning("Unknown button code %s", btn)
            return
        await self._hass.services.async_call(
            MP_DOMAIN, svc, {"entity_id": self._target}, blocking=False,
        )

    # ── HA → NNA: watch media player state/metadata ─────────
    async def _on_player_state_change(
        self, event: Event
    ) -> None:
        """Push updated metadata to the NNA when the player changes state."""
        new_state = event.data.get("new_state")

        # Capability re-resolution (§20.2 rule 2): menu items are offered
        # only while the selected player supports them; runs even when the
        # entity was removed (new_state None → all capabilities False).
        await self._refresh_capabilities()

        if new_state is None:
            return

        state_str = new_state.state
        attributes = new_state.attributes

        # New-song detection: the NNA extrapolates elapsed time from the
        # position field of DISPINFO; position=0xFFFFFFFF ("ignore") never
        # resets it, so the pad's elapsed counter ran on across track
        # changes. Force position=0 whenever the track identity changes.
        track_sig = self._track_sig(attributes)
        new_track = track_sig != self._last_track_sig
        self._last_track_sig = track_sig

        # Debounce: skip if nothing meaningful changed
        if (not new_track
                and state_str == self._last_state
                and self._metadata_sig(attributes) == self._last_metadata):
            return

        self._last_state = state_str
        self._last_metadata = self._metadata_sig(attributes)

        # Position: 0 on a new track (resets the pad's elapsed counter);
        # 0xFFFFFFFF = keep/ignore otherwise [1]
        await self._protocol.send_batch(
            self._display_cmds(state_str, attributes,
                               0 if new_track else 0xFFFFFFFF)
        )
        _LOGGER.debug(
            "Pushed metadata to NNA: state=%s album=%r artist=%r title=%r",
            state_str,
            attributes.get("media_album_name"), attributes.get("media_artist"),
            attributes.get("media_title"),
        )

    def _display_cmds(self, state_str: str | None, attrs: dict,
                      position: int) -> list[str]:
        """Build the DISPINFO + DISPLINES pair for one player snapshot.

        `position`: 0 resets the pad's elapsed counter (new track),
        0xFFFFFFFF = keep/ignore [1]. Shared by state-change push and
        identify() so both render the pad identically.
        """
        mode = self._map_mode(state_str)
        duration = (attrs.get("media_duration") or 0) * 10  # → 10ths [1]
        title = attrs.get("media_title") or ""
        artist = attrs.get("media_artist") or ""
        album = attrs.get("media_album_name") or ""
        track_no = attrs.get("media_track") or self._track_position(attrs)
        return [
            cmd_dispinfo(self._s, duration, position, mode),
            cmd_displines(
                self._s, 2, 2, 1,
                f"{track_no}" if track_no else " ",
                artist or album or title or " ",
                album or " ",
                title or " ",
            ),
        ]

    def _map_mode(self, state_str: str | None) -> int:
        if state_str == MediaPlayerState.PLAYING:
            return MODE_PLAYING
        if state_str == MediaPlayerState.PAUSED:
            return MODE_PAUSED
        return MODE_IDLE

    @staticmethod
    def _track_position(attrs: dict) -> str:
        """Derive an 'N of M' track position from media_content_id.

        Some players (e.g. nemere_net) encode the queue in
        media_content_id as JSON: {"index": N, "urls": [...]}, with a
        0-based index into the (possibly shuffled) queue.
        """
        raw = attrs.get("media_content_id")
        if not isinstance(raw, str) or not raw.startswith("{"):
            return ""
        try:
            content = json.loads(raw)
        except ValueError:
            return ""
        if not isinstance(content, dict):
            return ""
        index = content.get("index")
        if not isinstance(index, int):
            return ""
        urls = content.get("urls")
        total = len(urls) if isinstance(urls, list) else 0
        return f"{index + 1} of {total}" if total else f"{index + 1}"

    def _metadata_sig(self, attrs: dict) -> dict:
        """Fingerprint the metadata fields that matter for the NNA display."""
        return {
            "title": attrs.get("media_title"),
            "artist": attrs.get("media_artist"),
            "album": attrs.get("media_album_name"),
        }

    @staticmethod
    def _track_sig(attrs: dict) -> tuple:
        """Identity of the currently playing song (for track-change detection).

        media_content_id alone is not enough: some players repeat the same
        content id for every queue position, and two consecutive songs can
        share title/artist. The tuple covers both.
        """
        return (
            attrs.get("media_content_id"),
            attrs.get("media_title"),
            attrs.get("media_artist"),
        )

    # ── Source identification (initial connect + after RESTART) ──
    async def identify(self) -> None:
        """Send the per-source identification sequence [1] (spec §3.2/§4.0).

        The link-level `*SNUMBERS` declaration is sent once by the
        coordinator (LinkCoordinator.identify_all), not here. Must also
        run on initial connect: the real NNA only sends #RESTART after a
        source has been deemed dead (missed ping), so without an
        identify-on-connect the NNA never learns this source exists and
        keypads show "no source connected".
        """
        _LOGGER.info("Identifying to NNA as source %d", self._s)

        s = self._s
        name = self._name

        # Read current player state to seed the initial metadata
        state = self._hass.states.get(self._target)
        attrs = state.attributes if state else {}

        # Adaptive top-level menu: only items the target player supports
        # (plan §20.2). Empty → declare a zero-item menu, not a dead one.
        menu_items = self._top_menu_items()

        cmds = [
            # 1. Source name (max 16 chars) [1]
            cmd_sname(s, name),

            # 2. Top-level menu items (max 10) [1]
            cmd_smenu(s, len(menu_items)),
            *[cmd_smenuitem(s, item_id, 1, 0, label)
              for item_id, label in menu_items],

            # 3. Initial track status + metadata display [1]
            *self._display_cmds(
                state.state if state else None, attrs, 0xFFFFFFFF
            ),
        ]

        await self._protocol.send_batch(cmds)

        # Favorites (NNA-native FAVORITES mechanism) mirror the LMS
        # *favorites* list (OPML: streams etc.) — deliberately not the same
        # as the "Playlists" menu above (LMS m3u playlists). The LMS entity
        # may not be loaded yet during HA startup, so if nothing was
        # declared, re-try once the target player appears.
        count = await self._declare_favorites()
        if count == 0 and self._lms_available():
            self._schedule_favorites_refresh()

    async def _declare_favorites(self) -> int:
        """Declare LMS favorites (the OPML mix) as keypad favorites.

        These are deliberately NOT the same as the LMS *playlists* menu:
        LMS favorites are a separate OPML-backed list of streams/playlists
        (what e.g. the phone clients show as "Favorites"), while the
        top-level "Playlists" menu mirrors LMS m3u playlists.

        The FAVORITES count command is *always* sent (even count=0) so
        the NNA-side declaration matches this bridge's list: a stale NNA
        list (e.g. favorites declared while the target player was online,
        query empty after an HA restart) would otherwise leave dead
        favorite buttons on the keypad → "Unknown favorite id" warnings.
        """
        favs: list[dict] = []
        if self._lms_available():
            favs = await self._fetch_favorites_snapshot()
        self._fav_count = len(favs)
        self._favorites = favs
        cmds = [cmd_sfavorites(self._s, len(favs), *[0] * 6)]
        cmds += [cmd_sfavitem(self._s, f["id"], 1, 0, f["name"])
                 for f in favs]
        await self._protocol.send_batch(cmds)
        if favs:
            _LOGGER.info("Declared %d favorite(s) (LMS favorites)", len(favs))
        return len(favs)

    def _schedule_favorites_refresh(self) -> None:
        """Retry the favorite declaration once the target entity appears."""
        if self._fav_refresh_task is not None:
            return
        self._fav_refresh_task = self._hass.async_create_background_task(
            self._wait_for_target_then_declare(),
            name="nuvo_source_favorites",
        )

    async def _wait_target_event(self, timeout: float,
                                  match: Callable) -> bool:
        """True if a target state change matching `match(new_state)`
        arrives within `timeout` (event-driven; replaces sleep-polling)."""
        arrived: asyncio.Future = asyncio.get_running_loop().create_future()

        def _watch(event) -> None:
            if not arrived.done() and match(event.data.get("new_state")):
                arrived.set_result(None)

        unsub = async_track_state_change_event(
            self._hass, [self._target], _watch
        )
        try:
            await asyncio.wait_for(arrived, timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            unsub()

    async def _wait_for_target_then_declare(self) -> None:
        """Wait (event-driven) for the target player to appear, then
        declare favorites."""
        if self._hass.states.get(self._target) is None:
            if not await self._wait_target_event(
                FAVORITES_WAIT_TIMEOUT, lambda st: st is not None
            ):
                _LOGGER.warning(
                    "Target player %s never appeared; no favorites declared",
                    self._target,
                )
                return
        await asyncio.sleep(5)  # let the entity settle
        await self._declare_favorites()

    # ── Menu handling ────────────────────────────────────────
    async def _handle_menu_request(self, event: NNAEvent) -> None:
        """Serve a menu to the Nuvo keypad on request [1]."""
        zone = event.zone
        menuid = event.data["menuid"]
        location = event.data["location"]
        itemindex = event.data["itemindex"]
        up = event.data.get("up", 0)

        if up == 1:
            # Parent-menu request: the Control Pad's back button. Serve the
            # parent menu so the pad can step back out of the level
            # (spec §3.14: "parent menu of the current menu is being
            # requested"). Previously ignored — hardware showed the pad then
            # gets stuck in the submenu with no way out but selecting.
            await self._serve_parent_menu(zone, menuid)
            return

        if menuid == MENU_TOP:
            await self._respond_menu_block(
                zone, MENU_TOP, 0, 0, self._top_menu_items(), desc="HA Menu",
            )
            return

        fetcher = self._menu_fetchers.get(menuid)
        if fetcher is not None:
            snap = self._menus.get((zone, menuid))
            if snap is None:
                # No snapshot (e.g. menu re-opened after reload): rebuild
                snap = await fetcher()
                if zone is not None:
                    self._menus[(zone, menuid)] = snap
            await self._respond_menu_block(
                zone, menuid, location, itemindex,
                snap["items"], desc=snap["desc"],
            )
            return

        _LOGGER.warning(
            "MENUREQ for unknown menuid %s (zone %s) - serving empty",
            menuid, zone,
        )
        await self._respond_menu_block(zone, menuid, 0, 0, [], desc="")

    async def _serve_parent_menu(self, zone: int | None, menuid: int) -> None:
        """Respond to a parent-menu request (the Control Pad's back button).

        The pad asks for the parent of the menu it currently shows
        (MENUREQ up=1, spec §3.14). Hardware showed that ignoring these
        leaves the pad stuck in the submenu with no way out except
        selecting an item (or waiting out the ~30 s menu timeout).
        """
        if menuid == MENU_TOP:
            # Back pressed in the top-level menu: leave the menu entirely
            # (spec §3.14: menuid=0 → "Control Pad will exit the menu
            # completely").
            _LOGGER.info("Back from top-level menu → exit menu (zone %s)", zone)
            if zone is not None:
                await self._protocol.send(
                    cmd_zone_menu(self._s, zone, 0, 0, 0, 0, 0, 0, 0, "")
                )
            return
        parent = MENU_PARENT.get(menuid)
        if parent is None:
            _LOGGER.warning(
                "Parent-menu request for unknown menu %s (zone %s) - "
                "serving top level", menuid, zone,
            )
            parent = MENU_TOP
        _LOGGER.info("Back from menu %s → serving parent %s (zone %s)",
                     menuid, parent, zone)
        await self._respond_menu_block(
            zone, parent, 0, 0, self._top_menu_items(), desc="HA Menu",
        )

    async def _handle_menu_selection(self, menuid: int, itemid: int,
                                      itemindex: int,
                                      zone: int | None) -> None:
        """Handle OK button press in a menu context."""
        _LOGGER.info(
            "Menu selection: menu=%d item=%d index=%d",
            menuid, itemid, itemindex,
        )

        if menuid == MENU_TOP:
            # Close the pad menu first: the Control Pad otherwise keeps the
            # menu on screen until its own ~30 s inactivity timeout (verified
            # on hardware for queue, shuffle and repeat selections).
            if itemid == ITEM_QUEUE:
                await self._open_menu(zone, MENU_QUEUE)
            elif itemid == ITEM_SHUFFLE:
                await self._exit_zone_menu(zone)
                ok = await self._toggle_shuffle()
                if ok:
                    await self._send_msg(zone, SHUFFLE_MSG)
            elif itemid == ITEM_REPEAT:
                await self._exit_zone_menu(zone)
                mode = await self._cycle_repeat()
                if mode:
                    await self._send_msg(zone, REPEAT_MSGS.get(mode, ""))
            elif itemid == ITEM_PLAYLISTS:
                await self._open_menu(zone, MENU_PLAYLISTS)
            else:
                _LOGGER.warning("Unknown top-level menu item %d", itemid)
        elif menuid == MENU_QUEUE:
            # Queue submenu: itemid is the 1-based queue position.
            await self._exit_zone_menu(zone)
            await self._jump_queue(itemid - 1)
        elif menuid == MENU_PLAYLISTS:
            await self._exit_zone_menu(zone)
            await self._play_playlist(itemid)
        else:
            _LOGGER.warning("OK in unknown menu %d (item %d)", menuid, itemid)

    async def _exit_zone_menu(self, zone: int | None) -> None:
        """Make the Control Pad leave its menu immediately (spec §3.14:
        a Z{z}MENU with menuid=0 exits the menu completely)."""
        if zone is None:
            return
        _LOGGER.debug("Zone %s: forcing menu exit", zone)
        await self._protocol.send(
            cmd_zone_menu(self._s, zone, 0, 0, 0, 0, 0xFFFF, 0, 0, "")
        )

    # ── Top-level menu actions ───────────────────────────────
    async def _send_msg(self, zone: int | None, msg: str) -> None:
        """Show a text message on the Control Pad (spec §3.12)."""
        if not msg:
            return
        z = 0 if zone is None else zone
        _LOGGER.info("Zone message (zone %s): %r", z, msg)
        await self._protocol.send(cmd_zone_msg(self._s, z, msg))

    async def _call_mp(self, service: str, data: dict,
                       cap: str | None = None) -> bool:
        """Call a media_player service (blocking). On failure, optionally
        hide the named capability and return False (§20.2 rule 3: feedback
        messages are sent only after success, never optimistically)."""
        try:
            await self._hass.services.async_call(
                MP_DOMAIN, service,
                {"entity_id": self._target, **data},
                blocking=True,
            )
            return True
        except Exception as exc:
            _LOGGER.warning(
                "%s failed on %s (%s) — hiding %s menu item",
                service, self._target, exc, cap or service,
            )
            if cap is not None:
                self._mark_capability(cap, False)
            return False

    async def _toggle_shuffle(self) -> bool:
        """Toggle shuffle; True only on a successful service call."""
        state = self._hass.states.get(self._target)
        current = bool(state.attributes.get("shuffle", False)) if state else False
        _LOGGER.info("Shuffle: %s -> %s", current, not current)
        return await self._call_mp(
            "shuffle_set", {"shuffle": not current}, cap="shuffle"
        )

    async def _cycle_repeat(self) -> str | None:
        """Cycle the repeat mode; return the new mode name, or None if the
        service call failed (item then gets hidden)."""
        state = self._hass.states.get(self._target)
        current = "off"
        if state is not None:
            val = state.attributes.get("repeat")
            if val is not None:
                current = str(getattr(val, "value", val)).lower()
        if current not in REPEAT_CYCLE:
            current = "off"
        nxt = REPEAT_CYCLE[(REPEAT_CYCLE.index(current) + 1) % len(REPEAT_CYCLE)]
        _LOGGER.info("Repeat: %s -> %s", current, nxt)
        if await self._call_mp("repeat_set", {"repeat": nxt}, cap="repeat"):
            return nxt
        return None

    def _mark_capability(self, name: str, value: bool) -> None:
        """Record a failed capability and re-declare the menu without it
        (graceful degradation, plan §20.2 rule 3)."""
        setattr(self._caps, name, value)
        self._caps_sig = self._caps.signature()
        self._schedule_menu_redeclare()

    async def _refresh_capabilities(self) -> None:
        """Re-resolve target capabilities on state changes (§20.2 rule 2).

        If the menu-affecting signature changed, re-declare the source
        menu live so unsupported items disappear / supported ones appear.
        """
        caps = caps_mod.resolve(self._hass, self._target,
                                self._target_platform)
        if caps.signature() == self._caps_sig:
            return
        _LOGGER.info(
            "Target %s capabilities changed: %s -> %s",
            self._target, self._caps_sig, caps.signature(),
        )
        self._caps = caps
        self._caps_sig = caps.signature()
        await self._redeclare_menu()

    async def _redeclare_menu(self) -> None:
        """Re-send the source-level menu declaration (S{s}MENU + items).

        Hardware verification item (§18.5/M2): whether FWv1.08 accepts
        mid-session menu re-declaration; if not, fall back to re-identify.
        """
        items = self._top_menu_items()
        cmds = [cmd_smenu(self._s, len(items))]
        cmds += [cmd_smenuitem(self._s, item_id, 1, 0, label)
                 for item_id, label in items]
        try:
            await self._protocol.send_batch(cmds)
        except Exception:
            _LOGGER.debug("Menu re-declaration failed", exc_info=True)

    def _schedule_menu_redeclare(self) -> None:
        """Debounce menu re-declarations behind a background task."""
        if self._redeclare_task is not None and not self._redeclare_task.done():
            return
        self._redeclare_task = self._hass.async_create_background_task(
            self._redeclare_menu(), name="nuvo_source_redeclare_menu",
        )

    # ── LMS-specific menu actions (queue / playlists) ───────
    def _lms_available(self) -> bool:
        if self._target_platform == "squeezebox":
            return True
        _LOGGER.warning(
            "LMS-only action ignored: target %s platform is %s",
            self._target, self._target_platform,
        )
        return False

    async def _lms_call(self, service: str, command: str,
                        parameters: list[str] | None = None) -> None:
        """Call a squeezebox integration service (call_method/call_query)."""
        if not self._lms_available():
            return
        data: dict = {"entity_id": self._target, "command": command}
        if parameters:
            data["parameters"] = parameters
        try:
            await self._hass.services.async_call(
                "squeezebox", service, data, blocking=True,
            )
        except Exception:
            _LOGGER.exception(
                "squeezebox.%s failed: command=%r parameters=%r",
                service, command, parameters,
            )

    async def _lms_query(self, command: str,
                          parameters: list[str]) -> object:
        """Run squeezebox.call_query and return the query_result attribute.

        The integration stores query results in the entity's `query_result`
        state attribute; the state write is asynchronous, so wait for the
        attribute to actually change (event-driven, with a timeout).
        """
        state = self._hass.states.get(self._target)
        before = state.attributes.get("query_result") if state else None
        await self._lms_call("call_query", command, parameters)
        if await self._wait_target_event(
            LMS_QUERY_TIMEOUT,
            lambda st: st is not None
            and st.attributes.get("query_result") != before,
        ):
            state = self._hass.states.get(self._target)
            return state.attributes.get("query_result") if state else None
        return before

    @staticmethod
    def _first_loop(res) -> list:
        """Return the first `*_loop` list value in an LMS query result."""
        if not isinstance(res, dict):
            return []
        for key, val in res.items():
            if key.endswith("_loop") and isinstance(val, list):
                return val
        return []

    async def _fetch_queue_snapshot(self) -> dict:
        """Snapshot the LMS queue: [(1-based position, title)]."""
        res = await self._lms_query(
            "status", ["0", "999", f"tags:{LMS_STATUS_TAGS}"],
        )
        items = [
            (i + 1, str((track.get("title") or track.get("url") or "?"))[:40])
            for i, track in enumerate(self._first_loop(res))
            if isinstance(track, dict)
        ]
        if not items:
            items = [(0, "(queue empty)")]
        return {"items": items, "desc": "Queue"}

    async def _fetch_favorites_snapshot(self) -> list[dict]:
        """Snapshot LMS favorites (the OPML mix: streams, playlists, etc).

        LMS query: command "favorites", args ["items", count, offset,
        want_url:1]. Entries with isaudio=1 are playable streams;
        hasitems=1 marks playlist folders.
        """
        res = await self._lms_query(
            "favorites", ["items", "0", "20", "want_url:1"],
        )
        _LOGGER.debug("favorites query raw: %r", res)
        favs: list[dict] = []
        for i, entry in enumerate(self._first_loop(res)):
            if not isinstance(entry, dict):
                continue
            is_audio = entry.get("isaudio") in (1, "1")
            has_items = entry.get("hasitems") in (1, "1")
            if not is_audio and not has_items:
                continue
            name = entry.get("name") or entry.get("title") or "?"
            url = entry.get("url") or ""
            favs.append({
                "id": i + 1,  # our own 1-based ids; mirrored in FAVORITESITEM
                "name": str(name)[:40],
                "url": str(url),
                "hasitems": has_items,
            })
        return favs[:20]

    async def _fetch_playlists_snapshot(self) -> dict:
        """Snapshot LMS saved playlists: [(playlist_id, name)]."""
        res = await self._lms_query("playlists", ["0", "20"])
        items: list[tuple[int, str]] = []
        for i, entry in enumerate(self._first_loop(res)):
            if not isinstance(entry, dict):
                continue
            # LMS "playlists" query returns {'id': N, 'playlist': name}
            pid = entry.get("playlist_id", entry.get("id"))
            try:
                pid = int(pid)
            except (TypeError, ValueError):
                pid = i + 1
            name = (entry.get("playlist") or entry.get("playlist_name")
                    or entry.get("name")) or "?"
            items.append((pid, str(name)[:40]))
        if not items:
            items = [(0, "(no saved playlists)")]
        return {"items": items, "desc": "Playlists"}

    async def _open_menu(self, zone: int | None, menuid: int) -> None:
        """Fetch a fresh submenu snapshot from LMS and serve it to the pad."""
        if not self._lms_available():
            return
        snap = await self._menu_fetchers[menuid]()
        if zone is not None:
            self._menus[(zone, menuid)] = snap
        _LOGGER.info("Menu %d: %d items", menuid, len(snap["items"]))
        await self._respond_menu_block(
            zone, menuid, 0, 0, snap["items"], desc=snap["desc"],
        )

    async def _jump_queue(self, index: int) -> None:
        """Jump the LMS queue to a 0-based track position."""
        if index < 0:
            _LOGGER.warning("Invalid queue index %d", index)
            return
        if not self._lms_available():
            return
        _LOGGER.info("Queue jump -> index %d", index)
        await self._lms_call("call_method", "playlist", ["index", str(index)])

    async def _play_playlist(self, playlist_id: int) -> None:
        """Load an LMS saved playlist into the queue and play it."""
        if playlist_id <= 0:
            return
        if not self._lms_available():
            return
        _LOGGER.info("Play playlist id=%d", playlist_id)
        await self._lms_call(
            "call_method", "playlistcontrol",
            ["cmd:load", f"playlist_id:{playlist_id}"],
        )

    # ── Zone menu block serving (spec §3.14) ────────────────
    async def _respond_menu_block(self, zone: int | None, menuid: int,
                                   location: int, itemindex: int,
                                   items: list[tuple[int, str]],
                                   desc: str) -> None:
        """Send the Z{z}MENU header + the requested block of items."""
        total = len(items)
        if total == 0:
            first = 0
        elif location == 1:  # last block
            first = max(0, total - MAX_BLOCK)
        elif location in (2, 3):  # block starting/ending at itemindex
            idx = max(0, min(itemindex, total - 1))
            first = idx if location == 2 else max(0, idx - MAX_BLOCK + 1)
        else:  # location 0: first block
            first = 0
        block = items[first:first + MAX_BLOCK]

        cmds = [
            cmd_zone_menu(
                self._s, zone, menuid, 0, 0,
                total, 0xFFFF, first, len(block), desc,
            ),
        ]
        for item_id, label in block:
            cmds.append(
                cmd_zone_menuitem(self._s, zone, item_id, 1, 0, label)
            )
        await self._protocol.send_batch(cmds)

    async def _handle_favorite(self, event: NNAEvent) -> None:
        """Handle favorite selection from the keypad [1].

        Favorites mirror the LMS *favorites* list (OPML: streams, etc.),
        declared at identify() with our own 1-based ids (see
        _fetch_favorites_snapshot). Selecting one plays its URL.
        """
        fav_id = event.data["favoriteid"]
        fav = next((f for f in self._favorites if f["id"] == fav_id), None)
        if fav is None:
            _LOGGER.warning("Unknown favorite id %d", fav_id)
            return
        _LOGGER.info("Favorite %d (%s) selected", fav_id, fav["name"])
        if fav["url"]:
            await self._hass.services.async_call(
                MP_DOMAIN, "play_media",
                {
                    "entity_id": self._target,
                    "media_content_id": fav["url"],
                    "media_content_type": "music",
                },
                blocking=False,
            )
        else:
            _LOGGER.warning(
                "Favorite %r has no playable URL (playlist folder?)", fav
            )
