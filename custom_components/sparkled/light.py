"""The light entity: on/off over the controller's own stored cycle.

Turning on sends {cmd:'cloudpat',cyc:1}: the controller resumes ITS OWN stored
pattern set and schedule (the panel's cycle machinery, untouched). Turning off
sends {cmd:'cloudpat',on:0}. Pattern choice and brightness arrive later: those
commands are deliberately not part of this release.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SparkledLight(data["hub"], data["coordinator"], entry)])


class SparkledLight(CoordinatorEntity, LightEntity):
    """The wall as a plain on/off lamp over the controller's stored cycle."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_name = None

    def __init__(self, hub, coordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._hub = hub
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_wall"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.data.get("name", DEFAULT_NAME),
            manufacturer="Sparkled",
            entry_type=DeviceEntryType.SERVICE,
            model="ESP32-C6 LED wall",
            sw_version=hub.rig.get("bld") or "unknown",
        )

    @property
    def is_on(self) -> bool:
        return bool(self._hub.running)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "hz": data.get("hz"),
            "lamps": data.get("lamps"),
            "lit": data.get("lit"),
            "window_age_s": round((data.get("window_age") or 0) / 1000.0, 1),
            "build": self._hub.rig.get("bld"),
            "ap": self._hub.rig.get("ap"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        # the controller's own stored cycle: no pattern choice in this release
        await self._hub.resume_cycle()
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.stop()
        self.coordinator.async_update_listeners()
