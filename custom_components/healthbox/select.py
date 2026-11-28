"""Select platform for the Renson Healthbox integration."""

from __future__ import annotations

from typing import override

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import HealthboxError, Room
from .const import BOOST_DEFAULTS_ALL_ROOMS_KEY, BOOST_DURATION_PRESETS, DOMAIN, PROFILES
from .coordinator import HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up selects."""
    coordinator = entry.runtime_data
    boost_rooms = [r for r in coordinator.data.healthbox.rooms if r.id in coordinator.data.boost]
    entities: list[SelectEntity] = [
        HealthboxRoomBoostDefaultDurationSelect(coordinator, room) for room in boost_rooms
    ]
    if boost_rooms:
        entities.append(HealthboxAllRoomsBoostDefaultDurationSelect(coordinator))
    entities.extend(
        HealthboxProfileSelect(coordinator, room)
        for room in coordinator.data.healthbox.rooms
        if room.profile_name is not None
    )
    async_add_entities(entities)


class _BoostDefaultDurationMixin(RestoreEntity, SelectEntity):
    """The duration a zone's boost fan uses when simply toggled on.

    Kept in Home Assistant only; nothing is written to the device.
    """

    coordinator: HealthboxDataUpdateCoordinator
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(BOOST_DURATION_PRESETS)
    _attr_translation_key = "boost_default_duration"
    _defaults_key: int | str

    @property
    @override
    def current_option(self) -> str:
        """Return the configured default duration."""
        return self.coordinator.get_boost_defaults(self._defaults_key).duration_preset

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the configured default across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in BOOST_DURATION_PRESETS:
            self.coordinator.get_boost_defaults(self._defaults_key).duration_preset = last.state
            # The boost fan shows these defaults; let it pick up the change.
            self.coordinator.async_update_listeners()

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the default duration."""
        self.coordinator.get_boost_defaults(self._defaults_key).duration_preset = option
        self.coordinator.async_update_listeners()


class HealthboxRoomBoostDefaultDurationSelect(_BoostDefaultDurationMixin, HealthboxRoomEntity):
    """A room's default boost duration."""

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the select."""
        HealthboxRoomEntity.__init__(self, coordinator, room, "boost_default_duration")
        self._defaults_key = room.id


class HealthboxAllRoomsBoostDefaultDurationSelect(_BoostDefaultDurationMixin, HealthboxEntity):
    """The all-rooms boost fan's default duration."""

    _defaults_key = BOOST_DEFAULTS_ALL_ROOMS_KEY

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator) -> None:
        """Initialize the select."""
        HealthboxEntity.__init__(self, coordinator, "boost_all_default_duration")


class HealthboxProfileSelect(HealthboxRoomEntity, SelectEntity):
    """A room's ventilation profile.

    Options keep the capitalized names ("Eco", "Health", "Intense") this
    integration has always used, so existing automations keep working.
    """

    _attr_options = PROFILES
    _attr_translation_key = "profile"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the select."""
        super().__init__(coordinator, room, "profile")

    @property
    @override
    def current_option(self) -> str | None:
        """Return the room's current profile."""
        room = self.room
        if room is None or room.profile_name is None:
            return None
        profile = room.profile_name.capitalize()
        return profile if profile in PROFILES else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the room's profile."""
        if self.room is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="room_not_found",
                translation_placeholders={"room_id": str(self.room_id)},
            )
        try:
            await self.coordinator.async_set_profile(self.room_id, option)
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
