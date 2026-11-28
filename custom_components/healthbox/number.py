"""Number platform for the Renson Healthbox integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    RestoreNumber,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import HealthboxApiClient, HealthboxError, Room
from .const import (
    PARTS_PER_MILLION,
    BOOST_DEFAULTS_ALL_ROOMS_KEY,
    BOOST_LEVEL_RANGE,
    BREEZE_TEMP_MAX,
    BREEZE_TEMP_MIN,
    CO2_THRESHOLD_MAX,
    CO2_THRESHOLD_MIN,
    CO2_THRESHOLD_STEP,
    DOMAIN,
    GLOBAL_MINIMUM_VENTILATION_MAX,
    GLOBAL_MINIMUM_VENTILATION_MIN,
    SILENT_REDUCTION_MAX,
    SILENT_REDUCTION_MIN,
)
from .coordinator import (
    HealthboxConfigEntry,
    HealthboxCoordinatorData,
    HealthboxDataUpdateCoordinator,
)
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class HealthboxNumberDescription(NumberEntityDescription):
    """Describes a device setting backed by `/v1/decision` or Breeze."""

    value_fn: Callable[[HealthboxCoordinatorData], float | None]
    set_fn: Callable[[HealthboxApiClient, float], Awaitable[None]]


SETTINGS: tuple[HealthboxNumberDescription, ...] = (
    HealthboxNumberDescription(
        key="minimum_ventilation_level",
        translation_key="minimum_ventilation_level",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=GLOBAL_MINIMUM_VENTILATION_MIN,
        native_max_value=GLOBAL_MINIMUM_VENTILATION_MAX,
        native_step=1,
        value_fn=lambda data: data.decision.global_minimum if data.decision else None,
        set_fn=lambda client, value: client.async_set_global_minimum(value),
    ),
    HealthboxNumberDescription(
        key="breeze_temperature",
        translation_key="breeze_temperature",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=BREEZE_TEMP_MIN,
        native_max_value=BREEZE_TEMP_MAX,
        native_step=1,
        value_fn=lambda data: data.breeze.average_temp if data.breeze else None,
        set_fn=lambda client, value: client.async_set_breeze_temperature(value),
    ),
    HealthboxNumberDescription(
        key="silent_reduction",
        translation_key="silent_reduction",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_min_value=SILENT_REDUCTION_MIN,
        native_max_value=SILENT_REDUCTION_MAX,
        native_step=1,
        value_fn=lambda data: (
            data.decision.silent.reduction if data.decision and data.decision.silent else None
        ),
        set_fn=lambda client, value: client.async_set_silent_reduction(value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up numbers."""
    coordinator = entry.runtime_data
    boost_rooms = [r for r in coordinator.data.healthbox.rooms if r.id in coordinator.data.boost]
    entities: list[NumberEntity] = [
        HealthboxRoomBoostDefaultLevelNumber(coordinator, room) for room in boost_rooms
    ]
    if boost_rooms:
        entities.append(HealthboxAllRoomsBoostDefaultLevelNumber(coordinator))

    if coordinator.advanced:
        entities.extend(HealthboxSettingNumber(coordinator, d) for d in SETTINGS)
        entities.extend(
            HealthboxRoomCO2ThresholdNumber(coordinator, room)
            for room in coordinator.data.healthbox.rooms
            if (co2 := coordinator.data.room_co2.get(room.id)) is not None and co2.enable
        )
    async_add_entities(entities)


async def _async_write(
    coordinator: HealthboxDataUpdateCoordinator, write: Awaitable[None]
) -> None:
    try:
        await write
    except HealthboxError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="write_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    await coordinator.async_refresh_after_write()


class _BoostDefaultLevelMixin(RestoreNumber):
    """The level a zone's boost fan uses when simply toggled on.

    Kept in Home Assistant only; nothing is written to the device.
    """

    coordinator: HealthboxDataUpdateCoordinator
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = BOOST_LEVEL_RANGE[0]
    _attr_native_max_value = BOOST_LEVEL_RANGE[1]
    _attr_native_step = 5
    _attr_translation_key = "boost_default_level"
    _defaults_key: int | str

    @property
    @override
    def native_value(self) -> float:
        """Return the configured default level."""
        return self.coordinator.get_boost_defaults(self._defaults_key).level

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the configured default across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            low, high = BOOST_LEVEL_RANGE
            level = round(max(low, min(high, last.native_value)))
            self.coordinator.get_boost_defaults(self._defaults_key).level = level
            # The boost fan shows these defaults; let it pick up the change.
            self.coordinator.async_update_listeners()

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the default level."""
        self.coordinator.get_boost_defaults(self._defaults_key).level = round(value)
        self.coordinator.async_update_listeners()


class HealthboxRoomBoostDefaultLevelNumber(_BoostDefaultLevelMixin, HealthboxRoomEntity):
    """A room's default boost level."""

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the number."""
        HealthboxRoomEntity.__init__(self, coordinator, room, "boost_default_level")
        self._defaults_key = room.id


class HealthboxAllRoomsBoostDefaultLevelNumber(_BoostDefaultLevelMixin, HealthboxEntity):
    """The all-rooms boost fan's default level."""

    _defaults_key = BOOST_DEFAULTS_ALL_ROOMS_KEY

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator) -> None:
        """Initialize the number."""
        HealthboxEntity.__init__(self, coordinator, "boost_all_default_level")


class HealthboxSettingNumber(HealthboxEntity, NumberEntity):
    """A device-wide setting. Needs an active API key."""

    entity_description: HealthboxNumberDescription

    def __init__(
        self, coordinator: HealthboxDataUpdateCoordinator, description: HealthboxNumberDescription
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return whether the setting could be read."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write the setting to the device."""
        await _async_write(
            self.coordinator, self.entity_description.set_fn(self.coordinator.client, value)
        )


class HealthboxRoomCO2ThresholdNumber(HealthboxRoomEntity, NumberEntity):
    """The CO2 level (ppm) at which a room's demand control ramps up.

    Shows and writes the static `maximum`, the value Renson's app displays.
    `minimum` moves along so the span between them stays the same, as the
    device's web UI does.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.CO2
    _attr_native_unit_of_measurement = PARTS_PER_MILLION
    _attr_native_min_value = CO2_THRESHOLD_MIN
    _attr_native_max_value = CO2_THRESHOLD_MAX
    _attr_native_step = CO2_THRESHOLD_STEP
    _attr_translation_key = "co2_threshold"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the number."""
        super().__init__(coordinator, room, "co2_threshold")

    @property
    @override
    def available(self) -> bool:
        """Return whether the room currently supports a CO2 threshold."""
        co2 = self.coordinator.data.room_co2.get(self.room_id)
        return super().available and co2 is not None and co2.enable

    @property
    @override
    def extra_state_attributes(self) -> dict[str, float] | None:
        """Return the lower end of the CO2 range, which follows the threshold."""
        co2 = self.coordinator.data.room_co2.get(self.room_id)
        return {"minimum": co2.minimum} if co2 else None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current threshold."""
        co2 = self.coordinator.data.room_co2.get(self.room_id)
        return co2.maximum if co2 else None

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write the threshold, keeping the minimum-to-maximum span."""
        co2 = self.coordinator.data.room_co2.get(self.room_id)
        if co2 is None or self.room is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="room_not_found",
                translation_placeholders={"room_id": str(self.room_id)},
            )
        minimum = max(0.0, co2.minimum + (value - co2.maximum))
        await _async_write(
            self.coordinator,
            self.coordinator.client.async_set_room_co2_threshold(
                self.room_id, minimum=minimum, maximum=value
            ),
        )
