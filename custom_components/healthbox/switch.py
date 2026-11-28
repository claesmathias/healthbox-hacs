"""Switch platform for the Renson Healthbox integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import HealthboxApiClient, HealthboxError
from .const import DOMAIN
from .coordinator import (
    HealthboxConfigEntry,
    HealthboxCoordinatorData,
    HealthboxDataUpdateCoordinator,
)
from .entity import HealthboxEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class HealthboxSwitchDescription(SwitchEntityDescription):
    """Describes a device-wide on/off setting."""

    is_on_fn: Callable[[HealthboxCoordinatorData], bool | None]
    set_fn: Callable[[HealthboxApiClient, bool], Awaitable[None]]
    attributes_fn: Callable[[HealthboxCoordinatorData], dict[str, Any] | None] | None = None


def _breeze_attributes(data: HealthboxCoordinatorData) -> dict[str, Any] | None:
    """Breeze's timing, in seconds, as the device reports it."""
    if data.breeze is None:
        return None
    values = {
        "min_hold_time": data.breeze.min_hold_time,
        "ramp_time": data.breeze.ramp_time,
    }
    return {key: value for key, value in values.items() if value is not None} or None


SWITCHES: tuple[HealthboxSwitchDescription, ...] = (
    HealthboxSwitchDescription(
        # The device's `program.enable` is true when the fixed schedule runs,
        # i.e. when demand control is off, so both directions are inverted.
        key="demand_control",
        translation_key="demand_control",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda data: not data.decision.program_enabled if data.decision else None,
        set_fn=lambda client, on: client.async_set_program_enable(not on),
    ),
    HealthboxSwitchDescription(
        key="silent",
        translation_key="silent",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda data: (
            data.decision.silent.enable if data.decision and data.decision.silent else None
        ),
        set_fn=lambda client, on: client.async_set_silent_enable(on),
    ),
    HealthboxSwitchDescription(
        key="breeze",
        translation_key="breeze",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda data: data.breeze.enable if data.breeze else None,
        set_fn=lambda client, on: client.async_set_breeze_enable(on),
        attributes_fn=_breeze_attributes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switches. They need an active API key."""
    coordinator = entry.runtime_data
    if coordinator.advanced:
        async_add_entities(HealthboxSwitch(coordinator, d) for d in SWITCHES)


class HealthboxSwitch(HealthboxEntity, SwitchEntity):
    """A device-wide on/off setting."""

    entity_description: HealthboxSwitchDescription

    def __init__(
        self, coordinator: HealthboxDataUpdateCoordinator, description: HealthboxSwitchDescription
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return whether the setting could be read."""
        return super().available and self.is_on is not None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the setting's state."""
        return self.entity_description.is_on_fn(self.coordinator.data)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, if this switch has any."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.data)

    async def _async_set(self, on: bool) -> None:
        try:
            await self.entity_description.set_fn(self.coordinator.client, on)
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.coordinator.async_refresh_after_write()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_set(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_set(False)
