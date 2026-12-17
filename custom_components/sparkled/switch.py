"""Switch entities: the box's own two on/off schedule windows."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SparkledEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    hub, coordinator = data["hub"], data["coordinator"]
    async_add_entities([
        SparkledScheduleSwitch(hub, coordinator, entry, idx) for idx in range(2)
    ])


class SparkledScheduleSwitch(SparkledEntity, SwitchEntity):
    """One schedule window's enable flag; the box owns and persists it."""

    def __init__(self, hub, coordinator, entry: ConfigEntry, idx: int) -> None:
        super().__init__(hub, coordinator, entry, f"schedule_{idx + 1}")
        self._idx = idx
        self._attr_name = f"Schedule {idx + 1}"

    @property
    def available(self) -> bool:
        # the windows come from drv? sch, unknown until the first poll reply
        return super().available and self._hub.schedule is not None

    @property
    def is_on(self) -> bool | None:
        if self._hub.schedule is None:
            return None
        return bool(self._hub.schedule[self._idx][0])

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.set_schedule(self._idx, on=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.set_schedule(self._idx, on=False)
        self.async_write_ha_state()
