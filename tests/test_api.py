"""Tests for the HTTP client and response parsing."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.healthbox.api import (
    HealthboxApiClient,
    HealthboxAuthenticationError,
    HealthboxConnectionError,
    HealthboxInvalidResponseError,
    _parse_discovery,
    _parse_errors,
    categorize_aqi,
    categorize_error_code,
    parse_data_current,
)

from .conftest import API_KEY, HOST, SERIAL, FakeHealthbox, load_fixture


def test_parse_v2_data() -> None:
    """v2 rooms are keyed by id and carry sensors and profiles."""
    data = parse_data_current(load_fixture("v2-data-current.json"))
    assert data.serial == SERIAL
    assert data.description == "Healthbox 3.0"
    assert [room.id for room in data.rooms] == [1, 2, 3, 4, 5, 6, 7]
    toilet = data.room(1)
    assert toilet is not None
    assert toilet.name == "Toilet"
    assert toilet.profile_name == "health"
    co2 = toilet.sensor("indoor CO2")
    assert co2 is not None and not co2.is_available
    assert toilet.sensor("indoor temperature").value("temperature") == 22.0
    assert data.global_sensor("global air quality index").value("index") == 45.0


def test_parse_v1_data() -> None:
    """v1 rooms are a list and have no sensors or profiles."""
    data = parse_data_current(load_fixture("v1-data-current.json"))
    assert data.serial == SERIAL
    assert len(data.rooms) == 7
    assert all(room.profile_name is None for room in data.rooms)


def test_airflow_ratio_uses_nominal_plus_offset() -> None:
    """Airflow is flow / (nominal + offset), summed over valves."""
    data = parse_data_current(
        {
            "serial": "x",
            "room": {
                "1": {
                    "name": "Room",
                    "parameter": {"nominal": {"value": 40.0}, "offset": {"value": 10.0}},
                    "actuator": [
                        {"type": "air valve", "parameter": {"flow_rate": {"value": 20.0}}},
                        {"type": "air valve", "parameter": {"flow_rate": {"value": 5.0}}},
                    ],
                },
                "2": {"name": "No valve", "parameter": {"nominal": {"value": 40.0}}},
                "3": {
                    "name": "Zero",
                    "parameter": {"nominal": {"value": 0.0}},
                    "actuator": [{"parameter": {"flow_rate": {"value": 1.0}}}],
                },
            },
        }
    )
    assert data.room(1).airflow_ratio == pytest.approx(0.5)
    assert data.room(2).airflow_ratio is None
    assert data.room(3).airflow_ratio is None


@pytest.mark.parametrize("raw", [None, [], {"room": {}}, {"serial": "x", "room": {"1": {}}}])
def test_parse_data_rejects_bad_shapes(raw: object) -> None:
    """Malformed data/current raises a typed error."""
    with pytest.raises(HealthboxInvalidResponseError):
        parse_data_current(raw)


@pytest.mark.parametrize(
    ("value", "level"),
    [(0, "very_good"), (20, "very_good"), (20.1, "good"), (40, "good"), (55, "moderate"),
     (70, "moderate"), (99, "poor"), (100, "very_poor"), (250, "very_poor")],
)
def test_categorize_aqi(value: float, level: str) -> None:
    """AQI bands follow Renson's guidance."""
    assert categorize_aqi(value) == level


def test_errors_are_parsed_and_categorized() -> None:
    """Device errors get a category and a stable id."""
    errors = _parse_errors(
        load_fixture("v1-error.json") + [{"code": 10512, "description": "Leak"}, "junk"]
    )
    assert [e.code for e in errors] == ["E042", "W007", "10512"]
    assert errors[0].association_id == "abc123"
    assert errors[2].category == "Air leaks"
    assert errors[2].association_id == "10512_2"
    assert categorize_error_code("99") == "Unknown"
    with pytest.raises(HealthboxInvalidResponseError):
        _parse_errors({"not": "a list"})


