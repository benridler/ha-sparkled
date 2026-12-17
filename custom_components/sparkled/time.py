"""Time entities: start and stop times of the box's two schedule windows."""

from __future__ import annotations

from datetime import time as dt_time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SparkledEntity

# schedule window shape from drv? sch: [on, start, stop], start/stop are minutes
START_COLUMN = 1
STOP_COLUMN = 2


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    hub, coordinator = data["hub"], data["coordinator"]
    async_add_entities([
        SparkledScheduleTime(hub, coordinator, entry, idx, kind)
        for idx in range(2)
        for kind in ("start", "stop")
    ])


class SparkledScheduleTime(SparkledEntity, TimeEntity):
    """One end of a schedule window, in HA's local time (box minutes are local too)."""

    def __init__(self, hub, coordinator, entry: ConfigEntry, idx: int, kind: str) -> None:
        super().__init__(hub, coordinator, entry, f"schedule_{idx + 1}_{kind}")
        self._idx = idx
        self._column = START_COLUMN if kind == "start" else STOP_COLUMN
        self._attr_name = f"Schedule {idx + 1} {kind.capitalize()}"

    @property
    def available(self) -> bool:
        return super().available and self._hub.schedule is not None

    @property
    def native_value(self) -> dt_time | None:
        if self._hub.schedule is None:
            return None
        minutes = self._hub.schedule[self._idx][self._column]
        return dt_time(hour=minutes // 60, minute=minutes % 60)

    async def async_set_value(self, value: dt_time) -> None:
        minutes = value.hour * 60 + value.minute
        if self._column == START_COLUMN:
            await self._hub.set_schedule(self._idx, start=minutes)
        else:
            await self._hub.set_schedule(self._idx, stop=minutes)
        self.async_write_ha_state()
