"""Sensor entities for the Nuvo NuvoNet Source Bridge.

Provides a shared status holder (connection + firmware) and two sensor
entities exposed per config entry.
"""
from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class NuvoStatus:
    """Mutable connection state for one config entry.

    Owned by the integration; the protocol layer pushes connection
    changes in, the bridge pushes firmware version in, sensors read.
    """

    def __init__(self) -> None:
        self.connected = False
        self.firmware: str | None = None
        self._updaters: list = []

    def add_updater(self, updater) -> None:
        self._updaters.append(updater)

    def remove_updater(self, updater) -> None:
        if updater in self._updaters:
            self._updaters.remove(updater)

    def set_connected(self, connected: bool) -> None:
        if self.connected != connected:
            self.connected = connected
            for updater in self._updaters:
                updater()

    def set_firmware(self, firmware: str | None) -> None:
        if self.firmware != firmware:
            self.firmware = firmware
            for updater in self._updaters:
                updater()


class _NuvoSensorBase(SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self, entry: ConfigEntry, status: NuvoStatus, name: str,
        unique_suffix: str,
    ) -> None:
        self._entry = entry
        self._status = status
        self._attr_name = name
        self._attr_unique_id = f"{entry.entry_id}-{unique_suffix}"
        status.add_updater(self.schedule_update_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        self._status.remove_updater(self.schedule_update_ha_state)

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=self._entry.title,
            manufacturer="Nuvo",
            model="NuvoNet Adapter (source bridge)",
        )


class NuvoConnectionSensor(_NuvoSensorBase):
    """Connection state of the NNA serial link."""

    def __init__(self, entry: ConfigEntry, status: NuvoStatus) -> None:
        super().__init__(entry, status, "Connection", "connection")
        self._attr_icon = "mdi:connection"

    @property
    def native_value(self) -> str:
        return "connected" if self._status.connected else "disconnected"

    @property
    def icon(self) -> str:
        return "mdi:connection" if self._status.connected else "mdi:connection-off"

    @property
    def entity_category(self):
        return EntityCategory.DIAGNOSTIC


class NuvoFirmwareSensor(_NuvoSensorBase):
    """NNA firmware version (from the #VER response)."""

    def __init__(self, entry: ConfigEntry, status: NuvoStatus) -> None:
        super().__init__(entry, status, "NNA firmware", "firmware")
        self._attr_icon = "mdi:chip"

    @property
    def native_value(self) -> str:
        return self._status.firmware or "unknown"

    @property
    def entity_category(self):
        return EntityCategory.DIAGNOSTIC


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    from .coordinator import LinkCoordinator
    status: NuvoStatus = hass.data[DOMAIN][entry.entry_id].status
    async_add_entities([
        NuvoConnectionSensor(entry, status),
        NuvoFirmwareSensor(entry, status),
    ])