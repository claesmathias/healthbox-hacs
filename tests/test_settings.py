"""Tests for the device settings: switches, numbers, times and the profile select."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import FakeHealthbox, setup_entry


async def _call(hass: HomeAssistant, domain: str, service: str, entity_id: str, **data) -> None:
    await hass.services.async_call(domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True)


async def test_demand_control_is_inverted(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Demand control is the negation of the device's program.enable."""
    await setup_entry(hass, config_entry)
    entity_id = "switch.healthbox_3_0_demand_control"
    assert hass.states.get(entity_id).state == "on"
    await _call(hass, "switch", "turn_off", entity_id)
    assert device.writes[-1] == ("PUT", "/v1/decision", {"program": {"enable": True}})
    assert hass.states.get(entity_id).state == "off"
    await _call(hass, "switch", "turn_on", entity_id)
    assert device.writes[-1] == ("PUT", "/v1/decision", {"program": {"enable": False}})
    assert hass.states.get(entity_id).state == "on"


async def test_silent_switch(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The silent switch writes silent.enable as-is."""
    await setup_entry(hass, config_entry)
    entity_id = "switch.healthbox_3_0_silent_mode"
    assert hass.states.get(entity_id).state == "off"
    await _call(hass, "switch", "turn_on", entity_id)
    assert device.writes[-1] == ("PUT", "/v1/decision", {"silent": {"enable": True}})
    assert hass.states.get(entity_id).state == "on"


@pytest.mark.parametrize(
    ("entity_id", "initial", "value", "write"),
    [
        ("number.healthbox_3_0_minimum_ventilation_level", "20.0", 25, ("/v1/decision", {"minimum": 25.0})),
        ("number.healthbox_3_0_breeze_temperature", "30.0", 22, ("/v2/decision/breeze", {"average_temp": 22.0})),
        ("number.healthbox_3_0_silent_reduction", "5.0", 15, ("/v1/decision", {"silent": {"reduction": 15.0}})),
    ],
)
async def test_setting_numbers(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry,
    entity_id: str, initial: str, value: float, write: tuple,
) -> None:
    """Each device-wide number reads and writes its field."""
    await setup_entry(hass, config_entry)
    assert hass.states.get(entity_id).state == initial
    await _call(hass, "number", "set_value", entity_id, value=value)
    assert device.writes[-1] == ("PUT", *write)
    assert float(hass.states.get(entity_id).state) == value


async def test_number_out_of_range(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Home Assistant refuses values outside the device's range."""
    await setup_entry(hass, config_entry)
    with pytest.raises(Exception):  # noqa: B017 - ServiceValidationError
        await _call(hass, "number", "set_value", "number.healthbox_3_0_minimum_ventilation_level", value=50)
    assert not device.writes


async def test_co2_threshold(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Only rooms with CO2 demand control get a threshold; the span is kept."""
    await setup_entry(hass, config_entry)
    assert hass.states.get("number.bathroom_co2_threshold") is None
    entity_id = "number.toilet_co2_threshold"
    assert hass.states.get(entity_id).state == "800.0"
    await _call(hass, "number", "set_value", entity_id, value=1000)
    assert device.writes[-1] == (
        "PUT", "/v2/decision/room", {"1": {"demand": {"CO2": {"static": {"minimum": 850.0, "maximum": 1000.0}}}}}
    )
    assert hass.states.get(entity_id).state == "1000.0"


async def test_silent_times(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Changing one end of the schedule keeps the other, for every weekday."""
    await setup_entry(hass, config_entry)
    start = "time.healthbox_3_0_silent_start_time"
    stop = "time.healthbox_3_0_silent_stop_time"
    assert hass.states.get(start).state == "22:00:00"
    assert hass.states.get(stop).state == "08:00:00"
    await _call(hass, "time", "set_value", start, time="23:30:00")
    body = device.writes[-1][2]["silent"]
    assert body["friday"] == [{"silent": True, "time": "23:30:00"}, {"silent": False, "time": "08:00:00"}]
    assert hass.states.get(start).state == "23:30:00"
    await _call(hass, "time", "set_value", stop, time="06:45:00")
    assert device.writes[-1][2]["silent"]["monday"] == [
        {"silent": True, "time": "23:30:00"}, {"silent": False, "time": "06:45:00"}
    ]


async def test_settings_unavailable_when_unreadable(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """Settings go unavailable when /v1/decision cannot be read."""
    await setup_entry(hass, config_entry)
    device.fail["/v1/decision"] = 500
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    for entity_id in (
        "time.healthbox_3_0_silent_start_time",
        "switch.healthbox_3_0_silent_mode",
        "number.healthbox_3_0_silent_reduction",
        "sensor.healthbox_3_0_ventilation_level",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id


async def test_write_failure_raises(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A failed write surfaces as an error."""
    await setup_entry(hass, config_entry)
    device.fail["/v1/decision"] = 500
    with pytest.raises(HomeAssistantError):
        await _call(hass, "switch", "turn_on", "switch.healthbox_3_0_silent_mode")


async def test_profile_select(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The profile select writes the lowercase name the device uses."""
    await setup_entry(hass, config_entry)
    entity_id = "select.toilet_profile"
    assert hass.states.get(entity_id).attributes["options"] == ["Eco", "Health", "Intense"]
    await _call(hass, "select", "select_option", entity_id, option="Intense")
    assert device.writes[-1] == ("PUT", "/v2/api/data/current/room/1/profile_name", "intense")
    assert hass.states.get(entity_id).state == "Intense"
    assert hass.states.get("sensor.toilet_profile").state == "Intense"


async def test_breeze_switch(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Breeze on/off, as in Renson's app, writes /v2/decision/breeze."""
    await setup_entry(hass, config_entry)
    entity_id = "switch.healthbox_3_0_breeze"
    assert hass.states.get(entity_id).state == "on"
    await _call(hass, "switch", "turn_off", entity_id)
    assert device.writes[-1] == ("PUT", "/v2/decision/breeze", {"enable": False})
    assert hass.states.get(entity_id).state == "off"
