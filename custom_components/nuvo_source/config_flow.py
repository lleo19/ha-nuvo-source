"""Config flow for the Nuvo NuvoNet Source Bridge.

VERSION 2 (plan §18): one entry = one NNA link (serial port) claiming
one or more source numbers (1-6), each mapped to its own target
media_player. Entry data:

    {serial_port: str, sources: [{source_number, source_name, target_player}]}
"""
from __future__ import annotations

import logging
import re

import voluptuous as vol
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_SERIAL_PORT,
    CONF_SOURCE_NAME,
    CONF_SOURCE_NUMBER,
    CONF_SOURCES,
    CONF_TARGET_PLAYER,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# A port URL is either a local serial device or a network URL
# (socket://host:port via ser2net / serial-to-network adapter)
PORT_URL_RE = re.compile(r"^(socket://[^:/]+:\d+|/dev/[A-Za-z0-9/_.-]+)$")


def _next_free_source_number(used: set[int]) -> int:
    """Smallest source number 1-6 not in `used`."""
    for n in range(1, 7):
        if n not in used:
            return n
    return 1  # all six used — user must change one manually


class NuvoSourceConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def __init__(self) -> None:
        super().__init__()
        self._port: str | None = None
        self._sources: list[dict] = []

    # ── step 1: serial port ──────────────────────────────────
    async def async_step_user(self, user_input: dict | None = None) -> FlowResult:
        errors: dict = {}

        if user_input is not None:
            port = user_input[CONF_SERIAL_PORT].strip()

            if not PORT_URL_RE.match(port):
                errors[CONF_SERIAL_PORT] = "invalid_port"
            elif self._port_in_use(port):
                errors[CONF_SERIAL_PORT] = "port_in_use"
            else:
                self._port = port
                return await self.async_step_sources()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_SERIAL_PORT, default="/dev/ttyUSB0"): str,
            }),
            errors=errors,
            description_placeholders={},
        )

    # ── step 2..n: source loop ───────────────────────────────
    async def async_step_sources(self, user_input: dict | None = None) -> FlowResult:
        errors: dict = {}

        if user_input is not None:
            num = user_input[CONF_SOURCE_NUMBER]
            name = str(user_input[CONF_SOURCE_NAME]).strip()[:16]
            player = user_input[CONF_TARGET_PLAYER]

            if any(s[CONF_SOURCE_NUMBER] == num for s in self._sources):
                errors[CONF_SOURCE_NUMBER] = "duplicate_source_number"
            elif not player:
                errors[CONF_TARGET_PLAYER] = "required"
            else:
                self._sources.append({
                    CONF_SOURCE_NUMBER: num,
                    CONF_SOURCE_NAME: name or f"HA {num}",
                    CONF_TARGET_PLAYER: player,
                })
                if user_input.get("add_another"):
                    # Loop: form re-shown with next free source number
                    return await self.async_step_sources()
                return self.async_create_entry(
                    title=self._entry_title(),
                    data={
                        CONF_SERIAL_PORT: self._port,
                        CONF_SOURCES: self._sources,
                    },
                )

        return self.async_show_form(
            step_id="sources",
            data_schema=self._sources_schema(),
            errors=errors,
        )

    def _sources_schema(self) -> vol.Schema:
        """Form for one source; defaults point at the next free slot."""
        num = _next_free_source_number(
            {s[CONF_SOURCE_NUMBER] for s in self._sources}
        )

        return vol.Schema({
            vol.Required(CONF_SOURCE_NUMBER, default=num): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=6)
            ),
            # Length is enforced in the step handler (truncate to 16)
            vol.Required(CONF_SOURCE_NAME, default=f"HA {num}"): (
                selector.TextSelector()
            ),
            vol.Required(CONF_TARGET_PLAYER): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=[MP_DOMAIN])
            ),
            vol.Optional("add_another", default=False): selector.BooleanSelector(),
        })

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Enable the entry's "Configure" button (plan §24)."""
        return NuvoSourceOptionsFlow(config_entry)

    def _entry_title(self) -> str:
        if len(self._sources) == 1:
            return self._sources[0][CONF_SOURCE_NAME]
        return f"NuvoNet Bridge ({len(self._sources)} sources)"

    def _port_in_use(self, port: str) -> bool:
        """True if another nuvo_source entry already claims this port URL."""
        return any(
            entry.data.get(CONF_SERIAL_PORT) == port
            for entry in self._async_current_entries()
        )


