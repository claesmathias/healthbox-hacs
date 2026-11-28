"""Async client for the Renson Healthbox 3 local HTTP API.

Parts of this module (the data models, the decision/breeze/room-decision
parsing, UDP discovery and the AQI bands) are adapted from
TrojanHorsePower/ha-healthbox3, MIT licensed, Copyright (c) 2026
TrojanHorsePower.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import math
from typing import Any, override

import aiohttp

from .const import (
    API_KEY_STATE_VALID,
    API_KEY_STATUS_ATTEMPTS,
    API_KEY_STATUS_RETRY_DELAY,
    API_RENSON_CORE_V1_WIFI_STATUS,
    API_RENSON_CORE_V2_GLOBAL,
    API_V1_BOOST,
    API_V1_DATA_CURRENT,
    API_V1_DECISION,
    API_V1_DEVICE,
    API_V1_ERROR,
    API_V1_ERROR_CLEAR,
    API_V2_API_KEY,
    API_V2_API_KEY_STATUS,
    API_V2_DATA_CURRENT,
    API_V2_DECISION_BREEZE,
    API_V2_DECISION_ROOM,
    API_V2_DEVICE_ERROR,
    API_V2_DEVICE_FAN,
    API_V2_PROFILE_NAME,
    DISCOVERY_MESSAGE,
    DISCOVERY_PORT,
    DISCOVERY_TIMEOUT,
    SILENT_WEEKDAYS,
)

_LOGGER = logging.getLogger(__name__)

_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
_READ_RETRY_DELAY = 1.0


class HealthboxError(Exception):
    """Base exception for Healthbox API errors."""


class HealthboxConnectionError(HealthboxError):
    """The device could not be reached."""


class HealthboxAuthenticationError(HealthboxError):
    """The device rejected the request or the API key."""


class HealthboxInvalidResponseError(HealthboxError):
    """The device answered with something this client cannot parse."""


# --- Data models -------------------------------------------------------------


@dataclass
class Parameter:
    """A value/unit pair, as found in every "parameter" block."""

    value: Any
    unit: str = ""


@dataclass
class Actuator:
    """An actuator (normally an air valve) attached to a room."""

    basic_id: int | None
    name: str
    type: str
    parameters: dict[str, Parameter] = field(default_factory=dict)


@dataclass
class Sensor:
    """A sensor in a room, or the unit's global air quality sensor.

    `parameters` can be empty on real hardware, e.g. a CO2 sensor that has
    not warmed up yet. That means "no reading yet", not an error.
    """

    basic_id: int | None
    name: str
    type: str
    parameters: dict[str, Parameter] = field(default_factory=dict)

    @property
    def is_available(self) -> bool:
        """Return whether the sensor has reported any data."""
        return bool(self.parameters)

    def value(self, *keys: str) -> Any:
        """Return the first present parameter value among `keys`."""
        for key in keys:
            if key in self.parameters:
                return self.parameters[key].value
        return None


@dataclass
class Room:
    """A ventilated room (zone)."""

    id: int
    name: str
    type: str
    parameters: dict[str, Parameter] = field(default_factory=dict)
    actuators: list[Actuator] = field(default_factory=list)
    sensors: list[Sensor] = field(default_factory=list)
    profile_name: str | None = None

    def sensor(self, sensor_type: str) -> Sensor | None:
        """Return this room's sensor of the given wire type, if any."""
        return next((s for s in self.sensors if s.type == sensor_type), None)

    @property
    def nominal_flow(self) -> float | None:
        """Return the room's nominal (rated) flow in m³/h."""
        param = self.parameters.get("nominal")
        return _finite_number(param.value) if param is not None else None

    @property
    def offset_flow(self) -> float:
        """Return the room's flow offset in m³/h (0 when absent)."""
        param = self.parameters.get("offset")
        value = _finite_number(param.value) if param is not None else None
        return value or 0.0

    @property
    def flow_rate(self) -> float | None:
        """Return the room's live flow in m³/h, summed over its air valves."""
        rates = [
            rate
            for actuator in self.actuators
            if (param := actuator.parameters.get("flow_rate")) is not None
            and (rate := _finite_number(param.value)) is not None
        ]
        return sum(rates) if rates else None

    @property
    def airflow_ratio(self) -> float | None:
        """Return the live flow as a fraction of nominal plus offset.

        Not bounded to 1: boost can drive the flow well past nominal.
        """
        nominal = self.nominal_flow
        flow_rate = self.flow_rate
        if nominal is None or flow_rate is None:
            return None
        reference = nominal + self.offset_flow
        if reference <= 0:
            return None
        return flow_rate / reference


