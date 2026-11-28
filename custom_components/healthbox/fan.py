"""Fan platform for the Renson Healthbox integration: room and whole-house boost.

Boost is a fan because Home Assistant's fan card combines a level slider and a
duration picker in one control.

Turning a boost fan off does not stop ventilation. The room returns to the
rate its profile (eco/health/intense) asks for.

The fan percentage is rescaled: 1-100% maps onto the device's real 10-200%
boost level. The real level is shown in the `level` attribute.
"""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)

from .api import HealthboxError, Room
from .const import BOOST_DEFAULTS_ALL_ROOMS_KEY, BOOST_DURATION_PRESETS, BOOST_LEVEL_RANGE, DOMAIN
from .coordinator import BoostDefaults, HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0

_SUPPORTED_FEATURES = (
    FanEntityFeature.TURN_ON
    | FanEntityFeature.TURN_OFF
    | FanEntityFeature.SET_SPEED
    | FanEntityFeature.PRESET_MODE
)


def level_to_percentage(level: float) -> int:
    """Rescale a 10-200% boost level onto the fan's 1-100%."""
    return max(1, ranged_value_to_percentage(BOOST_LEVEL_RANGE, level))


def percentage_to_level(percentage: int) -> int:
    """Rescale a 1-100% fan percentage onto the 10-200% boost level."""
    return round(percentage_to_ranged_value(BOOST_LEVEL_RANGE, percentage))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up boost fans for every room whose boost state could be read."""
    coordinator = entry.runtime_data
    rooms = [r for r in coordinator.data.healthbox.rooms if r.id in coordinator.data.boost]
    entities: list[FanEntity] = [HealthboxRoomBoostFan(coordinator, room) for room in rooms]
    if rooms:
        entities.append(HealthboxAllRoomsBoostFan(coordinator))
    async_add_entities(entities)


class _BoostFanMixin(FanEntity):
    """Boost behavior shared by the room fan and the all-rooms fan.

    A plain toggle-on starts a boost at this zone's "Default boost level" and
    "Default boost duration". Choosing a level or duration starts (or
    restarts) the boost with it, without changing the defaults. Note that the
    device restarts the countdown whenever a running boost is changed.
    """

    coordinator: HealthboxDataUpdateCoordinator
    _attr_supported_features = _SUPPORTED_FEATURES
    _attr_preset_modes = list(BOOST_DURATION_PRESETS)
    _defaults_key: int | str
    # The device reports the running level and the remaining time, never the
    # duration a boost was started with, so the chosen duration is remembered
    # here. None until something was chosen.
    _current_preset: str | None = None

    # --- provided by subclasses ---

    def _room_ids(self) -> list[int]:
        raise NotImplementedError

    def _is_active(self) -> bool:
        raise NotImplementedError

    def _running_level(self) -> float | None:
        raise NotImplementedError

    def _remaining(self) -> int | None:
        return None

    # --- shared ---

    def _defaults(self) -> BoostDefaults:
        return self.coordinator.get_boost_defaults(self._defaults_key)

    def _level(self) -> float:
        """Return the running level while boosting, else the default."""
        if self._is_active() and (running := self._running_level()) is not None:
            return running
        return self._defaults().level

    def _check_rooms(self) -> list[int]:
        room_ids = self._room_ids()
        if not room_ids:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="no_boost_rooms"
            )
        return room_ids

    @property
    @override
    def is_on(self) -> bool:
        """Return whether boost is running."""
        return self._is_active()

    @property
    @override
    def percentage(self) -> int:
        """Return the boost level on the fan's scale, or 0 when off."""
        if not self._is_active():
            return 0
        return level_to_percentage(self._level())

    def _running_timeout(self) -> int | None:
        """Return the running boost's full duration in seconds, if known."""
        return None

    @property
    @override
    def preset_mode(self) -> str:
        """Return the running boost's duration, else the last chosen or default.

        A boost started from Renson's app shows its own duration (snapped to
        the nearest preset).
        """
        if self._is_active() and (timeout := self._running_timeout()):
            return min(
                BOOST_DURATION_PRESETS,
                key=lambda label: abs(BOOST_DURATION_PRESETS[label] - timeout),
            )
        return self._current_preset or self._defaults().duration_preset

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the real boost level and, for a room, the remaining seconds."""
        attributes: dict[str, Any] = {"level": f"{self._level():.0f}%"}
        if (remaining := self._remaining()) is not None:
            attributes["remaining"] = remaining
        return attributes

    async def _async_start(self, level: float, preset: str) -> None:
        room_ids = self._check_rooms()
        if preset not in BOOST_DURATION_PRESETS:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_preset",
                translation_placeholders={"preset": preset},
            )
        self._current_preset = preset
        try:
            await self.coordinator.async_start_boost(
                room_ids, level, BOOST_DURATION_PRESETS[preset]
            )
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="boost_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_stop(self) -> None:
        room_ids = self._check_rooms()
        try:
            await self.coordinator.async_stop_boost(room_ids)
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="boost_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Start a boost; anything not given comes from the zone's defaults."""
        if percentage == 0:
            await self._async_stop()
            return
        defaults = self._defaults()
        level = percentage_to_level(percentage) if percentage else defaults.level
        await self._async_start(level, preset_mode or defaults.duration_preset)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the boost."""
        await self._async_stop()

    @override
    async def async_set_percentage(self, percentage: int) -> None:
        """Start or change a boost at this level; 0 stops it."""
        if percentage == 0:
            await self._async_stop()
            return
        await self._async_start(percentage_to_level(percentage), self.preset_mode)

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Start or change a boost with this duration, keeping the level."""
        await self._async_start(self._level(), preset_mode)