class NuvoSourceOptionsFlow(OptionsFlow):
    """Edit an entry's source list (plan §24).

    Menu-driven: edit / remove / add sources, then "Done" writes the new
    list into ``entry.options``. The entry's update listener reloads it,
    so changes (e.g. a replaced hardware player → new entity_id) take
    effect immediately without delete/re-add.
    """

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._sources: list[dict] = [
            dict(s) for s in (
                config_entry.options.get(CONF_SOURCES)
                or config_entry.data.get(CONF_SOURCES)
                or []
            )
        ]
        self._edit_idx: int | None = None

    # ── menu step ─────────────────────────────────────────────
    async def async_step_init(self, user_input: dict | None = None) -> FlowResult:
        if user_input is not None:
            choice = str(user_input.get("action", ""))
            if choice == "done":
                return self.async_create_entry(
                    title="", data={CONF_SOURCES: self._sources}
                )
            if choice == "add":
                self._edit_idx = None
                return await self.async_step_source()
            if choice.startswith("edit:"):
                idx = self._parse_idx(choice[5:], len(self._sources))
                if idx is not None:
                    self._edit_idx = idx
                    return await self.async_step_source()
            elif choice.startswith("remove:"):
                idx = self._parse_idx(choice[7:], len(self._sources))
                if idx is not None and len(self._sources) > 1:
                    _LOGGER.info("Options: removed source %s",
                                 self._sources.pop(idx))
            # fall through → re-show the (rebuilt) menu

        return self.async_show_form(
            step_id="init",
            data_schema=self._menu_schema(),
        )

    def _parse_idx(self, raw: str, limit: int) -> int | None:
        try:
            idx = int(raw)
        except ValueError:
            return None
        return idx if 0 <= idx < limit else None

    def _menu_schema(self) -> vol.Schema:
        opts: list[dict] = []
        for i, s in enumerate(self._sources):
            opts.append({
                "value": f"edit:{i}",
                "label": (f"Source {s.get(CONF_SOURCE_NUMBER, '?')} — "
                          f"{s.get(CONF_SOURCE_NAME, '?')} → "
                          f"{s.get(CONF_TARGET_PLAYER, '?')}"),
            })
        if len(self._sources) > 1:
            for i, s in enumerate(self._sources):
                opts.append({
                    "value": f"remove:{i}",
                    "label": (f"Remove source "
                              f"{s.get(CONF_SOURCE_NUMBER, '?')} — "
                              f"{s.get(CONF_SOURCE_NAME, '?')}"),
                })
        opts.append({"value": "add", "label": "Add source"})
        opts.append({"value": "done", "label": "Done"})
        return vol.Schema({
            vol.Required("action"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=opts,
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        })

    # ── single-source form step ───────────────────────────────
    async def async_step_source(self, user_input: dict | None = None) -> FlowResult:
        errors: dict = {}

        if user_input is not None:
            num = user_input[CONF_SOURCE_NUMBER]
            name = str(user_input[CONF_SOURCE_NAME]).strip()[:16]
            player = user_input[CONF_TARGET_PLAYER]

            if any(i != self._edit_idx and s[CONF_SOURCE_NUMBER] == num
                   for i, s in enumerate(self._sources)):
                errors[CONF_SOURCE_NUMBER] = "duplicate_source_number"
            elif not player:
                errors[CONF_TARGET_PLAYER] = "required"
            else:
                src = {
                    CONF_SOURCE_NUMBER: num,
                    CONF_SOURCE_NAME: name or f"HA {num}",
                    CONF_TARGET_PLAYER: player,
                }
                if self._edit_idx is None:
                    self._sources.append(src)
                else:
                    self._sources[self._edit_idx] = src
                self._edit_idx = None
                return await self.async_step_init()

        # Form defaults: current values when editing, next-free when adding
        if self._edit_idx is not None:
            cur = self._sources[self._edit_idx]
            num = cur.get(CONF_SOURCE_NUMBER, 1)
            name = cur.get(CONF_SOURCE_NAME, "")
            player = cur.get(CONF_TARGET_PLAYER) or None
        else:
            num = _next_free_source_number(
                {s[CONF_SOURCE_NUMBER] for s in self._sources}
            )
            name = f"HA {num}"
            player = None

        return self.async_show_form(
            step_id="source",
            data_schema=vol.Schema({
                vol.Required(CONF_SOURCE_NUMBER, default=num): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=6)
                ),
                vol.Required(CONF_SOURCE_NAME, default=name): (
                    selector.TextSelector()
                ),
                vol.Required(CONF_TARGET_PLAYER, default=player): (
                    selector.EntitySelector(
                        selector.EntitySelectorConfig(domain=[MP_DOMAIN])
                    )
                ),
            }),
            errors=errors,
        )
