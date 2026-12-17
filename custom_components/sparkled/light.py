"""The light entity: on/off, brightness and the controller's cloud patterns as effects.

Turning on without an effect resumes what the integration last drove: the
matching pattern ({cmd:'cloudpat',pat:<id>,b:?}), or the controller's own
stored cycle ({cmd:'cloudpat',cyc:1,b:?}) before HA has ever driven a pattern
(the panel's cycle machinery, untouched). Turning on WITH an effect sends
{cmd:'cloudpat',pat:<id>,b:?} for the matching wire id from PATTERNS. Every
start carries the brightness as b (box scale 5..180, mapped linearly onto HA's
1..255). Turning off sends {cmd:'cloudpat',on:0}.

Brightness changes: where the box has the live-brightness branch (`cloudpat`
carrying only b) the new level applies on the next frame with no restart; on
older firmware the hub falls back to re-issuing the last driven command with
the new b (a single pattern restarts its phase, a cycle restarts at its first
member, same as the phone page).
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_EFFECT, ColorMode, LightEntity, LightEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, PATTERNS, box_to_ha_brightness, ha_to_box_brightness
from .entity import SparkledEntity

NAME_BY_ID = dict(PATTERNS)
ID_BY_NAME = {name: pid for pid, name in PATTERNS}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SparkledLight(data["hub"], data["coordinator"], entry)])


class SparkledLight(SparkledEntity, LightEntity):
    """The wall as a dimmable lamp whose effects are the controller's patterns."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_name = None

    def __init__(self, hub, coordinator, entry: ConfigEntry) -> None:
        super().__init__(hub, coordinator, entry, "wall")

    @property
    def is_on(self) -> bool:
        return bool(self._hub.running)

    @property
    def brightness(self) -> int | None:
        # the commanded box brightness mapped back onto HA's 1..255 scale
        if self._hub.brightness is None:
            return None
        return box_to_ha_brightness(self._hub.brightness)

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
        ha_b = kwargs.get(ATTR_BRIGHTNESS)
        box_b = ha_to_box_brightness(ha_b) if ha_b is not None else None
        if effect is not None:
            pid = ID_BY_NAME.get(effect)
            if pid is None:  # unknown names are ignored, no unintended switch
                return
            if box_b is not None:
                # staged first so the start command itself carries the new brightness
                self._hub.stage_brightness(box_b)
            await self._hub.set_pattern(pid)
        elif box_b is not None and self._hub.running:
            # brightness slider while on: re-issue the driven command with the new b
            await self._hub.set_brightness(box_b)
        else:
            if box_b is not None:
                self._hub.stage_brightness(box_b)
            await self._hub.resume()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.stop()
        self.async_write_ha_state()