class HealthboxRoomBoostFan(_BoostFanMixin, HealthboxRoomEntity):
    """Boost for one room."""

    _attr_translation_key = "boost"

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, room: Room) -> None:
        """Initialize the fan."""
        HealthboxRoomEntity.__init__(self, coordinator, room, "boost_fan")
        self._defaults_key = room.id

    @property
    @override
    def available(self) -> bool:
        """Return whether this room's boost state could be read."""
        return super().available and self.room_id in self.coordinator.data.boost

    @override
    def _room_ids(self) -> list[int]:
        return [self.room_id] if self.room is not None else []

    @override
    def _is_active(self) -> bool:
        status = self.coordinator.data.boost.get(self.room_id)
        return bool(status and status.enable)

    @override
    def _running_level(self) -> float | None:
        status = self.coordinator.data.boost.get(self.room_id)
        return status.level if status else None

    @override
    def _remaining(self) -> int | None:
        status = self.coordinator.data.boost.get(self.room_id)
        return status.remaining if status else None

    @override
    def _running_timeout(self) -> int | None:
        status = self.coordinator.data.boost.get(self.room_id)
        return status.timeout if status else None


class HealthboxAllRoomsBoostFan(_BoostFanMixin, HealthboxEntity):
    """Boost every room at once, at one shared level and duration.

    Mirrors Renson's app: the device has no such resource, so this calls each
    room's boost. On only while every room boosts.
    """

    _attr_translation_key = "boost_all"
    _defaults_key = BOOST_DEFAULTS_ALL_ROOMS_KEY

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator) -> None:
        """Initialize the fan."""
        HealthboxEntity.__init__(self, coordinator, "boost_all_fan")

    @override
    def _room_ids(self) -> list[int]:
        return [
            room.id
            for room in self.coordinator.data.healthbox.rooms
            if room.id in self.coordinator.data.boost
        ]

    @override
    def _is_active(self) -> bool:
        boost = self.coordinator.data.boost
        return bool(boost) and all(status.enable for status in boost.values())

    @override
    def _running_level(self) -> float | None:
        """Return the shared level, only when every room runs the same one."""
        levels = {status.level for status in self.coordinator.data.boost.values()}
        return levels.pop() if len(levels) == 1 else None

    @override
    def _running_timeout(self) -> int | None:
        """Return the shared duration, only when every room runs the same one."""
        timeouts = {status.timeout for status in self.coordinator.data.boost.values()}
        return timeouts.pop() if len(timeouts) == 1 else None
