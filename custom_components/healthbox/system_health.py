"""System health for the Renson Healthbox integration.

Shows nothing that identifies the device or its owner (no host, MAC or
serial), so the page can be shared in a forum post.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components import system_health
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback

from .const import API_V2_API_KEY_STATUS, DOMAIN
from .coordinator import HealthboxConfigEntry


@callback
def async_register(
    hass: HomeAssistant, register: system_health.SystemHealthRegistration
) -> None:
    """Register the system health info callback."""
    register.async_register_info(system_health_info)


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


async def system_health_info(hass: HomeAssistant) -> dict[str, Any]:
    """Return the values shown on the system health page.

    With several units, each row lists one value per unit in setup order.
    """
    entries: list[HealthboxConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        return {}

    def row(values: list[Any]) -> Any:
        if len(values) == 1:
            return values[0]
        return "; ".join(f"#{i}: {v}" for i, v in enumerate(values, start=1))

    reachability: list[Any] = []
    for entry in entries:
        url = f"http://{entry.data[CONF_HOST]}{API_V2_API_KEY_STATUS}"
        if len(entries) == 1:
            reachability.append(system_health.async_check_can_reach_url(hass, url))
        else:
            result = await system_health.async_check_can_reach_url(hass, url)
            reachability.append(
                f"failed ({result.get('error', 'unknown')})" if isinstance(result, dict) else result
            )

    coordinators = [entry.runtime_data for entry in entries]
    return {
        "can_reach_device": row(reachability),
        "firmware_version": row([c.data.firmware_version or "unknown" for c in coordinators]),
        "api_key_active": row([_yes_no(c.advanced) for c in coordinators]),
        "poll_interval_seconds": row(
            [int(c.update_interval.total_seconds()) if c.update_interval else "unknown"
             for c in coordinators]
        ),
        "last_poll_successful": row([_yes_no(c.last_update_success) for c in coordinators]),
        "rooms": row([len(c.data.healthbox.rooms) for c in coordinators]),
    }
