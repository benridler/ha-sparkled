"""Shared plumbing for every entity on the wall's device: coordinator-backed, one DeviceInfo."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import DEFAULT_NAME, DOMAIN
from .hub import LedWallHub


class SparkledEntity(CoordinatorEntity):
    """One entity on the wall's single HA device, keyed by a stable suffix."""

    def __init__(
        self, hub: LedWallHub, coordinator: DataUpdateCoordinator, entry: ConfigEntry, key: str
    ) -> None:
        super().__init__(coordinator)
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_has_entity_name = True
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.data.get("name", DEFAULT_NAME),
            manufacturer="Sparkled",
            entry_type=DeviceEntryType.SERVICE,
            model="ESP32-C6 LED wall",
            sw_version=hub.rig.get("bld") or "unknown",
        )
