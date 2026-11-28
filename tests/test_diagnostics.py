"""Tests for diagnostics, system health and translations."""

from __future__ import annotations

import json
from pathlib import Path

from pytest_homeassistant_custom_component.common import MockConfigEntry, get_system_health_info

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.healthbox.diagnostics import async_get_config_entry_diagnostics

from .conftest import API_KEY, HOST, SERIAL, FakeHealthbox, setup_entry

COMPONENT = Path(__file__).parents[1] / "custom_components" / "healthbox"


async def test_diagnostics_are_redacted(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry) -> None:
    """Diagnostics carry the data but no identifiers."""
    await setup_entry(hass, config_entry)
    result = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(result, default=str)
    for secret in (API_KEY, HOST, SERIAL, "AA:BB:CC:DD:EE:FF", "HomeNet", "W-0000-0001"):
        assert secret not in text, secret
    assert result["api_key_active"] is True
    assert len(result["data"]["healthbox"]["rooms"]) == 7
    assert result["data"]["decision"]["global_minimum"] == 20.0
    raw = result["raw_responses"]
    assert raw["/v1/device"]["state"]["id"] == "done"
    assert raw["/renson_core/v2/global"]["MAC"] == "**REDACTED**"
    assert raw["/v2/api/data/current"]["global"]["parameter"]["device name"] == "**REDACTED**"
    assert raw["/v2/api/api_key/status"]["state"] == "valid"
    # Endpoints the device does not have are recorded, not fatal.
    assert "error" in raw["/v1/constellation"]


async def test_system_health(hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, aioclient_mock) -> None:
    """System health reports state without identifiers."""
    assert await async_setup_component(hass, "system_health", {})
    await setup_entry(hass, config_entry)
    info = await get_system_health_info(hass, "healthbox")
    info["can_reach_device"] = await info["can_reach_device"]
    assert info == {
        "can_reach_device": "ok",
        "firmware_version": "2.6.9",
        "api_key_active": "yes",
        "poll_interval_seconds": 15,
        "last_poll_successful": "yes",
        "rooms": 7,
    }


async def test_every_entity_has_a_translated_name(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry
) -> None:
    """Each translation key used by an entity exists in every language."""
    await setup_entry(hass, config_entry)
    languages = {
        "strings": json.loads((COMPONENT / "strings.json").read_text()),
        "en": json.loads((COMPONENT / "translations" / "en.json").read_text()),
        "nl": json.loads((COMPONENT / "translations" / "nl.json").read_text()),
    }
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    registry = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        assert entry.translation_key, entry.entity_id
        for name, strings in languages.items():
            assert strings["entity"][entry.domain][entry.translation_key]["name"], (name, entry.entity_id)
        assert entry.translation_key in icons.get(entry.domain, {}) or entry.original_device_class, entry.entity_id
    assert languages["strings"] == languages["en"]
    nl, en = languages["nl"], languages["en"]

    def keys(d: dict, prefix: str = "") -> set[str]:
        out: set[str] = set()
        for k, v in d.items():
            out |= keys(v, f"{prefix}{k}.") if isinstance(v, dict) else {f"{prefix}{k}"}
        return out

    assert keys(nl) == keys(en)
