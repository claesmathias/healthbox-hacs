"""Tests for polling behavior: fallbacks, relocation, repairs and caching."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.healthbox.api import DiscoveryInfo
from custom_components.healthbox.const import DEFAULT_SCAN_INTERVAL, DOMAIN

from .conftest import HOST, SERIAL, FakeHealthbox, get_device, setup_entry


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def test_revoked_key_falls_back(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A key revoked at runtime keeps boost working and asks for reauth."""
    await setup_entry(hass, config_entry)
    device.key_state = "empty"
    device.fail["/v2/api/data/current"] = 403
    await _refresh(hass, config_entry)

    coordinator = config_entry.runtime_data
    assert not coordinator.advanced
    assert coordinator.last_update_success
    assert hass.states.get("fan.toilet_boost").state == "off"
    assert hass.states.get("switch.healthbox_3_0_demand_control").state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_v2_parse_failure_with_valid_key_fails_update(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """A broken v2 answer while the key is fine is a failed update, not a reauth."""
    await setup_entry(hass, config_entry)
    device.fail["/v2/api/data/current"] = 500
    await _refresh(hass, config_entry)
    assert not config_entry.runtime_data.last_update_success
    assert config_entry.runtime_data.advanced
    assert hass.states.get("fan.toilet_boost").state == STATE_UNAVAILABLE


async def test_keyless_falls_back_to_v1(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Without a key, a device that refuses v2 data is read over v1."""
    device.key_state = "empty"
    device.fail["/v2/api/data/current"] = 403
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={CONF_HOST: HOST}, minor_version=2)
    await setup_entry(hass, entry)
    assert hass.states.get("fan.toilet_boost").state == "off"
    assert hass.states.get("select.toilet_profile") is None


async def test_offline_then_back(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Entities go unavailable while offline and recover after."""
    await setup_entry(hass, config_entry)
    device.offline = True
    await _refresh(hass, config_entry)
    assert hass.states.get("sensor.toilet_temperature").state == STATE_UNAVAILABLE
    device.offline = False
    await _refresh(hass, config_entry)
    assert hass.states.get("sensor.toilet_temperature").state == "22.0"


async def test_optional_endpoint_failure_is_isolated(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """One failing settings endpoint only affects its own entities."""
    await setup_entry(hass, config_entry)
    device.fail["/v1/decision"] = 500
    device.fail["/v1/api/boost/1"] = 500
    await _refresh(hass, config_entry)
    assert hass.states.get("switch.healthbox_3_0_demand_control").state == STATE_UNAVAILABLE
    assert hass.states.get("fan.toilet_boost").state == STATE_UNAVAILABLE
    assert hass.states.get("fan.bathroom_boost").state == "off"
    assert hass.states.get("number.healthbox_3_0_breeze_temperature").state == "30.0"


async def test_relocates_after_ip_change(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, mock_broadcast: AsyncMock, aioclient_mock
) -> None:
    """When the device stops answering, a broadcast finds it and the host is updated."""
    await setup_entry(hass, config_entry)
    new_host = "192.0.2.77"
    mock_broadcast.return_value = [DiscoveryInfo(serial=SERIAL, ip=new_host)]
    aioclient_mock.get(f"http://{new_host}/v1/api/data/current", json=device.v1_data)
    device.offline = True
    await _refresh(hass, config_entry)
    await hass.async_block_till_done()
    assert config_entry.data[CONF_HOST] == new_host
    assert mock_broadcast.call_count == 1


async def test_relocate_only_once_per_outage(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, mock_broadcast: AsyncMock
) -> None:
    """The broadcast is not repeated on every failed poll."""
    await setup_entry(hass, config_entry)
    device.offline = True
    await _refresh(hass, config_entry)
    await _refresh(hass, config_entry)
    assert mock_broadcast.call_count == 1
    device.offline = False
    await _refresh(hass, config_entry)
    device.offline = True
    await _refresh(hass, config_entry)
    assert mock_broadcast.call_count == 2


async def test_device_errors_become_repairs(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """Each fault is a repair issue that disappears once cleared."""
    device.errors = [
        {"code": "10512", "time": "2026-01-01T00:00:00Z", "description": "Leak",
         "association_id": "a1", "severity": "critical"},
        {"code": "E042", "time": "2026-01-02T00:00:00Z", "description": "Odd",
         "association_id": "a2", "severity": "warning"},
    ]
    await setup_entry(hass, config_entry)
    registry = ir.async_get(hass)
    leak = registry.async_get_issue(DOMAIN, "device_error_01TESTENTRY_a1")
    assert leak.severity is ir.IssueSeverity.CRITICAL
    assert leak.translation_key == "device_error"
    assert leak.translation_placeholders["category"] == "Air leaks"
    assert registry.async_get_issue(DOMAIN, "device_error_01TESTENTRY_a2").translation_key == "device_error_unknown"
    errors = hass.states.get("sensor.healthbox_3_0_error_count")
    assert errors.state == "2"
    assert errors.attributes["code"] == "E042"

    device.errors = device.errors[1:]
    await _refresh(hass, config_entry)
    assert registry.async_get_issue(DOMAIN, "device_error_01TESTENTRY_a1") is None
    assert hass.states.get("sensor.healthbox_3_0_error_count").state == "1"


async def test_wifi_status_is_cached(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory, aioclient_mock
) -> None:
    """Wi-Fi status is read at most every five minutes."""
    await setup_entry(hass, config_entry)

    def wifi_calls() -> int:
        return sum(1 for call in aioclient_mock.mock_calls if call[1].path.endswith("/wifi/client/status"))

    assert wifi_calls() == 1
    await _refresh(hass, config_entry)
    assert wifi_calls() == 1
    freezer.tick(timedelta(minutes=6))
    await _refresh(hass, config_entry)
    assert wifi_calls() == 2


async def test_ethernet_unit_skips_wifi(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A wired unit has no Wi-Fi entities."""
    device.global_info["IFTYPE"] = "ETHERNET"
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.healthbox_3_0_connection_type").state == "ETHERNET"
    assert hass.states.get("binary_sensor.healthbox_3_0_internet_access") is None
    assert hass.states.get("sensor.healthbox_3_0_wi_fi_status") is None


async def test_device_registry_follows_ip(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The unit device's web UI link and firmware follow the device."""
    await setup_entry(hass, config_entry)
    device.global_info["IP"] = "192.0.2.99"
    device.global_info["firmware version"] = "2.7.0"
    await _refresh(hass, config_entry)
    unit = get_device(hass, config_entry.entry_id)
    assert unit.configuration_url == "http://192.0.2.99"
    assert unit.sw_version == "2.7.0"


async def test_scheduled_polling(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The coordinator polls on its interval."""
    await setup_entry(hass, config_entry)
    device.v2_data["room"]["1"]["sensor"][0]["parameter"]["temperature"]["value"] = 25.5
    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL + 1))
    async_fire_time_changed(hass)
    # The scheduled poll runs as a background task, which block_till_done
    # only waits for when asked; without this the assert races the poll.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.toilet_temperature").state == "25.5"


async def test_errors_fall_back_to_app_endpoint(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """When /v2/device/error is missing, /v1/error (used by Renson's app) is read."""
    device.fail["/v2/device/error"] = 404
    device.errors = [{"code": "10899", "time": "t", "description": "Fan", "association_id": "f", "severity": "critical"}]
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.healthbox_3_0_error_count").state == "1"


async def test_clear_errors_button(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """The (opt-in) clear button clears every fault, and the repairs go with them."""
    from homeassistant.helpers import entity_registry as er

    device.errors = [{"code": "10512", "time": "t", "description": "d", "association_id": "a", "severity": "warning"}]
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    entity_id = "button.healthbox_3_0_clear_device_errors"
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    assert ("DELETE", "/v1/error/clear", None) in device.writes
    assert hass.states.get("sensor.healthbox_3_0_error_count").state == "0"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "device_error_01TESTENTRY_a") is None