@dataclass
class HealthboxData:
    """Parsed `data/current` (v1 or v2)."""

    device_type: str
    description: str
    serial: str
    warranty_number: str
    global_parameters: dict[str, Parameter] = field(default_factory=dict)
    rooms: list[Room] = field(default_factory=list)
    global_sensors: list[Sensor] = field(default_factory=list)

    def room(self, room_id: int) -> Room | None:
        """Return the room with this id, if the device reports it."""
        return next((r for r in self.rooms if r.id == room_id), None)

    def global_sensor(self, sensor_type: str) -> Sensor | None:
        """Return the global sensor of the given wire type, if any."""
        return next((s for s in self.global_sensors if s.type == sensor_type), None)


@dataclass
class BoostStatus:
    """A room's boost state, from `/v1/api/boost/{room}`."""

    enable: bool
    level: float
    timeout: int
    remaining: int
    default_level: float | None = None
    default_timeout: int | None = None


@dataclass
class ApiKeyStatus:
    """Result of `/v2/api/api_key/status`."""

    state: str
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        """Return whether privileged access is active on the device."""
        return self.state == API_KEY_STATE_VALID


@dataclass
class GlobalInfo:
    """Parsed `/renson_core/v2/global`."""

    firmware_version: str | None = None
    mac: str | None = None
    ip: str | None = None
    interface_type: str | None = None
    device_type: str | None = None
    # The device's own clock, as it reports it: "DD/MM/YYYY", "HH:MM:SS", an
    # IANA zone. Turned into a clock offset by the coordinator.
    date: str | None = None
    time: str | None = None
    timezone: str | None = None


@dataclass
class WifiStatus:
    """Parsed `/renson_core/v1/wifi/client/status`."""

    status: str | None = None
    ssid: str | None = None
    internet_connection: bool | None = None
    connection_error: str | None = None


@dataclass
class FanStatus:
    """The fan's own readings."""

    voltage: float | None = None
    pressure: float | None = None
    flow: float | None = None
    power: float | None = None
    rpm: float | None = None


@dataclass
class SilentSettings:
    """The silent (reduced-noise) schedule, from `/v1/decision`.

    The device stores a start/stop pair per weekday. This client reads
    Monday's pair and writes one pair to all seven days, matching how
    Renson's app presents the schedule.
    """

    enable: bool
    reduction: float
    start_time: str  # "HH:MM:SS"
    stop_time: str  # "HH:MM:SS"
    # Every weekday's (start, stop) pair, as stored on the device.
    days: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def is_uniform(self) -> bool:
        """Return whether every day uses the same pair (what the entities show)."""
        return len(set(self.days.values())) <= 1


@dataclass
class DeviceDecision:
    """Device-wide ventilation settings, from `/v1/decision`.

    `program_enabled` is the raw `program.enable` field. On real hardware it
    is true when the fixed schedule program runs, the opposite of demand
    control, so the demand control switch shows and writes its negation.
    """

    program_enabled: bool
    global_minimum: float
    global_ventilation_level: float | None
    silent: SilentSettings | None


