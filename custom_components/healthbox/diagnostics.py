"""Diagnostics support for the Renson Healthbox integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import HealthboxConfigEntry

# Anything that identifies the device, its owner or their network.
TO_REDACT = {
    CONF_API_KEY,
    CONF_HOST,
    "serial",
    "warranty_number",
    "warranty",
    "valve_warranty",
    "device name",
    "street",
    "postal code",
    "city",
    "mac",
    "ip",
    "ssid",
    "unique_id",
    "title",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HealthboxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    diagnostics: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "version": f"{entry.version}.{entry.minor_version}",
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "api_key_active": coordinator.advanced,
        "last_update_success": coordinator.last_update_success,
        "update_interval_seconds": (
            coordinator.update_interval.total_seconds() if coordinator.update_interval else None
        ),
        "data": asdict(data),
        "boost_defaults": {
            str(key): asdict(value) for key, value in coordinator.boost_defaults.items()
        },
    }
    return async_redact_data(diagnostics, TO_REDACT)
