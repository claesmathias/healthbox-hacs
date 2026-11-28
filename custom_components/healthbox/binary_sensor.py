"""Binary sensor platform for the Renson Healthbox integration."""

from __future__ import annotations

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Room
from .coordinator import HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        HealthboxBoostBinarySensor(coordinator, room)
        for room in coordinator.data.healthbox.rooms
        if room.id in coordinator.data.boost
    ]
    info = coordinator.data.global_info
    is_wifi = (
        info.interface_type == "WIFI"
        if info is not None and info.interface_type is not None
        else coordinator.data.wifi is not None
    )
    if is_wifi:
        entities.append(HealthboxInternetBinarySensor(coordinator))
    async_add_entities(entities)


class HealthboxBoostBinarySensor(HealthboxRoomEntity, BinarySensorEntity):
    """Whether a room's boost is running."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = "boost_status"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, room, f"{room.id}_boost_status")

    @property
    @override
    def available(self) -> bool:
        """Return whether this room's boost state could be read."""
        return super().available and self.room_id in self.coordinator.data.boost

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether boost is running."""
        status = self.coordinator.data.boost.get(self.room_id)
        return status.enable if status else None


class HealthboxInternetBinarySensor(HealthboxEntity, BinarySensorEntity):
    """Whether the unit reports internet access.

    The integration itself only needs the LAN. Internet matters because the
    device validates its API key online.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "internet_connection"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, "internet_connection")

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the unit has internet access, or None if unknown."""
        wifi = self.coordinator.data.wifi
        return wifi.internet_connection if wifi else None
