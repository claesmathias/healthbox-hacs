"""Shared fixtures for the Renson Healthbox tests."""

from __future__ import annotations

from collections.abc import Generator
import copy
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant

from custom_components.healthbox.const import DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"
HOST = "192.0.2.10"
SERIAL = "250101P0000001"
API_KEY = "test-api-key"


def load_fixture(name: str) -> Any:
    """Load a JSON fixture."""
    return json.loads((FIXTURES / name).read_text())


class FakeHealthbox:
    """An in-memory Healthbox answering the local HTTP API.

    Tests change its attributes to shape the device's answers, and read
    `writes` to see what the integration sent.
    """

    def __init__(self) -> None:
        """Start from the real captures."""
        self.v1_data = load_fixture("v1-data-current.json")
        self.v2_data = load_fixture("v2-data-current.json")
        self.key_state = "valid"
        self.valid_keys = {API_KEY}
        boost = load_fixture("v1-boost-room1.json")
        self.boost = {room_id: copy.deepcopy(boost) for room_id in self.v2_data["room"]}
        self.decision = load_fixture("v1-decision.json")
        self.breeze = load_fixture("v2-decision-breeze.json")
        self.room_decision = load_fixture("v2-decision-room.json")
        self.global_info = load_fixture("renson-core-v2-global.json")
        self.wifi = load_fixture("wifi-client-status.json")
        self.fan = load_fixture("v2-device-fan.json")
        self.device = load_fixture("v1-device.json")
        self.errors: list[dict[str, Any]] = []
        # path -> "offline" | HTTP status, to make one endpoint fail.
        self.fail: dict[str, Any] = {}
        self.offline = False
        self.writes: list[tuple[str, str, Any]] = []

    def install(self, aioclient_mock: AiohttpClientMocker) -> None:
        """Route every request to this host through `_handle`."""
        pattern = re.compile(rf"^http://{re.escape(HOST)}/")
        for method in ("get", "put", "post", "delete"):
            aioclient_mock.request(method, pattern, side_effect=self._handle)

    def _response(
        self, method: str, url: URL, *, json_body: Any = None, status: int = 200, exc: Exception | None = None
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method, url, status=status, json=json_body, exc=exc
        )

    async def _handle(self, method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        path = url.path
        failure = self.fail.get(path)
        if self.offline or failure == "offline":
            return self._response(method, url, exc=aiohttp.ClientConnectionError("offline"))
        if isinstance(failure, int):
            return self._response(method, url, status=failure)

        method = method.upper()
        if method == "DELETE":
            self.writes.append((method, path, None))
            if path == "/v1/error/clear":
                self.errors = []
                return self._response(method, url)
            return self._response(method, url, status=404)
        if method in ("PUT", "POST"):
            body = json.loads(data) if isinstance(data, str) else data
            self.writes.append((method, path, body))
            return self._write(method, url, path, body)
        return self._read(method, url, path)

    def _read(self, method: str, url: URL, path: str) -> AiohttpClientMockResponse:
        advanced = self.key_state == "valid"
        if path == "/v1/api/data/current":
            return self._response(method, url, json_body=self.v1_data)
        if path == "/v2/api/data/current":
            return self._response(method, url, json_body=self.v2_data)
        if path == "/v2/api/api_key/status":
            return self._response(
                method,
                url,
                json_body={
                    "state": self.key_state,
                    "options": {
                        "disable_telemetry_data_allowed": True,
                        "local_sensor_data_allowed": advanced,
                    },
                },
            )
        if match := re.fullmatch(r"/v1/api/boost/(\d+)", path):
            room = self.boost.get(match.group(1))
            if room is None:
                return self._response(method, url, status=500)
            return self._response(method, url, json_body=room)
        simple = {
            "/renson_core/v2/global": self.global_info,
            "/renson_core/v1/wifi/client/status": self.wifi,
            "/v2/device/fan": self.fan,
            "/v2/device/error": self.errors,
            "/v1/error": self.errors,
        }
        if path in simple:
            return self._response(method, url, json_body=simple[path])
        keyed = {
            "/v1/device": self.device,
            "/v1/decision": self.decision,
            "/v2/decision/breeze": self.breeze,
            "/v2/decision/room": self.room_decision,
        }
        if path in keyed:
            if not advanced:
                return self._response(method, url, status=403)
            return self._response(method, url, json_body=keyed[path])
        return self._response(method, url, status=404)

    def _write(self, method: str, url: URL, path: str, body: Any) -> AiohttpClientMockResponse:
        if path == "/v2/api/api_key":
            if body in self.valid_keys:
                self.key_state = "valid"
            return self._response(method, url)
        if match := re.fullmatch(r"/v1/api/boost/(\d+)", path):
            room = self.boost.setdefault(match.group(1), {})
            room["enable"] = body["enable"]
            if body["enable"]:
                room["level"] = body.get("level", room.get("level", 100.0))
                room["timeout"] = body.get("timeout", room.get("timeout", 900))
                room["remaining"] = room["timeout"]
            else:
                room["remaining"] = 0
            return self._response(method, url)
        if match := re.fullmatch(r"/v2/api/data/current/room/(\d+)/profile_name", path):
            self.v2_data["room"][match.group(1)]["profile_name"] = body
            return self._response(method, url)
        if path == "/v1/decision":
            _deep_merge(self.decision, body)
            return self._response(method, url)
        if path == "/v2/decision/breeze":
            self.breeze.update(body)
            return self._response(method, url)
        if path == "/v2/decision/room":
            _deep_merge(self.room_decision, body)
            return self._response(method, url)
        return self._response(method, url, status=404)


def _deep_merge(target: dict[str, Any], update: dict[str, Any]) -> None:
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading the custom integration in every test."""


@pytest.fixture(autouse=True)
def no_delays() -> Generator[None]:
    """Skip the retry and key-activation waits."""
    with (
        patch("custom_components.healthbox.api._READ_RETRY_DELAY", 0),
        patch("custom_components.healthbox.api.API_KEY_STATUS_RETRY_DELAY", 0),
    ):
        yield


@pytest.fixture(autouse=True)
def mock_broadcast() -> Generator[AsyncMock]:
    """Make broadcast discovery find nothing unless a test says otherwise."""
    mock = AsyncMock(return_value=[])
    with (
        patch("custom_components.healthbox.config_flow.async_discover_broadcast", mock),
        patch("custom_components.healthbox.coordinator.async_discover_broadcast", mock),
    ):
        yield mock


@pytest.fixture
def device(aioclient_mock: AiohttpClientMocker) -> FakeHealthbox:
    """Return a fake device wired into Home Assistant's HTTP session."""
    fake = FakeHealthbox()
    fake.install(aioclient_mock)
    return fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry with an API key."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"Healthbox 3.0 ({SERIAL})",
        unique_id=SERIAL,
        data={CONF_HOST: HOST, CONF_API_KEY: API_KEY},
        version=1,
        minor_version=2,
        entry_id="01TESTENTRY",
    )


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """Add `entry` to Home Assistant and set it up."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def get_device(hass: HomeAssistant, identifier: str):
    """Return the device registry entry with this healthbox identifier."""
    from homeassistant.helpers import device_registry as dr

    registry = dr.async_get(hass)
    for entry in hass.config_entries.async_entries(DOMAIN):
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if (DOMAIN, identifier) in device.identifiers:
                return device
    return None
