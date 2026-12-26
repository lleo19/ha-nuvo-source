"""Nuvo NuvoNet Source Bridge integration for Home Assistant."""
from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_SERIAL_PORT,
    CONF_SOURCE_NUMBER,
    CONF_SOURCES,
    DOMAIN,
)
from .coordinator import LinkCoordinator
from .sensor import NuvoStatus

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

IMPORTANCE_MAP = {"info": 0, "warning": 1, "error": 2, "flash": 3}

SERVICE_SEND_ZONE_MESSAGE = "send_zone_message"

SERVICE_ZONE_MESSAGE_SCHEMA = vol.Schema({
    vol.Required("zone"): vol.All(vol.Coerce(int), vol.Range(min=0, max=20)),
    vol.Required("message"): cv.string,
    vol.Optional("importance", default="info"): vol.In(list(IMPORTANCE_MAP)),
})


def _entry_sources(entry: ConfigEntry) -> list[dict]:
    """Extract the multisource list from an entry.

    Source of truth: `entry.options` (written by the options flow, plan
    §24) takes precedence over `entry.data` (written by the config flow).
    """
    sources = entry.options.get(CONF_SOURCES) or entry.data.get(CONF_SOURCES)
    if not sources:
        raise ConfigEntryNotReady(
            "Config entry has no sources configured; remove and re-add it"
        )
    return list(sources)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    port = entry.data[CONF_SERIAL_PORT]
    sources = _entry_sources(entry)

    # Sanity: source numbers unique and within 1-6
    nums = [s[CONF_SOURCE_NUMBER] for s in sources]
    if len(set(nums)) != len(nums) or any(n < 1 or n > 6 for n in nums):
        raise ConfigEntryNotReady(f"Invalid source numbers in entry: {nums}")

    status = NuvoStatus()
    coordinator = LinkCoordinator(hass, port, sources, status)

    try:
        await coordinator.start()
    except Exception as err:
        raise ConfigEntryNotReady(
            f"Cannot connect to NuvoNet Adapter on {port}: {err}"
        ) from err

    # Store for services / diagnostics / unload
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Register services
    _register_services(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _register_services(hass: HomeAssistant) -> None:
    """Expose custom services for zone messages, etc."""
    if hass.services.has_service(DOMAIN, SERVICE_SEND_ZONE_MESSAGE):
        return

    async def send_zone_message(service_call: ServiceCall) -> None:
        zone = service_call.data["zone"]
        message = service_call.data["message"]
        importance = IMPORTANCE_MAP.get(
            service_call.data.get("importance", "info"), 0
        )

        entries = hass.data.get(DOMAIN, {})
        if not entries:
            _LOGGER.warning("send_zone_message: no nuvo_source entries loaded")
            return

        for entry_id, coordinator in entries.items():
            try:
                await coordinator.send_zone_msg(zone, message, importance)
            except Exception:
                _LOGGER.exception(
                    "send_zone_message: failed to send via entry %s", entry_id
                )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_ZONE_MESSAGE,
        send_zone_message,
        schema=SERVICE_ZONE_MESSAGE_SCHEMA,
    )


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS
    )
    if unload_ok:
        coordinator: LinkCoordinator | None = hass.data.get(
            DOMAIN, {}
        ).pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.stop()
    return unload_ok
