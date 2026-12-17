"""The light entity: on/off plus the controller's cloud patterns as effects.

Turning on without an effect resumes what the integration last drove: the
matching pattern ({cmd:'cloudpat',pat:<id>}), or the controller's own stored
cycle ({cmd:'cloudpat',cyc:1}) before HA has ever driven a pattern (the panel's
cycle machinery, untouched). Turning on WITH an effect sends
{cmd:'cloudpat',pat:<id>} for the matching wire id from PATTERNS. Turning off
sends {cmd:'cloudpat',on:0}.
Brightness arrives later on those same commands: it is deliberately not part of
this release (and stays fenced out of the self-check's wire surface).
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_EFFECT, ColorMode, LightEntity, LightEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN, PATTERNS

NAME_BY_ID = dict(PATTERNS)
ID_BY_NAME = {name: pid for pid, name in PATTERNS}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SparkledLight(data["hub"], data["coordinator"], entry)])


class SparkledLight(CoordinatorEntity, LightEntity):
    """The wall as an on/off lamp whose effects are the controller's patterns."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_supported_features = LightEntityFeature.EFFECT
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
    def effect_list(self) -> list[str]:
        return [name for _, name in PATTERNS]

    @property
    def effect(self) -> str | None:
        # the pattern the wall is (commanded to be) painting; None when off
        return NAME_BY_ID.get(self._hub.shown_pattern)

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
        effect = kwargs.get(ATTR_EFFECT)
        if effect is None:
            # no effect chosen: resume the last driven pattern, else the cycle
            await self._hub.resume()
        else:
            pid = ID_BY_NAME.get(effect)
            if pid is not None:  # unknown names are ignored, no unintended switch
                await self._hub.set_pattern(pid)
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.stop()
        self.coordinator.async_update_listeners()