def test_parse_discovery() -> None:
    """Discovery replies are parsed."""
    info = _parse_discovery(
        {"Description": "Healthbox 3.0", "IP": "192.0.2.5", "MAC": "AA", "serial": "S1",
         "Firmwareversion": "2.6.9"}
    )
    assert (info.serial, info.ip, info.mac, info.firmware_version) == ("S1", "192.0.2.5", "AA", "2.6.9")
    with pytest.raises(HealthboxInvalidResponseError):
        _parse_discovery({"IP": "x"})


async def test_client_reads_everything(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Every read endpoint parses the real captures."""
    client = HealthboxApiClient(HOST, async_get_clientsession(hass))
    assert (await client.async_get_boost(1)).default_timeout == 900
    assert (await client.async_get_global_info()).interface_type == "WIFI"
    assert (await client.async_get_wifi_status()).internet_connection is True
    assert (await client.async_get_fan()).rpm == 750.0
    status = await client.async_get_device_status()
    assert status.power == pytest.approx(11.2413, rel=1e-3)
    assert status.state == "done"
    assert status.state_progress == 100
    assert status.subtype == "HEALTHBOX3"
    assert status.error_count == 0
    assert status.leak_conductance == pytest.approx(0.594, rel=1e-2)
    info = await client.async_get_global_info()
    assert (info.date, info.time, info.timezone) == ("09/07/2026", "02:48:30", "Europe/Brussels")
    assert info.device_type == "HEALTHBOX3"
    breeze = await client.async_get_breeze()
    assert (breeze.enable, breeze.min_hold_time, breeze.ramp_time) == (True, 3600, 300)
    assert (await client.async_get_api_key_status()).options["disable_telemetry_data_allowed"] is True
    assert "/v1/device" in client.raw_responses
    assert await client.async_get_errors() == []
    decision = await client.async_get_decision()
    assert decision.program_enabled is False
    assert decision.global_minimum == 20.0
    assert decision.silent.start_time == "22:00:00"
    assert decision.silent.stop_time == "08:00:00"
    assert (await client.async_get_breeze()).average_temp == 30.0
    co2 = await client.async_get_room_co2_demand()
    assert co2[1].enable and not co2[2].enable
    assert (await client.async_get_api_key_status()).is_valid


async def test_client_writes(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Writes send the payloads the device expects."""
    client = HealthboxApiClient(HOST, async_get_clientsession(hass))
    await client.async_set_boost(3, enable=True, level=150, timeout=600)
    await client.async_set_boost(3, enable=False)
    await client.async_set_profile(2, "Intense")
    await client.async_set_silent_schedule(start_time="23:00:00", stop_time="07:00:00")
    await client.async_set_room_co2_threshold(1, minimum=700, maximum=850)
    assert device.writes[0] == ("PUT", "/v1/api/boost/3", {"enable": True, "level": 150, "timeout": 600})
    assert device.writes[1] == ("PUT", "/v1/api/boost/3", {"enable": False})
    assert device.writes[2] == ("PUT", "/v2/api/data/current/room/2/profile_name", "intense")
    silent = device.writes[3][2]["silent"]
    assert set(silent) == {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
    assert silent["sunday"] == [{"silent": True, "time": "23:00:00"}, {"silent": False, "time": "07:00:00"}]
    assert device.writes[4][2] == {"1": {"demand": {"CO2": {"static": {"minimum": 700, "maximum": 850}}}}}


async def test_key_activation(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Activation uploads the key and polls until the device accepts it."""
    client = HealthboxApiClient(HOST, async_get_clientsession(hass))
    device.key_state = "empty"
    assert not await client.async_activate_api_key_and_wait("wrong")
    assert device.writes == [("POST", "/v2/api/api_key", "wrong")]
    assert await client.async_activate_api_key_and_wait(API_KEY)


async def test_http_errors(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """HTTP failures map onto typed errors; reads are retried once, writes never."""
    client = HealthboxApiClient(HOST, async_get_clientsession(hass))
    aioclient_mock.get(f"http://{HOST}/v1/decision", status=403)
    aioclient_mock.get(f"http://{HOST}/v2/decision/breeze", status=500)
    aioclient_mock.get(f"http://{HOST}/v2/device/fan", text="not json")
    aioclient_mock.get(f"http://{HOST}/v2/device/error", content=b"\xff\xfe")
    aioclient_mock.get(f"http://{HOST}/v1/error", status=404)
    aioclient_mock.get(f"http://{HOST}/v1/api/boost/1", exc=TimeoutError())
    aioclient_mock.put(f"http://{HOST}/v1/api/boost/1", exc=TimeoutError())

    with pytest.raises(HealthboxAuthenticationError):
        await client.async_get_decision()
    with pytest.raises(HealthboxInvalidResponseError):
        await client.async_get_breeze()
    with pytest.raises(HealthboxInvalidResponseError):
        await client.async_get_fan()
    with pytest.raises(HealthboxInvalidResponseError):
        await client.async_get_errors()

    before = aioclient_mock.call_count
    with pytest.raises(HealthboxConnectionError):
        await client.async_get_boost(1)
    assert aioclient_mock.call_count - before == 2

    before = aioclient_mock.call_count
    with pytest.raises(HealthboxConnectionError):
        await client.async_set_boost(1, enable=False)
    assert aioclient_mock.call_count - before == 1


async def test_broadcast_discovery_collects_and_dedupes(hass: HomeAssistant) -> None:
    """Every reply in the window is parsed; repeats and junk are dropped."""
    import asyncio
    import json as jsonlib
    from unittest.mock import MagicMock, patch

    from custom_components.healthbox.api import async_discover_broadcast

    reply = {"Description": "Healthbox 3.0", "IP": "192.0.2.5", "serial": "S1"}
    transport = MagicMock()

    async def fake_endpoint(factory, **kwargs):
        assert kwargs["allow_broadcast"] is True
        protocol = factory()
        for data in (jsonlib.dumps(reply), jsonlib.dumps(reply), "not json", jsonlib.dumps({"x": 1})):
            protocol.datagram_received(data.encode(), ("192.0.2.5", 49152))
        protocol.error_received(OSError("ignored"))
        return transport, protocol

    loop = asyncio.get_running_loop()
    with patch.object(loop, "create_datagram_endpoint", fake_endpoint):
        devices = await async_discover_broadcast(timeout=0)
    assert [(d.serial, d.ip) for d in devices] == [("S1", "192.0.2.5")]
    transport.sendto.assert_called_once_with(b"RENSON_DEVICE/JSON?", ("255.255.255.255", 49152))
    transport.close.assert_called_once()


def test_silent_schedule_per_day() -> None:
    """Every weekday is read; a differing day makes the schedule non-uniform."""
    from custom_components.healthbox.api import _parse_decision

    raw = load_fixture("v1-decision.json")
    silent = _parse_decision(raw).silent
    assert silent.is_uniform
    assert silent.days["sunday"] == ("22:00:00", "08:00:00")
    raw["silent"]["saturday"] = [{"silent": True, "time": "23:00:00"}, {"silent": False, "time": "09:00:00"}]
    silent = _parse_decision(raw).silent
    assert not silent.is_uniform
    assert silent.days["saturday"] == ("23:00:00", "09:00:00")


async def test_clock_offset_handles_both_date_orders() -> None:
    """The device date order is ambiguous; the reading nearer now wins."""
    from datetime import UTC, datetime

    from custom_components.healthbox.api import GlobalInfo
    from custom_components.healthbox.coordinator import _async_clock_offset

    now = datetime(2026, 7, 9, 0, 48, 0, tzinfo=UTC)  # 02:48 in Brussels (CEST)
    info = GlobalInfo(date="09/07/2026", time="02:48:30", timezone="Europe/Brussels")
    assert await _async_clock_offset(info, now) == pytest.approx(30)
    us_now = datetime(2026, 9, 7, 0, 48, 0, tzinfo=UTC)
    assert await _async_clock_offset(info, us_now) == pytest.approx(30)
    assert await _async_clock_offset(GlobalInfo(date="bad", time="x"), now) is None
    assert await _async_clock_offset(None, now) is None
