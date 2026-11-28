"""Tests for sensor values, attributes and availability."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache_with_extra_data

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.healthbox.sensor import HealthboxEnergySensor, format_remaining

from .conftest import FakeHealthbox, setup_entry


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(None, None), (0, "0s"), (59, "59s"), (61, "1m 1s"), (3600, "1h 0m 0s"), (3723, "1h 2m 3s")],
)
def test_format_remaining(seconds: int | None, text: str | None) -> None:
    """Countdowns leave out leading zero units."""
    assert format_remaining(seconds) == text


async def test_room_sensors(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Room sensors read the captured values."""
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.toilet_temperature").state == "22.0"
    assert hass.states.get("sensor.toilet_humidity").state == "50.0"
    assert hass.states.get("sensor.toilet_volatile_organic_compounds").state == "500.0"
    assert hass.states.get("sensor.toilet_airflow_ventilation_rate").state == "20.0"
    # A CO2 sensor that has not reported yet is unavailable, not zero.
    assert hass.states.get("sensor.toilet_co2_concentration").state == STATE_UNAVAILABLE
    bedroom = hass.states.get("sensor.bedroom_air_quality_index")
    assert bedroom.state == "45.0"
    assert bedroom.attributes["qualification"] == "moderate"
    assert hass.states.get("sensor.bedroom_air_quality").state == "moderate"
    assert hass.states.get("sensor.toilet_boost_end_time").state == STATE_UNKNOWN


async def test_unit_sensors(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Unit sensors read the captured values."""
    await setup_entry(hass, config_entry)
    aqi = hass.states.get("sensor.healthbox_3_0_global_air_quality_index")
    assert aqi.state == "45.0"
    assert aqi.attributes == aqi.attributes | {
        "main_pollutant": "indoor CO2", "room": "Bedroom", "qualification": "moderate"
    }
    assert hass.states.get("sensor.healthbox_3_0_ventilation_level").state == "45.0"
    assert hass.states.get("sensor.healthbox_3_0_firmware_version").state == "2.6.9"
    assert hass.states.get("sensor.healthbox_3_0_fan_rpm").state == "750.0"
    assert float(hass.states.get("sensor.healthbox_3_0_power").state) == pytest.approx(11.24, abs=0.01)
    assert hass.states.get("binary_sensor.healthbox_3_0_internet_access").state == "on"
    assert hass.states.get("sensor.healthbox_3_0_wi_fi_status").state == "connected"


async def test_privacy_sensors_disabled_by_default(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """The SSID and the legacy internet sensor start disabled."""
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    for entity_id in ("sensor.healthbox_3_0_wi_fi_ssid", "sensor.healthbox_3_0_wi_fi_internet_connection"):
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_legacy_unique_ids(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Unique IDs match what earlier releases created, so nothing is duplicated."""
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    unique_ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)}
    entry_id = config_entry.entry_id
    expected = {
        f"{entry_id}-global_aqi",
        f"{entry_id}-error_count",
        f"{entry_id}-wifi_status",
        f"{entry_id}-wifi_internet_connection",
        f"{entry_id}-wifi_ssid",
        f"{entry_id}-fan_voltage",
        f"{entry_id}-fan_pressure",
        f"{entry_id}-fan_flow",
        f"{entry_id}-fan_power",
        f"{entry_id}-fan_rpm",
        f"{entry_id}-boost_all_fan",
        f"{entry_id}-boost_all_default_level",
        f"{entry_id}-boost_all_default_duration",
        f"{entry_id}-1-1_temperature",
        f"{entry_id}-1-1_humidity",
        f"{entry_id}-1-1_co2_concentration",
        f"{entry_id}-1-1_aqi",
        f"{entry_id}-1-1_voc",
        f"{entry_id}-1-1_boost_level",
        f"{entry_id}-1-1_boost_remaining",
        f"{entry_id}-1-1_boost_remaining_formatted",
        f"{entry_id}-1-1_airflow_ventilation_rate",
        f"{entry_id}-1-1_profile",
        f"{entry_id}-1-1_boost_status",
        f"{entry_id}-1-boost_fan",
        f"{entry_id}-1-boost_default_level",
        f"{entry_id}-1-boost_default_duration",
        f"{entry_id}-1-profile",
        f"{entry_id}-1-stop_boost_button",
    }
    assert expected <= unique_ids


async def test_energy_integration(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Energy is the trapezoid of consecutive power samples; long gaps count nothing."""
    await setup_entry(hass, config_entry)
    now = [1000.0]
    coordinator = config_entry.runtime_data
    sensor = HealthboxEnergySensor(coordinator, clock=lambda: now[0])
    sensor.hass = hass
    sensor.entity_id = "sensor.test_energy"
    sensor.async_write_ha_state = lambda: None

    coordinator.data.power = 100.0
    sensor._handle_coordinator_update()
    now[0] += 3600
    coordinator.data.power = 200.0
    sensor._handle_coordinator_update()
    assert sensor.native_value == pytest.approx(0.0)  # gap > 15 min
    now[0] += 600
    coordinator.data.power = 400.0
    sensor._handle_coordinator_update()
    assert sensor.native_value == pytest.approx((200 + 400) / 2 * 600 / 3_600_000)
    coordinator.data.power = None
    sensor._handle_coordinator_update()
    now[0] += 60
    coordinator.data.power = 400.0
    sensor._handle_coordinator_update()
    assert sensor.native_value == pytest.approx(0.05)  # nothing across the outage


async def test_energy_restored(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The energy total survives a restart."""
    mock_restore_cache_with_extra_data(
        hass,
        [(State("sensor.healthbox_3_0_energy", "1.5"),
          {"native_value": 1.5, "native_unit_of_measurement": "kWh"})],
    )
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.healthbox_3_0_energy").state == "1.5"
