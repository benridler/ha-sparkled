"""Config flow: point the integration at a box on the home network."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import DEFAULT_NAME, DEFAULT_PORT, DEFAULT_POLL, DOMAIN
from .hub import LedWallHub

LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required("host"): str,
        vol.Required("name", default=DEFAULT_NAME): str,
        vol.Optional("port", default=DEFAULT_PORT): int,
        vol.Optional("poll", default=DEFAULT_POLL): vol.All(vol.Coerce(float), vol.Range(min=2, max=60)),
    }
)


async def _try_connect(host: str) -> tuple[dict[str, Any], str | None]:
    """Connect + greet once: (hello, error_key), hello only set when the key is None.

    The full exception goes to the log, because "typo'd address" and "the box
    stalls a while before greeting" look the same on a form (the box IS slow
    to greet sometimes: the operator's week of no-ack poll counts) and the
    split matters. The form error is the coarse one: the socket would not open
    (cannot_connect: address or network) vs the socket would not greet
    (unresponsive: wait a beat and retry).
    """
    hub = LedWallHub(host, DEFAULT_PORT)
    try:
        hello = await hub.connect()
        await hub.close()
    except Exception as err:  # noqa: BLE001: any connect path, logged for the operator
        LOGGER.warning("connect to ws://%s:%d/ws failed: %r", host, DEFAULT_PORT, err)
        return {}, "cannot_connect" if isinstance(err, aiohttp.ClientError) else "unresponsive"
    return hello, None


class LedWallFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            hello, error = await _try_connect(user_input["host"])
            if error:
                errors["base"] = error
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
        return LedWallOptionsHandler()


class LedWallOptionsHandler(config_entries.OptionsFlow):
    """After setup: retune the box's address or the poll interval."""

    # NOTE: the handler's __init__ takes NO arguments: newer HA attaches
    # config_entry itself, and passing it (the old pattern) is a TypeError ->
    # the gear-icon "Config flow could not be loaded: 500" (17 Dec).

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            _, error = await _try_connect(user_input["host"])
            if error:
                errors["base"] = error
            else:
                return self.async_create_entry(title="", data=user_input)
        # the form starts from what is configured: options override the setup data
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "host",
                        default=self.config_entry.options.get("host", self.config_entry.data["host"]),
                    ): str,
                    vol.Optional(
                        "poll",
                        default=float(self.config_entry.options.get("poll", self.config_entry.data.get("poll", DEFAULT_POLL))),
                    ): vol.All(vol.Coerce(float), vol.Range(min=2, max=60)),
                }
            ),
            errors=errors,
        )
