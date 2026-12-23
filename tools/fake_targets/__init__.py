"""Entry setup + control services for the fake_targets test harness.

Services (test rig only — see plan/m2_target_contracts.md):
  fake_targets.simulate  — drive a profile's state/mode (the test driver)
  fake_targets.snapshot  — log the exact state/attributes/features each
                           fake entity currently presents (ground truth for
                           what capabilities.py will see)
"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import (
    DOMAIN, CONF_PROFILES, PROFILES, SERVICE_SIMULATE, SERVICE_SNAPSHOT,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["media_player"]

SIMULATE_SCHEMA = vol.Schema({
    vol.Required("profile"): vol.In(list(PROFILES)),
    vol.Optional("mode", default="idle"): vol.In(
        ["idle", "playing", "paused", "unavailable"]
    ),
    # cast: running app id (e.g. "YouTube", "Netflix"); "Lovelace" exercises
    # the special-cased idle behavior; absent → attribute missing
    vol.Optional("app"): cv.string,
    # cast/spotify: VOLUME_CONTROL_TYPE_FIXED equivalent
    vol.Optional("volume_fixed", default=False): cv.boolean,
    # cast: media_status.supports_queue_next / supports_seek
    vol.Optional("queue_next", default=False): cv.boolean,
    vol.Optional("seek", default=False): cv.boolean,
    # metadata shown while "playing"
    vol.Optional("title"): cv.string,
    vol.Optional("artist"): cv.string,
    vol.Optional("album"): cv.string,
})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.data[DOMAIN].get("services"):
        hass.data[DOMAIN]["services"] = True

        async def _sim(call: ServiceCall) -> None:
            await _handle_simulate(hass, call)

        async def _snap(call: ServiceCall) -> None:
            _handle_snapshot(hass)

        hass.services.async_register(
            DOMAIN, SERVICE_SIMULATE, _sim, schema=SIMULATE_SCHEMA,
        )
        hass.services.async_register(DOMAIN, SERVICE_SNAPSHOT, _snap)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data.get(DOMAIN, {}).get("entities", {}).clear()
    return ok


def register_entity(hass: HomeAssistant, profile: str, entity) -> None:
    """Called by FakeTargetEntity to publish itself in the registry."""
    hass.data.setdefault(DOMAIN, {}).setdefault("entities", {})[profile] = entity


async def _handle_simulate(hass: HomeAssistant, call: ServiceCall) -> None:
    entities = hass.data.get(DOMAIN, {}).get("entities", {})
    profile = call.data["profile"]
    ent = entities.get(profile)
    if ent is None:
        _LOGGER.warning(
            "fake_targets.simulate: profile %r not loaded (loaded: %s)",
            profile, sorted(entities),
        )
        return
    ent.simulate(**{k: v for k, v in call.data.items() if k != "profile"})


def _handle_snapshot(hass: HomeAssistant) -> None:
    entities = hass.data.get(DOMAIN, {}).get("entities", {})
    if not entities:
        _LOGGER.warning("fake_targets.snapshot: no entities loaded")
        return
    for profile in sorted(entities):
        ent = entities[profile]
        state = hass.states.get(ent.entity_id)
        if state is None:
            _LOGGER.info("SNAPSHOT %s: <entity gone>", profile)
            continue
        attrs = {k: v for k, v in state.attributes.items()
                 if k not in ("friendly_name",)}
        _LOGGER.info(
            "SNAPSHOT %s: state=%s features=%s attrs=%s",
            profile, state.state,
            sorted(int(f) for f in [ent.supported_features]),
            sorted(attrs),
        )