@dataclass
class BreezeSettings:
    """Breeze (temperature-triggered night cooling), from `/v2/decision/breeze`."""

    average_temp: float
    enable: bool | None = None
    min_hold_time: int | None = None  # seconds
    ramp_time: int | None = None  # seconds


@dataclass
class DeviceStatus:
    """Parsed `/v1/device`: power, operating state and leakage figures.

    `state` is the device's process state ("done" when idle; other values
    were seen during calibration). The conductance and calibration-pressure
    blocks are internal and only kept raw for diagnostics.
    """

    power: float | None = None
    subtype: str | None = None
    state: str | None = None
    state_progress: float | None = None
    state_remaining: float | None = None
    error_count: int | None = None
    leak_conductance: float | None = None
    calibration_power: float | None = None


@dataclass
class RoomCO2Demand:
    """A room's static CO2 demand thresholds, from `/v2/decision/room`."""

    enable: bool
    minimum: float
    maximum: float


@dataclass
class DeviceError:
    """A device-reported fault."""

    code: str
    time: str
    description: str
    association_id: str
    severity: str
    category: str


# --- Parsing -----------------------------------------------------------------


def _finite_number(value: Any) -> float | None:
    """Return a finite number as float, else None (bools are not numbers)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _optional_str(value: Any) -> str | None:
    """Return a non-empty string, or None (the device uses "" for absent)."""
    return value if isinstance(value, str) and value else None


def _basic_id(raw: dict[str, Any]) -> int | None:
    """Return the basic id; v1 spells it "basic id", v2 "basic_id"."""
    return raw.get("basic_id", raw.get("basic id"))


def _parse_parameters(raw: Any) -> dict[str, Parameter]:
    if not isinstance(raw, dict):
        return {}
    return {
        name: Parameter(value=p.get("value"), unit=p.get("unit", "") or "")
        for name, p in raw.items()
        if isinstance(p, dict)
    }


def _parse_actuators(raw: Any) -> list[Actuator]:
    return [
        Actuator(
            basic_id=_basic_id(a),
            name=a.get("name", ""),
            type=a.get("type", ""),
            parameters=_parse_parameters(a.get("parameter")),
        )
        for a in raw or []
        if isinstance(a, dict)
    ]


def _parse_sensors(raw: Any) -> list[Sensor]:
    return [
        Sensor(
            basic_id=_basic_id(s),
            name=s.get("name", ""),
            type=s.get("type", ""),
            parameters=_parse_parameters(s.get("parameter")),
        )
        for s in raw or []
        if isinstance(s, dict)
    ]


def _parse_room(room_id: Any, raw: dict[str, Any]) -> Room:
    profile = raw.get("profile_name")
    return Room(
        id=int(room_id),
        name=raw["name"],
        type=raw.get("type", ""),
        parameters=_parse_parameters(raw.get("parameter")),
        actuators=_parse_actuators(raw.get("actuator")),
        sensors=_parse_sensors(raw.get("sensor")),
        profile_name=profile if isinstance(profile, str) and profile else None,
    )


def parse_data_current(raw: Any) -> HealthboxData:
    """Parse a v1 or v2 `data/current` response.

    v1 lists rooms as an array with an "id" field; v2 keys them by id.
    """
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected data/current response shape")
    try:
        rooms_raw = raw.get("room", [])
        if isinstance(rooms_raw, dict):
            rooms = [_parse_room(rid, r) for rid, r in rooms_raw.items()]
        else:
            rooms = [_parse_room(r["id"], r) for r in rooms_raw]
        global_block = raw.get("global")
        return HealthboxData(
            device_type=raw.get("device_type", ""),
            description=raw.get("description") or "Healthbox 3.0",
            serial=str(raw["serial"]),
            warranty_number=str(raw.get("warranty_number", "")),
            global_parameters=_parse_parameters(
                global_block.get("parameter") if isinstance(global_block, dict) else None
            ),
            rooms=sorted(rooms, key=lambda room: room.id),
            global_sensors=_parse_sensors(raw.get("sensor")),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise HealthboxInvalidResponseError(
            "Unexpected data/current response shape"
        ) from err


def _parse_boost(raw: Any) -> BoostStatus:
    try:
        return BoostStatus(
            enable=bool(raw["enable"]),
            level=float(raw["level"]),
            timeout=int(raw.get("timeout", 0)),
            remaining=int(raw.get("remaining", 0)),
            default_level=_finite_number(raw.get("default_level")),
            default_timeout=(
                int(raw["default_timeout"])
                if _finite_number(raw.get("default_timeout")) is not None
                else None
            ),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise HealthboxInvalidResponseError("Unexpected boost response shape") from err


def _parse_global_info(raw: Any) -> GlobalInfo:
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected global info response shape")
    clock = raw.get("datetime") if isinstance(raw.get("datetime"), dict) else {}
    return GlobalInfo(
        firmware_version=_optional_str(raw.get("firmware version")),
        mac=_optional_str(raw.get("MAC")),
        ip=_optional_str(raw.get("IP")),
        interface_type=_optional_str(raw.get("IFTYPE")),
        device_type=_optional_str(raw.get("device_type")),
        date=_optional_str(clock.get("date")),
        time=_optional_str(clock.get("time")),
        timezone=_optional_str(clock.get("timezone")),
    )


def _parse_wifi_status(raw: Any) -> WifiStatus:
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected Wi-Fi status response shape")
    internet = raw.get("internet_connection")
    return WifiStatus(
        status=_optional_str(raw.get("status")),
        ssid=_optional_str(raw.get("ssid")),
        internet_connection=internet if isinstance(internet, bool) else None,
        connection_error=_optional_str(raw.get("connection_error")),
    )


def _parse_fan(raw: Any) -> FanStatus:
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected fan response shape")
    return FanStatus(
        voltage=_finite_number(raw.get("voltage")),
        pressure=_finite_number(raw.get("pressure")),
        flow=_finite_number(raw.get("flow")),
        power=_finite_number(raw.get("power")),
        rpm=_finite_number(raw.get("rpm")),
    )


def _parse_device_status(raw: Any) -> DeviceStatus:
    """Parse `/v1/device`."""
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected /v1/device response shape")
    state = raw.get("state") if isinstance(raw.get("state"), dict) else {}
    conductance = raw.get("conductance") if isinstance(raw.get("conductance"), dict) else {}
    errors = raw.get("error")
    return DeviceStatus(
        power=_finite_number(raw.get("power")),
        subtype=_optional_str(raw.get("subtype")),
        state=_optional_str(state.get("id")),
        state_progress=_finite_number(state.get("progress")),
        state_remaining=_finite_number(state.get("remaining")),
        error_count=len(errors) if isinstance(errors, list) else None,
        leak_conductance=_finite_number(conductance.get("c_leak")),
        calibration_power=_finite_number(raw.get("c_mode_power")),
    )


def _parse_silent(raw: Any) -> SilentSettings | None:
    if not isinstance(raw, dict):
        return None
    def pair(day: Any) -> tuple[str, str]:
        schedule = {entry["silent"]: entry["time"] for entry in day}
        return str(schedule[True]), str(schedule[False])

    try:
        start, stop = pair(raw["monday"])
        days: dict[str, tuple[str, str]] = {}
        for weekday in SILENT_WEEKDAYS:
            try:
                days[weekday] = pair(raw[weekday])
            except (KeyError, TypeError):
                continue
        return SilentSettings(
            enable=bool(raw["enable"]),
            reduction=float(raw["reduction"]),
            start_time=start,
            stop_time=stop,
            days=days,
        )
    except (KeyError, TypeError, ValueError):
        return None


def _parse_decision(raw: Any) -> DeviceDecision:
    try:
        return DeviceDecision(
            program_enabled=bool(raw["program"]["enable"]),
            global_minimum=float(raw["minimum"]),
            global_ventilation_level=_finite_number(raw.get("global_ventilation_level")),
            silent=_parse_silent(raw.get("silent")),
        )
    except (KeyError, TypeError, ValueError) as err:
        raise HealthboxInvalidResponseError("Unexpected decision response shape") from err


def _parse_breeze(raw: Any) -> BreezeSettings:
    try:
        enable = raw.get("enable")
        hold = _finite_number(raw.get("min_hold_time"))
        ramp = _finite_number(raw.get("ramp_time"))
        return BreezeSettings(
            average_temp=float(raw["average_temp"]),
            enable=enable if isinstance(enable, bool) else None,
            min_hold_time=int(hold) if hold is not None else None,
            ramp_time=int(ramp) if ramp is not None else None,
        )
    except (KeyError, TypeError, ValueError) as err:
        raise HealthboxInvalidResponseError("Unexpected breeze response shape") from err


def _parse_room_decisions(raw: Any) -> dict[int, RoomCO2Demand]:
    if not isinstance(raw, dict):
        raise HealthboxInvalidResponseError("Unexpected room decision response shape")
    result: dict[int, RoomCO2Demand] = {}
    for room_id, room in raw.items():
        try:
            static = room["demand"]["CO2"]["static"]
            result[int(room_id)] = RoomCO2Demand(
                enable=bool(static["enable"]),
                minimum=float(static["minimum"]),
                maximum=float(static["maximum"]),
            )
        except (KeyError, TypeError, ValueError):
            # A room without CO2 demand control simply gets no threshold.
            continue
    return result


# Maps an error code's first 3 digits to a short category. Sourced from
# Renson's public help-center error index: a best-effort label, never relied
# on for anything but display.
_ERROR_CATEGORIES: dict[str, str] = {
    "100": "Control valves",
    "101": "Control valves",
    "102": "Valve collectors",
    "103": "Power",
    "104": "Valve collectors",
    "105": "Air leaks",
    "106": "Kitchen control valve",
    "107": "Kitchen control valve",
    "108": "Fan and main PCB",
    "109": "Control valves",
    "110": "Control valves",
    "111": "Control valves",
    "112": "Measurement error",
    "113": "Control valves",
    "300": "Fire protection mode",
    "301": "Clock failure",
}
UNKNOWN_ERROR_CATEGORY = "Unknown"


def categorize_error_code(code: str) -> str:
    """Map an error code to a short category, or "Unknown"."""
    return _ERROR_CATEGORIES.get(code[:3], UNKNOWN_ERROR_CATEGORY)


def _parse_errors(raw: Any) -> list[DeviceError]:
    if not isinstance(raw, list):
        raise HealthboxInvalidResponseError("Unexpected error list response shape")
    errors: list[DeviceError] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code", ""))
        errors.append(
            DeviceError(
                code=code,
                time=str(entry.get("time", "")),
                description=str(entry.get("description", "")),
                association_id=str(entry.get("association_id") or f"{code}_{index}"),
                severity=str(entry.get("severity", "warning")),
                category=categorize_error_code(code),
            )
        )
    return errors


# AQI qualification bands, from Renson's guidance: higher is worse, and values
# above 100 are possible.
_AQI_BANDS: tuple[tuple[float, str], ...] = (
    (20, "very_good"),
    (40, "good"),
    (70, "moderate"),
    (99, "poor"),
)
_AQI_WORST = "very_poor"
AQI_LEVELS: tuple[str, ...] = tuple(label for _, label in _AQI_BANDS) + (_AQI_WORST,)


def categorize_aqi(value: float) -> str:
    """Map an AQI value to one of Renson's five qualification bands."""
    for upper_bound, label in _AQI_BANDS:
        if value <= upper_bound:
            return label
    return _AQI_WORST


