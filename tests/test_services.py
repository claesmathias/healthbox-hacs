"""Tests for the integration's services."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.healthbox.const import DOMAIN

from .conftest import SERIAL, FakeHealthbox, get_device, setup_entry


async def test_start_and_stop_boost(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The services address a room through its device."""
    await setup_entry(hass, config_entry)
    room = get_device(hass, f"{SERIAL}_2")
    await hass.services.async_call(
        DOMAIN, "start_room_boost",
        {"device_id": room.id, "boost_level": 150, "boost_timeout": 20}, blocking=True,
    )
    assert device.writes[-1] == ("PUT", "/v1/api/boost/2", {"enable": True, "level": 150, "timeout": 1200})
    assert hass.states.get("fan.bathroom_boost").state == "on"
    await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": room.id}, blocking=True)
    assert device.writes[-1] == ("PUT", "/v1/api/boost/2", {"enable": False})


async def test_change_profile(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Profile names are accepted in any case."""
    await setup_entry(hass, config_entry)
    room = get_device(hass, f"{SERIAL}_3")
    await hass.services.async_call(
        DOMAIN, "change_room_profile", {"device_id": room.id, "profile_name": "Eco"}, blocking=True
    )
    assert device.writes[-1] == ("PUT", "/v2/api/data/current/room/3/profile_name", "eco")
    with pytest.raises(Exception):  # noqa: B017 - voluptuous Invalid
        await hass.services.async_call(
            DOMAIN, "change_room_profile", {"device_id": room.id, "profile_name": "turbo"}, blocking=True
        )


async def test_invalid_targets(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Unknown devices and the unit device are rejected clearly."""
    await setup_entry(hass, config_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": "nope"}, blocking=True)
    unit = get_device(hass, config_entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": unit.id}, blocking=True)


async def test_multiple_entries(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, aioclient_mock) -> None:
    """Each room goes to its own Healthbox, and unloading one keeps the services."""
    await setup_entry(hass, config_entry)
    other = MockConfigEntry(domain=DOMAIN, unique_id="OTHER", data={CONF_HOST: "192.0.2.10", CONF_API_KEY: "k"},
                            minor_version=2, entry_id="02OTHER")
    # Same fake device answers, but the entry's unique_id differs.
    await setup_entry(hass, other)
    room = get_device(hass, "OTHER_4")
    assert room is not None
    await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": room.id}, blocking=True)
    assert device.writes[-1] == ("PUT", "/v1/api/boost/4", {"enable": False})

    assert await hass.config_entries.async_unload(other.entry_id)
    room = get_device(hass, f"{SERIAL}_4")
    await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": room.id}, blocking=True)

    other_room = get_device(hass, "OTHER_4")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "stop_room_boost", {"device_id": other_room.id}, blocking=True)
