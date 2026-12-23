"""Config flow for the fake_targets test harness."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers import selector

from .const import DOMAIN, CONF_PROFILES, PROFILES


class FakeTargetsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Select which brand profiles to emulate."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors: dict = {}
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            profiles = user_input.get(CONF_PROFILES) or []
            if not profiles:
                errors[CONF_PROFILES] = "required"
            else:
                return self.async_create_entry(
                    title="Fake targets",
                    data={CONF_PROFILES: sorted(profiles)},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_PROFILES): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(PROFILES),
                        multiple=True,
                        custom_value=False,
                    )
                ),
            }),
            errors=errors,
        )