# --- Discovery ---------------------------------------------------------------


@dataclass
class DiscoveryInfo:
    """A parsed UDP discovery reply."""

    serial: str
    ip: str
    description: str = "Healthbox 3.0"
    mac: str | None = None
    firmware_version: str | None = None


def _parse_discovery(raw: Any) -> DiscoveryInfo:
    try:
        return DiscoveryInfo(
            serial=str(raw["serial"]),
            ip=str(raw["IP"]),
            description=raw.get("Description") or "Healthbox 3.0",
            mac=_optional_str(raw.get("MAC")),
            firmware_version=_optional_str(raw.get("Firmwareversion")),
        )
    except (KeyError, TypeError, AttributeError) as err:
        raise HealthboxInvalidResponseError("Unexpected discovery response shape") from err


class _BroadcastProtocol(asyncio.DatagramProtocol):
    """Collect every datagram received during the listening window."""

    def __init__(self) -> None:
        self.responses: list[bytes] = []

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.responses.append(data)

    @override
    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("Broadcast discovery socket error: %s", exc)


async def async_discover_broadcast(timeout: float = DISCOVERY_TIMEOUT) -> list[DiscoveryInfo]:
    """Broadcast a discovery request and return every device that answered.

    An empty list is a normal outcome: broadcast is often blocked by client
    isolation or VLANs. Socket errors are raised as OSError.
    """
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        _BroadcastProtocol, local_addr=("0.0.0.0", 0), allow_broadcast=True
    )
    try:
        transport.sendto(DISCOVERY_MESSAGE, ("255.255.255.255", DISCOVERY_PORT))
        await asyncio.sleep(timeout)
    finally:
        transport.close()

    devices: dict[str, DiscoveryInfo] = {}
    for data in protocol.responses:
        try:
            info = _parse_discovery(json.loads(data.decode()))
        except (json.JSONDecodeError, UnicodeDecodeError, HealthboxInvalidResponseError):
            _LOGGER.debug("Ignoring malformed discovery reply: %r", data)
            continue
        devices[info.serial] = info
    return list(devices.values())


