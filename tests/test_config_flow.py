"""Tests for the config, reconfigure, reauth, discovery and options flows."""

from __future__ import annotations

from unittest.mock import AsyncMock

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from custom_components.healthbox.api import DiscoveryInfo
from custom_components.healthbox.const import CONF_SCAN_INTERVAL, DOMAIN

from .conftest import API_KEY, HOST, SERIAL, FakeHealthbox, setup_entry

OTHER_HOST = "192.0.2.50"


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_manual_setup_without_key(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Enter an address, skip the key, get an entry."""
    device.key_state = "empty"
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: f" {HOST} "})
    assert result["step_id"] == "api_key"
    assert result["description_placeholders"] == {"serial": SERIAL}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Healthbox 3.0 ({SERIAL})"
    assert result["data"] == {CONF_HOST: HOST}
    assert result["result"].unique_id == SERIAL
    assert result["result"].minor_version == 2


async def test_manual_setup_with_key(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """A valid key is activated and stored."""
    device.key_state = "empty"
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: HOST, CONF_API_KEY: API_KEY}
    assert ("POST", "/v2/api/api_key", API_KEY) in device.writes


async def test_invalid_key_then_retry(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """A refused key shows an error and can be corrected."""
    device.key_state = "empty"
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: "nope"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_key_step_connection_error(hass: HomeAssistant, device: FakeHealthbox) -> None:
    """Losing the device during activation is reported as a connection error."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    device.offline = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: API_KEY})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_cannot_connect(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """An unreachable address shows an error."""
    aioclient_mock.get(f"http://{HOST}/v1/api/data/current", exc=TimeoutError())
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_not_a_healthbox(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Something that is not a Healthbox gives an unknown error."""
    aioclient_mock.get(f"http://{HOST}/v1/api/data/current", json={"hello": "world"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["errors"] == {"base": "unknown"}


async def test_already_configured(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The same serial cannot be added twice."""
    config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_discovery_single_device(hass: HomeAssistant, device: FakeHealthbox, mock_broadcast: AsyncMock) -> None:
    """One device found: confirm it, then the key step."""
    mock_broadcast.return_value = [DiscoveryInfo(serial=SERIAL, ip=HOST)]
    result = await _start(hass)
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"]["ip"] == HOST
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "api_key"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_discovery_skips_configured(
    hass: HomeAssistant, device: FakeHealthbox, mock_broadcast: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A configured device is not offered again."""
    config_entry.add_to_hass(hass)
    mock_broadcast.return_value = [DiscoveryInfo(serial=SERIAL, ip=HOST)]
    result = await _start(hass)
    assert result["step_id"] == "manual"


async def test_discovery_socket_error(hass: HomeAssistant, mock_broadcast: AsyncMock) -> None:
    """A broadcast socket error falls back to manual entry."""
    mock_broadcast.side_effect = OSError("no network")
    result = await _start(hass)
    assert result["step_id"] == "manual"


async def test_discovery_several_devices(hass: HomeAssistant, device: FakeHealthbox, mock_broadcast: AsyncMock) -> None:
    """Several devices found: pick one."""
    mock_broadcast.return_value = [
        DiscoveryInfo(serial=SERIAL, ip=HOST),
        DiscoveryInfo(serial="OTHER", ip=OTHER_HOST),
    ]
    result = await _start(hass)
    assert result["step_id"] == "discovery_select"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})
    assert result["step_id"] == "api_key"


async def test_dhcp_relocates_known_device(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """A known serial at a new DHCP address updates the stored host."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", json=device.v1_data)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip=OTHER_HOST, hostname="healthbox3x", macaddress="aabbccddeeff"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == OTHER_HOST


async def test_dhcp_unknown_device_is_ignored(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker
) -> None:
    """DHCP never creates new entries."""
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", json={**device.v1_data, "serial": "NEW"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip=OTHER_HOST, hostname="healthbox3x", macaddress="aabbccddeeff"),
    )
    assert result["reason"] == "no_matching_entry"


async def test_dhcp_unreachable(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """An unreachable DHCP candidate is ignored."""
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", exc=TimeoutError())
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip=OTHER_HOST, hostname="healthbox3x", macaddress="aabbccddeeff"),
    )
    assert result["reason"] == "cannot_connect"


async def test_integration_discovery_relocates(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """The coordinator's broadcast candidate is confirmed over HTTP first."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", json=device.v1_data)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_INTEGRATION_DISCOVERY}, data={CONF_HOST: OTHER_HOST}
    )
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == OTHER_HOST


async def test_reconfigure_keeps_key(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """A new address is saved; a blank key keeps the stored one."""
    await setup_entry(hass, config_entry)
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", json=device.v1_data)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: OTHER_HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {CONF_HOST: OTHER_HOST, CONF_API_KEY: API_KEY}
    # The flow reloads the entry in the background; let it finish so the
    # test does not end with a poll timer still scheduled. (The fake device
    # only answers at HOST, so the reload itself cannot succeed here.)
    await hass.async_block_till_done()


async def test_reconfigure_new_key(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A new key is validated before it is saved."""
    await setup_entry(hass, config_entry)
    device.valid_keys.add("new-key")
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_API_KEY: "new-key"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_API_KEY] == "new-key"
    # The flow reloads the entry in the background; let it finish so the
    # test does not end with a poll timer still scheduled.
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED


async def test_reconfigure_invalid_key(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """A refused key is reported and nothing is saved."""
    await setup_entry(hass, config_entry)
    device.key_state = "empty"
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_API_KEY: "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert config_entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure_wrong_device(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Another Healthbox at the new address is refused."""
    await setup_entry(hass, config_entry)
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", json={**device.v1_data, "serial": "OTHER"})
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: OTHER_HOST})
    assert result["reason"] == "wrong_device"
    assert config_entry.data[CONF_HOST] == HOST


async def test_reconfigure_cannot_connect(
    hass: HomeAssistant, device: FakeHealthbox, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """An unreachable new address shows an error."""
    await setup_entry(hass, config_entry)
    aioclient_mock.get(f"http://{OTHER_HOST}/v1/api/data/current", exc=TimeoutError())
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: OTHER_HOST})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Reauthentication validates and stores the new key."""
    await setup_entry(hass, config_entry)
    device.key_state = "empty"
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: "bad"})
    assert result["errors"] == {"base": "invalid_auth"}
    device.valid_keys.add("fresh")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: "fresh"})
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_KEY] == "fresh"
    # The flow reloads the entry in the background; let it finish so the
    # test does not end with a poll timer still scheduled.
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED


async def test_options_scan_interval(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """The poll interval can be changed and applies immediately."""
    await setup_entry(hass, config_entry)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_SCAN_INTERVAL: 42})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {CONF_SCAN_INTERVAL: 42}
    await hass.async_block_till_done()
    assert config_entry.runtime_data.update_interval.total_seconds() == 42
