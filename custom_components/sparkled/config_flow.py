"""Config flow: point the integration at a box on the home network."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import DEFAULT_NAME, DEFAULT_PORT, DEFAULT_POLL, DOMAIN
from .hub import LedWallHub

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required("host"): str,
        vol.Required("name", default=DEFAULT_NAME): str,
        vol.Optional("port", default=DEFAULT_PORT): int,
        vol.Optional("poll", default=DEFAULT_POLL): vol.All(vol.Coerce(float), vol.Range(min=2, max=60)),
    }
)


class LedWallFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            hub = LedWallHub(user_input["host"], user_input.get("port", DEFAULT_PORT))
            try:
                hello = await hub.connect()
                await hub.close()
            except Exception:  # noqa: BLE001: any connect path, same message for the operator
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(user_input["host"])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input.get("name", DEFAULT_NAME) + " (" + user_input["host"] + ")",
                    data=dict(user_input, ap=hello.get("ap", "")),
                )
        return self.async_show_form(step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return LedWallOptionsHandler(config_entry)


class LedWallOptionsHandler(config_entries.OptionsFlow):
    """The poll interval is the only knob worth re-tuning after setup."""

    # NOTE: no custom __init__: newer HA attaches config_entry itself and
    # assigning the property (the old pattern) raises AttributeError, which is
    # exactly what the operator's HA log showed on 8 Dec.

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        schema = vol.Schema(
            {
                vol.Optional(
                    "poll", default=float(self.config_entry.options.get("poll", DEFAULT_POLL))
                ): vol.All(vol.Coerce(float), vol.Range(min=2, max=60)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
