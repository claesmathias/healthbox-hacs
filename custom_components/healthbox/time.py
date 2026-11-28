"""Time platform for the Renson Healthbox integration (silent schedule)."""

from __future__ import annotations

import datetime as dt
from typing import Any, override

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import HealthboxError, SilentSettings
from .const import DOMAIN
from .coordinator import HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import HealthboxEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the silent schedule times. They need an active API key."""
    coordinator = entry.runtime_data
    if coordinator.advanced:
        async_add_entities(
            [
                HealthboxSilentTime(coordinator, start=True),
                HealthboxSilentTime(coordinator, start=False),
            ]
        )


class HealthboxSilentTime(HealthboxEntity, TimeEntity):
    """When the silent schedule starts or stops.

    The same time applies to every day of the week. Writing one overwrites
    any per-day schedule set in Renson's app.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HealthboxDataUpdateCoordinator, *, start: bool) -> None:
        """Initialize the time entity."""
        key = "silent_start_time" if start else "silent_stop_time"
        super().__init__(coordinator, key)
        self._start = start
        self._attr_translation_key = key

    def _silent(self) -> SilentSettings | None:
        decision = self.coordinator.data.decision
        return decision.silent if decision else None

    @property
    @override
    def available(self) -> bool:
        """Return whether the schedule could be read."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> dt.time | None:
        """Return the configured time."""
        silent = self._silent()
        if silent is None:
            return None
        try:
            return dt.time.fromisoformat(silent.start_time if self._start else silent.stop_time)
        except ValueError:
            return None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the per-day schedule stored on the device.

        `uniform` is false when Renson's app has set different days; this
        entity shows Monday, and changing it sets every day.
        """
        silent = self._silent()
        if silent is None or not silent.days:
            return None
        return {
            "uniform": silent.is_uniform,
            "days": {day: f"{start}-{stop}" for day, (start, stop) in silent.days.items()},
        }

    @override
    async def async_set_value(self, value: dt.time) -> None:
        """Write the time, keeping the other end of the schedule."""
        silent = self._silent()
        if silent is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="settings_unavailable"
            )
        new = value.replace(microsecond=0).isoformat()
        try:
            await self.coordinator.client.async_set_silent_schedule(
                start_time=new if self._start else silent.start_time,
                stop_time=silent.stop_time if self._start else new,
            )
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.coordinator.async_refresh_after_write()
