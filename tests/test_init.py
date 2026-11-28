"""Tests for setup, unload, migration and device removal."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.healthbox.const import DOMAIN

from .conftest import HOST, SERIAL, FakeHealthbox, get_device, setup_entry


async def test_setup_with_key(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """With an active key every platform has entities."""
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.advanced
    for entity_id in (
        "sensor.toilet_temperature",
        "switch.healthbox_3_0_demand_control",
        "time.healthbox_3_0_silent_start_time",
        "number.healthbox_3_0_minimum_ventilation_level",
        "sensor.healthbox_3_0_power",
        "fan.toilet_boost",
        "button.toilet_stop_boost",
    ):
        assert hass.states.get(entity_id) is not None, entity_id


async def test_setup_without_key(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Without a key only the keyless entities are created."""
    device.key_state = "empty"
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={CONF_HOST: HOST}, minor_version=2)
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.advanced
    assert hass.states.get("sensor.toilet_temperature") is None
    assert hass.states.get("switch.healthbox_3_0_demand_control") is None
    assert hass.states.get("sensor.healthbox_3_0_power") is None
    assert hass.states.get("fan.toilet_boost").state == "off"
    assert hass.states.get("select.toilet_profile").state == "Health"
    assert hass.states.get("sensor.toilet_airflow_ventilation_rate").state == "20.0"
    assert not any(w[1] == "/v2/api/api_key" for w in device.writes)


async def test_key_activated_elsewhere_is_detected(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """A key active on the device is used even if none is stored."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={CONF_HOST: HOST}, minor_version=2)
    await setup_entry(hass, entry)
    assert entry.runtime_data.advanced
    assert hass.states.get("sensor.toilet_temperature") is not None


async def test_stored_key_is_reactivated(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A stored key the device forgot (e.g. after a reset) is uploaded again."""
    device.key_state = "empty"
    await setup_entry(hass, config_entry)
    assert ("POST", "/v2/api/api_key", "test-api-key") in device.writes
    assert config_entry.runtime_data.advanced


async def test_refused_key_starts_reauth(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A refused key keeps the entry running and asks for a new one."""
    device.key_state = "empty"
    device.valid_keys = set()
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert not config_entry.runtime_data.advanced
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_setup_retries_when_offline(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """An unreachable device makes setup retry later."""
    device.offline = True
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Unloading removes entities and the repair issues."""
    device.errors = [{"code": "10512", "time": "t", "description": "d", "association_id": "a", "severity": "warning"}]
    await setup_entry(hass, config_entry)
    from homeassistant.helpers import issue_registry as ir

    assert ir.async_get(hass).async_get_issue(DOMAIN, "device_error_01TESTENTRY_a")
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, "device_error_01TESTENTRY_a") is None
    # Services stay registered for other entries.
    assert hass.services.has_service(DOMAIN, "start_room_boost")


async def test_migration_from_host_unique_id(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """A host-based unique_id becomes the serial; room devices keep their identity."""
    old_uid = f"{DOMAIN}_{HOST}"
    entry = MockConfigEntry(domain=DOMAIN, unique_id=old_uid, data={CONF_HOST: HOST}, version=1, minor_version=1)
    entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    room_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{old_uid}_1")}, name="Toilet"
    )
    entity_registry = er.async_get(hass)
    entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}-1-1_boost_level",
        config_entry=entry, device_id=room_device.id, suggested_object_id="toilet_boost_level",
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == SERIAL
    assert entry.minor_version == 2
    migrated = device_registry.async_get(room_device.id)
    assert migrated.identifiers == {(DOMAIN, f"{SERIAL}_1")}
    assert entity_registry.async_get("sensor.toilet_boost_level").device_id == room_device.id
    assert hass.states.get("sensor.toilet_boost_level").state == "100.0"


async def test_migration_retries_when_offline(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """An unreachable device leaves the migration for the next start."""
    device.offline = True
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_{HOST}", data={CONF_HOST: HOST}, minor_version=1)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.minor_version == 1
    assert entry.unique_id == f"{DOMAIN}_{HOST}"


async def test_migration_of_serial_entry_only_bumps_version(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Entries that already use the serial just get the new minor version."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={CONF_HOST: HOST}, minor_version=1)
    await setup_entry(hass, entry)
    assert entry.minor_version == 2


async def test_remove_stale_room_device(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Only rooms the device no longer reports can be removed."""
    await setup_entry(hass, config_entry)
    assert await async_setup_component(hass, "config", {})
    device_registry = dr.async_get(hass)
    stale = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, f"{SERIAL}_99")}
    )
    current = get_device(hass, f"{SERIAL}_1")
    unit = get_device(hass, config_entry.entry_id)

    from custom_components.healthbox import async_remove_config_entry_device

    assert await async_remove_config_entry_device(hass, config_entry, stale)
    assert not await async_remove_config_entry_device(hass, config_entry, current)
    assert not await async_remove_config_entry_device(hass, config_entry, unit)


async def test_devices(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The unit device carries identity and network info; rooms link to it."""
    await setup_entry(hass, config_entry)
    unit = get_device(hass, config_entry.entry_id)
    assert unit.name == "Healthbox 3.0"
    assert unit.serial_number == SERIAL
    assert unit.sw_version == "2.6.9"
    assert unit.configuration_url == "http://192.0.2.10"
    assert (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff") in unit.connections
    room = get_device(hass, f"{SERIAL}_1")
    assert room.name == "Toilet"
    assert room.model == "Healthbox Room"
    assert room.via_device_id == unit.id
