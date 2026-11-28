"""Tests for the boost fans and their default-level/duration entities."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache

from homeassistant.components.fan import (
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_PERCENTAGE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

from custom_components.healthbox.fan import level_to_percentage, percentage_to_level

from .conftest import FakeHealthbox, setup_entry

TOILET = "fan.toilet_boost"
ALL = "fan.healthbox_3_0_boost_all_rooms"


def _boost_writes(device: FakeHealthbox) -> list[tuple[str, dict]]:
    return [(path, body) for method, path, body in device.writes if path.startswith("/v1/api/boost/")]


async def _call(hass: HomeAssistant, service: str, entity_id: str, **data) -> None:
    await hass.services.async_call(
        FAN_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


@pytest.mark.parametrize(("level", "percentage"), [(10, 1), (105, 50), (200, 100)])
def test_rescaling(level: int, percentage: int) -> None:
    """The fan's 1-100% maps onto the device's 10-200%."""
    assert level_to_percentage(level) == percentage
    assert abs(percentage_to_level(percentage) - level) <= 1


async def test_initial_state(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Off, with the device's own defaults seeded."""
    await setup_entry(hass, config_entry)
    state = hass.states.get(TOILET)
    assert state.state == "off"
    assert state.attributes[ATTR_PERCENTAGE] == 0
    assert state.attributes[ATTR_PRESET_MODE] == "15 min"
    assert state.attributes["level"] == "100%"
    assert state.attributes["remaining"] == 0
    assert "10 min" in state.attributes["preset_modes"]


async def test_toggle_uses_defaults(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A plain turn_on uses the default level and duration entities."""
    await setup_entry(hass, config_entry)
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: "number.toilet_default_boost_level", "value": 150}, blocking=True
    )
    await hass.services.async_call(
        "select", "select_option",
        {ATTR_ENTITY_ID: "select.toilet_default_boost_duration", "option": "1 hour"}, blocking=True,
    )
    await _call(hass, SERVICE_TURN_ON, TOILET)
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": True, "level": 150, "timeout": 3600})
    state = hass.states.get(TOILET)
    assert state.state == "on"
    assert state.attributes["level"] == "150%"
    assert state.attributes[ATTR_PRESET_MODE] == "1 hour"
    assert hass.states.get("binary_sensor.toilet_boost_status").state == "on"
    assert hass.states.get("sensor.toilet_boost_end_time").state not in ("unknown", "unavailable")
    assert hass.states.get("sensor.toilet_boost_remaining_formatted").state == "1h 0m 0s"


async def test_turn_on_with_values(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Explicit values override the defaults for that boost only."""
    await setup_entry(hass, config_entry)
    await _call(hass, SERVICE_TURN_ON, TOILET, percentage=100, preset_mode="5 min")
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": True, "level": 200, "timeout": 300})
    assert hass.states.get("number.toilet_default_boost_level").state == "100"


async def test_set_percentage_and_preset(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Changing the level keeps the duration and vice versa; 0% stops."""
    await setup_entry(hass, config_entry)
    await _call(hass, SERVICE_SET_PRESET_MODE, TOILET, preset_mode="20 min")
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": True, "level": 100, "timeout": 1200})
    await _call(hass, SERVICE_SET_PERCENTAGE, TOILET, percentage=50)
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": True, "level": percentage_to_level(50), "timeout": 1200})
    await _call(hass, SERVICE_SET_PRESET_MODE, TOILET, preset_mode="45 min")
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": True, "level": percentage_to_level(50), "timeout": 2700})
    await _call(hass, SERVICE_SET_PERCENTAGE, TOILET, percentage=0)
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": False})
    assert hass.states.get(TOILET).state == "off"


async def test_turn_off_and_button(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Turning off and the stop button both stop the boost."""
    await setup_entry(hass, config_entry)
    await _call(hass, SERVICE_TURN_ON, TOILET)
    await _call(hass, SERVICE_TURN_OFF, TOILET)
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": False})
    await _call(hass, SERVICE_TURN_ON, TOILET)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.toilet_stop_boost"}, blocking=True)
    assert _boost_writes(device)[-1] == ("/v1/api/boost/1", {"enable": False})
    assert hass.states.get(TOILET).state == "off"


async def test_boost_started_elsewhere(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A boost started from Renson's app shows its real level."""
    await setup_entry(hass, config_entry)
    device.boost["1"].update(enable=True, level=180.0, remaining=400, timeout=2700)
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(TOILET)
    assert state.state == "on"
    assert state.attributes["level"] == "180%"
    assert state.attributes[ATTR_PERCENTAGE] == level_to_percentage(180)
    assert state.attributes["remaining"] == 400
    assert state.attributes[ATTR_PRESET_MODE] == "45 min"


async def test_boost_all(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Boost all starts every room at one level; on only when all rooms boost."""
    await setup_entry(hass, config_entry)
    await _call(hass, SERVICE_TURN_ON, ALL, percentage=50, preset_mode="10 min")
    writes = _boost_writes(device)
    assert len(writes) == 7
    assert all(body == {"enable": True, "level": percentage_to_level(50), "timeout": 600} for _, body in writes)
    assert hass.states.get(ALL).state == "on"
    assert hass.states.get(ALL).attributes["level"] == f"{percentage_to_level(50)}%"

    await _call(hass, SERVICE_TURN_OFF, TOILET)
    assert hass.states.get(ALL).state == "off"
    await _call(hass, SERVICE_TURN_OFF, ALL)
    assert all(body == {"enable": False} for _, body in _boost_writes(device)[-7:])


async def test_boost_all_partial_failure(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Rooms that fail are reported; the others still boost."""
    await setup_entry(hass, config_entry)
    device.fail["/v1/api/boost/3"] = 500
    with pytest.raises(HomeAssistantError, match=r"\[3\]"):
        await _call(hass, SERVICE_TURN_ON, ALL)
    assert hass.states.get(TOILET).state == "on"


async def test_room_failure_raises(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A failed write surfaces as an error to the user."""
    await setup_entry(hass, config_entry)
    device.fail["/v1/api/boost/1"] = "offline"
    with pytest.raises(HomeAssistantError):
        await _call(hass, SERVICE_TURN_ON, TOILET)


async def test_defaults_are_restored(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Default level and duration survive a restart."""
    mock_restore_cache(
        hass,
        [
            State("number.toilet_default_boost_level", "175", {}),
            State("select.toilet_default_boost_duration", "2 hours"),
            State("select.healthbox_3_0_default_boost_duration", "4 hours"),
        ],
    )
    await setup_entry(hass, config_entry)
    assert hass.states.get("select.toilet_default_boost_duration").state == "2 hours"
    assert hass.states.get(TOILET).attributes[ATTR_PRESET_MODE] == "2 hours"
    assert hass.states.get(ALL).attributes[ATTR_PRESET_MODE] == "4 hours"
    await _call(hass, SERVICE_TURN_ON, TOILET)
    assert _boost_writes(device)[-1][1]["timeout"] == 7200
