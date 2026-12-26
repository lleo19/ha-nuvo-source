"""Per-link coordinator: one NNA serial connection, N source bridges.

A config entry declares one serial port and one or more source numbers
(1-6), each mapped to its own target media_player (plan §18). The
coordinator owns the protocol + status, routes NNA events to the bridge
bound to the event's source number, and answers PING exactly once per
link (not once per source).
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from homeassistant.core import HomeAssistant

from .bridge import NuvoBridge
from .const import (
    CONF_SOURCE_NAME,
    CONF_SOURCE_NUMBER,
    CONF_TARGET_PLAYER,
)
from .nna_protocol import (
    NNAEvent,
    NNAProtocol,
    cmd_ping,
    cmd_snumbers,
    cmd_ver,
    cmd_zone_msg,
)
from .sensor import NuvoStatus

_LOGGER = logging.getLogger(__name__)


class LinkCoordinator:
    """Routes NNA events between one serial link and N source bridges."""

    def __init__(self, hass: HomeAssistant, port: str,
                 sources: list[dict], status) -> None:
        self._hass = hass
        self._status = status
        if not sources:
            raise ValueError("LinkCoordinator requires at least one source")
        self._protocol = NNAProtocol(
            port=port, source_number=sources[0][CONF_SOURCE_NUMBER]
        )
        self._bridges: dict[int, NuvoBridge] = {}
        for src in sources:
            num = src[CONF_SOURCE_NUMBER]
            if num in self._bridges:
                raise ValueError(f"Duplicate source number {num} in entry")
            self._bridges[num] = NuvoBridge(
                hass=hass,
                protocol=self._protocol,
                source_num=num,
                target_player=src[CONF_TARGET_PLAYER],
                source_name=src.get(CONF_SOURCE_NAME, "Home Assistant"),
                status=status,
            )
        # NNA event dispatch table (event type → handler)
        self._event_handlers: dict[str, Callable] = {
            "ping": self._event_ping,
            "restart": self._event_restart,
            "fwupdate": self._event_fwupdate,
            "version": self._event_version,
            "button": self._event_source,
            "menu_req": self._event_source,
            "menu_active": self._event_source,
            "favorite": self._event_source,
        }

    @property
    def source_numbers(self) -> list[int]:
        return sorted(self._bridges)

    @property
    def status(self) -> NuvoStatus:
        return self._status

    async def start(self) -> None:
        """Open the link and identify every source."""
        self._protocol.on_status = self._status.set_connected
        await self._protocol.connect(event_cb=self.handle_nna_event)
        await self.identify_all()
        # Wire up per-source HA state watchers (metadata → DISPINFO push).
        # Must run after connect; bridge.start() also seeds the track
        # identity so the first event isn't mistaken for a new song.
        for num in self.source_numbers:
            await self._bridges[num].start()
        # Ask for the NNA firmware version (fills the firmware sensor)
        try:
            await self._protocol.send(cmd_ver())
        except Exception:
            _LOGGER.debug("Could not query NNA version", exc_info=True)

    async def identify_all(self) -> None:
        """Full re-identification: SNUMBERS once, then each source."""
        nums = self.source_numbers
        _LOGGER.info("Identifying sources %s to NNA", nums)
        await self._protocol.send(cmd_snumbers(set(nums)))
        for num in nums:
            await self._bridges[num].identify()

    async def handle_nna_event(self, event: NNAEvent) -> None:
        """Single entry point for all protocol events (plan §18.3)."""
        handler = self._event_handlers.get(event.type)
        if handler is None:
            _LOGGER.debug("Ignoring NNA event type %r: %s", event.type, event.raw)
            return
        await handler(event)

    async def _event_ping(self, event: NNAEvent) -> None:
        # Exactly one *PING per link, regardless of source count
        await self._protocol.send(cmd_ping())

    async def _event_restart(self, event: NNAEvent) -> None:
        await self.identify_all()

    async def _event_fwupdate(self, event: NNAEvent) -> None:
        _LOGGER.info("NNA firmware update in progress")

    async def _event_version(self, event: NNAEvent) -> None:
        payload = event.data.get("payload", "")
        _LOGGER.info("NNA version: %s", payload)
        self._status.set_firmware(payload)

    async def _event_source(self, event: NNAEvent) -> None:
        """Route a per-source event to the bridge bound to its source."""
        bridge = self._bridges.get(event.source) if event.source else None
        if bridge is None:
            _LOGGER.warning(
                "Dropping %s event for unknown source %s (we bridge %s): %s",
                event.type, event.source, self.source_numbers, event.raw,
            )
            return
        await bridge.handle_nna_event(event)

    async def send_zone_msg(self, zone: int, message: str,
                            importance: int = 0) -> None:
        """Send a zone MSG command (any bound source number works)."""
        src = self.source_numbers[0]
        await self._protocol.send(
            cmd_zone_msg(src, zone, message, importance)
        )

    async def stop(self) -> None:
        """Shut down all bridges and the link."""
        for bridge in self._bridges.values():
            await bridge.stop()
        await self._protocol.close()
