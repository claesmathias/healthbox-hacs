"""Button platform for the Renson Healthbox integration."""

from __future__ import annotations

from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import HealthboxError, Room
from .const import DOMAIN
from .coordinator import HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a stop-boost button per room."""
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [
        HealthboxStopBoostButton(coordinator, room)
        for room in coordinator.data.healthbox.rooms
        if room.id in coordinator.data.boost
    ]
    entities.append(HealthboxClearErrorsButton(coordinator))
    async_add_entities(entities)


class HealthboxStopBoostButton(HealthboxRoomEntity, ButtonEntity):
    """Stop a room's boost in one tap (same as turning its boost fan off)."""

    _attr_translation_key = "stop_boost"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the button."""
        super().__init__(coordinator, room, "stop_boost_button")

    @override
    async def async_press(self) -> None:
        """Stop the boost."""
        try:
            await self.coordinator.async_stop_boost([self.room_id])
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="boost_failed",
                translation_placeholders={"error": str(err)},
            ) from err


class HealthboxClearErrorsButton(HealthboxEntity, ButtonEntity):
    """Clear the faults the device reports, as Renson's app does.

    The device only clears all faults at once, so this is off by default.
    Faults that are still present come back on the next poll.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "clear_errors"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "clear_errors")

    @override
    async def async_press(self) -> None:
        """Clear all device faults."""
        try:
            await self.coordinator.client.async_clear_errors()
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.coordinator.async_refresh_after_write()
