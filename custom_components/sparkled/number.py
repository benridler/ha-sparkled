"""Number knobs for the pattern currently showing: speed percent and dwell seconds."""

from __future__ import annotations

from abc import ABC, abstractmethod

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    DWELL_MAX,
    DWELL_MIN,
    SPEED_HA_MAX,
    SPEED_HA_MIN,
    SPEED_STEP,
    box_to_ha_speed,
    ha_to_box_speed,
)
from .entity import SparkledEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    hub, coordinator = data["hub"], data["coordinator"]
    async_add_entities([
        SparkledSpeedNumber(hub, coordinator, entry),
        SparkledDwellNumber(hub, coordinator, entry),
    ])


class _PatternNumber(SparkledEntity, NumberEntity, ABC):
    """A per-pattern table knob, scoped to the pattern the wall is showing.

    Unavailable while the wall is off (no pattern to tune) or while the box's
    tables do not hold the shown pattern's slot; a write is a read-modify-write
    of the box's own 23-slot table via cycle?.
    """

    _attr_mode = NumberMode.SLIDER

    @property
    def available(self) -> bool:
        pat = self._hub.shown_pattern
        # the box's table slot must exist too: a failed connect seed leaves none
        return super().available and pat is not None and self._value_for(pat) is not None

    @property
    def native_value(self) -> int | None:
        pat = self._hub.shown_pattern
        return None if pat is None else self._value_for(pat)

    @abstractmethod
    def _value_for(self, pat: int) -> int | None:
        """The box's stored value for this pattern's slot, or None when it has none."""

    @abstractmethod
    async def _write(self, pat: int, value: int) -> None:
        """Write one slot on the box."""

    async def async_set_native_value(self, value: float) -> None:
        pat = self._hub.shown_pattern
        if pat is not None:
            try:
                await self._write(pat, int(value))
            except ValueError as err:
                # a slotless pattern is a service failure, not a traceback
                raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()


class SparkledSpeedNumber(_PatternNumber):
    """Pattern speed as percent of the box's normal pace: 100 % = box 50, the page's 4.0x.

    Coarse on purpose: 50 % steps, each one 25 box percent (2x of pace).
    """

    _attr_name = "Speed"
    _attr_native_min_value = SPEED_HA_MIN
    _attr_native_max_value = SPEED_HA_MAX
    _attr_native_step = SPEED_STEP
    _attr_native_unit_of_measurement = "%"

    def __init__(self, hub, coordinator, entry: ConfigEntry) -> None:
        super().__init__(hub, coordinator, entry, "speed")

    def _value_for(self, pat: int) -> int | None:
        box_pct = self._hub.speed_for(pat)
        return None if box_pct is None else box_to_ha_speed(box_pct)

    async def _write(self, pat: int, value: int) -> None:
        await self._hub.set_pattern_speed(pat, ha_to_box_speed(value))


class SparkledDwellNumber(_PatternNumber):
    """Pattern dwell in the cycle: seconds each pattern stays up."""

    _attr_name = "Dwell"
    _attr_native_min_value = DWELL_MIN
    _attr_native_max_value = DWELL_MAX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "s"

    def __init__(self, hub, coordinator, entry: ConfigEntry) -> None:
        super().__init__(hub, coordinator, entry, "dwell")

    def _value_for(self, pat: int) -> int | None:
        return self._hub.dwell_for(pat)

    async def _write(self, pat: int, value: int) -> None:
        await self._hub.set_pattern_dwell(pat, value)