# --- HTTP client -------------------------------------------------------------


class HealthboxApiClient:
    """Client for one Healthbox 3 on the local network."""

    def __init__(self, host: str, session: aiohttp.ClientSession) -> None:
        """Initialize. `session` should be Home Assistant's shared session."""
        self._host = host
        self._session = session
        self._base_url = f"http://{host}"
        # The device's embedded web server struggles with parallel requests.
        self._lock = asyncio.Lock()
        # The last answer to every GET, kept for the diagnostics download.
        self.raw_responses: dict[str, Any] = {}

    @property
    def host(self) -> str:
        """Return the host this client talks to."""
        return self._host

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Send one request, retrying a failed read once.

        Writes are never retried: repeating a boost command restarts its
        timer even when nothing else changes.
        """
        async with self._lock:
            try:
                result = await self._request_once(method, path, **kwargs)
            except HealthboxConnectionError:
                if method != "GET":
                    raise
                _LOGGER.debug("Retrying GET %s after a connection failure", path)
                await asyncio.sleep(_READ_RETRY_DELAY)
                result = await self._request_once(method, path, **kwargs)
            if method == "GET":
                self.raw_responses[path] = result
            return result

    async def _request_once(
        self, method: str, path: str, *, expect_json: bool = True, **kwargs: Any
    ) -> Any:
        try:
            async with self._session.request(
                method, f"{self._base_url}{path}", timeout=_REQUEST_TIMEOUT, **kwargs
            ) as resp:
                if resp.status in (401, 403):
                    raise HealthboxAuthenticationError(
                        f"{method} {path} returned HTTP {resp.status}"
                    )
                if not 200 <= resp.status < 300:
                    raise HealthboxInvalidResponseError(
                        f"{method} {path} returned HTTP {resp.status}"
                    )
                text = await resp.text()
        except TimeoutError as err:
            raise HealthboxConnectionError(f"Timeout talking to {self._host}") from err
        except UnicodeDecodeError as err:
            raise HealthboxInvalidResponseError(
                f"Undecodable answer from {method} {path}"
            ) from err
        except aiohttp.ClientError as err:
            raise HealthboxConnectionError(
                f"Error talking to {self._host}: {err}"
            ) from err

        if not expect_json or not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as err:
            raise HealthboxInvalidResponseError(
                f"Invalid JSON from {method} {path}"
            ) from err

    # --- reads ---------------------------------------------------------------

    async def async_get_v1_data(self) -> HealthboxData:
        """Fetch `/v1/api/data/current` (never needs a key)."""
        return parse_data_current(await self._request("GET", API_V1_DATA_CURRENT))

    async def async_get_v2_data(self) -> HealthboxData:
        """Fetch `/v2/api/data/current`."""
        return parse_data_current(await self._request("GET", API_V2_DATA_CURRENT))

    async def async_get_boost(self, room_id: int) -> BoostStatus:
        """Fetch one room's boost state."""
        return _parse_boost(await self._request("GET", API_V1_BOOST.format(room_id=room_id)))

    async def async_get_api_key_status(self) -> ApiKeyStatus:
        """Return whether privileged access is active on the device."""
        raw = await self._request("GET", API_V2_API_KEY_STATUS)
        if not isinstance(raw, dict) or not isinstance(raw.get("state"), str):
            raise HealthboxInvalidResponseError("Unexpected api_key/status response shape")
        options = raw.get("options")
        return ApiKeyStatus(
            state=raw["state"], options=options if isinstance(options, dict) else {}
        )

    async def async_get_global_info(self) -> GlobalInfo:
        """Fetch firmware version, MAC, IP and interface type."""
        return _parse_global_info(await self._request("GET", API_RENSON_CORE_V2_GLOBAL))

    async def async_get_wifi_status(self) -> WifiStatus:
        """Fetch the unit's Wi-Fi client status."""
        return _parse_wifi_status(
            await self._request("GET", API_RENSON_CORE_V1_WIFI_STATUS)
        )

    async def async_get_fan(self) -> FanStatus:
        """Fetch the fan's own readings."""
        return _parse_fan(await self._request("GET", API_V2_DEVICE_FAN))

    async def async_get_device_status(self) -> DeviceStatus:
        """Fetch the unit's power draw and operating state."""
        return _parse_device_status(await self._request("GET", API_V1_DEVICE))

    async def async_get_raw(self, path: str) -> Any:
        """Fetch any endpoint unparsed (used for diagnostics only)."""
        return await self._request("GET", path)

    async def async_get_errors(self) -> list[DeviceError]:
        """Fetch the faults the device currently reports.

        Tries the endpoint this integration has always used, then the one
        Renson's app uses.
        """
        try:
            return _parse_errors(await self._request("GET", API_V2_DEVICE_ERROR))
        except HealthboxConnectionError:
            raise
        except HealthboxError:
            return _parse_errors(await self._request("GET", API_V1_ERROR))

    async def async_get_decision(self) -> DeviceDecision:
        """Fetch device-wide ventilation settings."""
        return _parse_decision(await self._request("GET", API_V1_DECISION))

    async def async_get_breeze(self) -> BreezeSettings:
        """Fetch Breeze settings."""
        return _parse_breeze(await self._request("GET", API_V2_DECISION_BREEZE))

    async def async_get_room_co2_demand(self) -> dict[int, RoomCO2Demand]:
        """Fetch every room's CO2 demand thresholds."""
        return _parse_room_decisions(await self._request("GET", API_V2_DECISION_ROOM))

    # --- writes --------------------------------------------------------------

    async def async_set_boost(
        self, room_id: int, *, enable: bool, level: float | None = None, timeout: int | None = None
    ) -> None:
        """Start or stop a room's boost."""
        payload: dict[str, Any] = {"enable": enable}
        if level is not None:
            payload["level"] = level
        if timeout is not None:
            payload["timeout"] = timeout
        await self._request(
            "PUT", API_V1_BOOST.format(room_id=room_id), json=payload, expect_json=False
        )

    async def async_set_profile(self, room_id: int, profile: str) -> None:
        """Set a room's ventilation profile (eco, health or intense)."""
        await self._request(
            "PUT",
            API_V2_PROFILE_NAME.format(room_id=room_id),
            data=json.dumps(profile.lower()),
            headers={"Content-Type": "application/json"},
            expect_json=False,
        )

    async def async_activate_api_key(self, api_key: str) -> None:
        """Upload an API key. The device validates it asynchronously."""
        await self._request(
            "POST",
            API_V2_API_KEY,
            data=json.dumps(api_key),
            headers={"Content-Type": "application/json"},
            expect_json=False,
        )

    async def async_activate_api_key_and_wait(self, api_key: str) -> bool:
        """Upload a key and wait for the device to accept it.

        Returns whether privileged access is active afterwards.
        """
        await self.async_activate_api_key(api_key)
        for attempt in range(API_KEY_STATUS_ATTEMPTS):
            if (await self.async_get_api_key_status()).is_valid:
                return True
            if attempt < API_KEY_STATUS_ATTEMPTS - 1:
                await asyncio.sleep(API_KEY_STATUS_RETRY_DELAY)
        return False

    async def async_set_program_enable(self, enable: bool) -> None:
        """Write the raw `program.enable` field (see DeviceDecision)."""
        await self._request(
            "PUT", API_V1_DECISION, json={"program": {"enable": enable}}, expect_json=False
        )

    async def async_set_global_minimum(self, value: float) -> None:
        """Set the device-wide minimum ventilation level (%)."""
        await self._request("PUT", API_V1_DECISION, json={"minimum": value}, expect_json=False)

    async def async_set_silent_enable(self, enable: bool) -> None:
        """Enable or disable the silent schedule."""
        await self._request(
            "PUT", API_V1_DECISION, json={"silent": {"enable": enable}}, expect_json=False
        )

    async def async_set_silent_reduction(self, value: float) -> None:
        """Set the silent schedule's ventilation reduction (%)."""
        await self._request(
            "PUT", API_V1_DECISION, json={"silent": {"reduction": value}}, expect_json=False
        )

    async def async_set_silent_schedule(self, *, start_time: str, stop_time: str) -> None:
        """Set one start/stop pair ("HH:MM:SS") for every weekday."""
        day = [
            {"silent": True, "time": start_time},
            {"silent": False, "time": stop_time},
        ]
        await self._request(
            "PUT",
            API_V1_DECISION,
            json={"silent": dict.fromkeys(SILENT_WEEKDAYS, day)},
            expect_json=False,
        )

    async def async_clear_errors(self) -> None:
        """Clear every fault the device reports (there is no per-fault clear)."""
        await self._request("DELETE", API_V1_ERROR_CLEAR, expect_json=False)

    async def async_set_breeze_enable(self, enable: bool) -> None:
        """Turn Breeze on or off."""
        await self._request(
            "PUT", API_V2_DECISION_BREEZE, json={"enable": enable}, expect_json=False
        )

    async def async_set_breeze_temperature(self, value: float) -> None:
        """Set Breeze's trigger outdoor temperature (°C)."""
        await self._request(
            "PUT", API_V2_DECISION_BREEZE, json={"average_temp": value}, expect_json=False
        )

    async def async_set_room_co2_threshold(
        self, room_id: int, *, minimum: float, maximum: float
    ) -> None:
        """Set a room's static CO2 demand thresholds (ppm)."""
        await self._request(
            "PUT",
            API_V2_DECISION_ROOM,
            json={
                str(room_id): {
                    "demand": {"CO2": {"static": {"minimum": minimum, "maximum": maximum}}}
                }
            },
            expect_json=False,
        )
