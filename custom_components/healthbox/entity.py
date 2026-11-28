"""Base entity and device info for the Renson Healthbox integration."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Room
from .const import DOMAIN, MANUFACTURER, ROOM_DEVICE_MODEL
from .coordinator import HealthboxDataUpdateCoordinator


def room_device_identifier(coordinator: HealthboxDataUpdateCoordinator, room_id: int) -> str:
    """Return a room device's identifier.

    Built from the entry's unique_id (the serial), as it has been since room
    devices were introduced. The migration in __init__.py rewrites devices
    created while unique_id still held the host.
    """
    return f"{coordinator.config_entry.unique_id}_{room_id}"


def unit_device_info(coordinator: HealthboxDataUpdateCoordinator) -> DeviceInfo:
    """Return the device entry for the unit as a whole."""
    data = coordinator.data
    info = DeviceInfo(
        identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
        manufacturer=MANUFACTURER,
        model=data.healthbox.description,
        name=data.healthbox.description,
        serial_number=data.healthbox.serial,
    )
    global_info = data.global_info
    if global_info is not None:
        if global_info.firmware_version:
            info["sw_version"] = global_info.firmware_version
        if global_info.mac:
            info["connections"] = {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(global_info.mac))}
        if global_info.ip:
            info["configuration_url"] = f"http://{global_info.ip}"
    return info


# Newer Home Assistant releases link devices by registry id and deprecate
# `via_device`; older releases only know `via_device`.
_HAS_VIA_DEVICE_ID = "via_device_id" in DeviceInfo.__annotations__


def room_device_info(coordinator: HealthboxDataUpdateCoordinator, room: Room) -> DeviceInfo:
    """Return the device entry for one ventilated room, linked to the unit."""
    info = DeviceInfo(
        identifiers={(DOMAIN, room_device_identifier(coordinator, room.id))},
        manufacturer=MANUFACTURER,
        model=ROOM_DEVICE_MODEL,
        name=room.name,
    )
    if _HAS_VIA_DEVICE_ID and coordinator.unit_device_id is not None:
        info["via_device_id"] = coordinator.unit_device_id  # type: ignore[typeddict-unknown-key]
    else:
        info["via_device"] = (DOMAIN, coordinator.config_entry.entry_id)
    return info


class HealthboxEntity(CoordinatorEntity[HealthboxDataUpdateCoordinator]):
    """An entity on the unit device.

    Unique IDs are `{entry_id}-{key}`, the scheme every release has used.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}-{key}"
        self._attr_device_info = unit_device_info(coordinator)


class HealthboxRoomEntity(CoordinatorEntity[HealthboxDataUpdateCoordinator]):
    """An entity on a room device.

    Unique IDs are `{entry_id}-{room_id}-{key}`, the scheme every release has
    used. Some older keys repeat the room id themselves, e.g.
    `{entry_id}-1-1_temperature`; callers pass those keys unchanged.
    """

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: HealthboxDataUpdateCoordinator, room: Room, key: str
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.room_id = room.id
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}-{room.id}-{key}"
        self._attr_device_info = room_device_info(coordinator, room)

    @property
    def room(self) -> Room | None:
        """Return this room's current data, or None if the device dropped it."""
        return self.coordinator.data.healthbox.room(self.room_id)

    @property
    def available(self) -> bool:
        """Return False once the device stops reporting this room."""
        return super().available and self.room is not None
