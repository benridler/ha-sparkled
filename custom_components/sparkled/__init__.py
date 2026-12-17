"""The Sparkled integration: one light per box (on/off + cloud patterns), one ws socket."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DEFAULT_POLL, DOMAIN
from .hub import LedWallHub

PLATFORMS = ["light", "number", "switch", "time"]
LOGGER = logging.getLogger(__package__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # the options dialog can move the box: the address is options-over-data
    hub = LedWallHub(entry.options.get("host", entry.data["host"]), entry.data.get("port", 81))
    try:
        await hub.connect()
    except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError, OSError) as err:
        await hub.close()
        raise ConfigEntryNotReady(f"LED wall at {entry.data['host']} did not answer: {err}") from err

    async def _poll() -> dict:
        if not hub.connected:
            await hub.close()
            await hub.connect()
        # HA is the box's wall clock: every drv? poll carries this offset so
        # the box's own schedule windows run on correct local time
        offset = dt_util.now().utcoffset()
        hub.tz_minutes = int(offset.total_seconds() // 60) if offset else 0
        try:
            await hub.poll()
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as err:
            raise UpdateFailed(f"LED wall poll failed: {err}") from err
        return hub.state

    interval = timedelta(seconds=entry.options.get("poll", entry.data.get("poll", DEFAULT_POLL)))
    coordinator = DataUpdateCoordinator(
        hass,
        LOGGER,
        config_entry=entry,
        name=f"{DOMAIN}_status",
        update_method=_poll,
        update_interval=interval,
    )

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"hub": hub, "coordinator": coordinator}
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data["hub"].close()
    return unload
