"""DataUpdateCoordinator for the Renson Healthbox integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NoReturn, override

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, discovery_flow, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    UNKNOWN_ERROR_CATEGORY,
    BoostStatus,
    BreezeSettings,
    DeviceDecision,
    DeviceError,
    DeviceStatus,
    FanStatus,
    GlobalInfo,
    HealthboxApiClient,
    HealthboxConnectionError,
    HealthboxData,
    HealthboxError,
    RoomCO2Demand,
    WifiStatus,
    async_discover_broadcast,
)
from .issues import Problem, async_report_problem, async_resolve_problem
from .const import (
    BOOST_DURATION_PRESETS,
    BOOST_LEVEL_RANGE,
    DEFAULT_BOOST_DURATION_PRESET,
    DEFAULT_BOOST_LEVEL,
    DOMAIN,
    LOGGER,
    API_KEY_CHECK_INTERVAL,
    CLOCK_OFFSET_PROBLEM_SECONDS,
    UPDATE_TIMEOUT,
    WIFI_STATUS_CACHE_TTL,
)

_ERROR_SEVERITY: dict[str, ir.IssueSeverity] = {
    "critical": ir.IssueSeverity.CRITICAL,
    "warning": ir.IssueSeverity.WARNING,
}

type HealthboxConfigEntry = ConfigEntry[HealthboxDataUpdateCoordinator]


@dataclass
class HealthboxCoordinatorData:
    """Everything one refresh read from the device.

    Optional blocks are None (or empty) when they could not be read, or need
    an API key that is not active. Entities built on them go unavailable
    rather than failing the whole refresh.
    """

    healthbox: HealthboxData
    polled_at: datetime
    boost: dict[int, BoostStatus] = field(default_factory=dict)
    global_info: GlobalInfo | None = None
    wifi: WifiStatus | None = None
    fan: FanStatus | None = None
    errors: list[DeviceError] | None = None
    device: DeviceStatus | None = None
    # Seconds the device clock runs ahead of Home Assistant (negative: behind).
    clock_offset: float | None = None
    decision: DeviceDecision | None = None
    breeze: BreezeSettings | None = None
    room_co2: dict[int, RoomCO2Demand] = field(default_factory=dict)

    @property
    def power(self) -> float | None:
        """Return the unit's power draw in watts, if known."""
        return self.device.power if self.device else None

    @property
    def firmware_version(self) -> str | None:
        """Return the firmware version, if known."""
        return self.global_info.firmware_version if self.global_info else None


@dataclass
class BoostDefaults:
    """What a plain boost toggle-on does for one zone.

    Written only by the "Default boost level"/"Default boost duration"
    entities (which restore it across restarts). Seeded once from the
    device's own per-room defaults when available.
    """

    level: int = DEFAULT_BOOST_LEVEL
    duration_preset: str = DEFAULT_BOOST_DURATION_PRESET


def _nearest_preset(timeout: int) -> str:
    return min(
        BOOST_DURATION_PRESETS, key=lambda label: abs(BOOST_DURATION_PRESETS[label] - timeout)
    )


def _seed_defaults(status: BoostStatus) -> BoostDefaults:
    defaults = BoostDefaults()
    if status.default_level is not None:
        low, high = BOOST_LEVEL_RANGE
        defaults.level = round(max(low, min(high, status.default_level)))
    if status.default_timeout:
        defaults.duration_preset = _nearest_preset(status.default_timeout)
    return defaults


async def _async_clock_offset(info: GlobalInfo | None, now: datetime) -> float | None:
    """Return how far the device clock is from `now`, in seconds.

    The capture shows "09/07/2026", which does not say whether the day or the
    month comes first. Both readings are tried and the one nearer `now` wins;
    a real clock is never months out, so the right one is always nearer.
    """
    if info is None or not (info.date and info.time):
        return None
    zone = await dt_util.async_get_time_zone(info.timezone) if info.timezone else None
    zone = zone or dt_util.get_default_time_zone()
    offsets = []
    for fmt in ("%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            local = datetime.strptime(f"{info.date} {info.time}", fmt).replace(tzinfo=zone)
        except ValueError:
            continue
        offsets.append((local - now).total_seconds())
    return min(offsets, key=abs) if offsets else None


class HealthboxDataUpdateCoordinator(DataUpdateCoordinator[HealthboxCoordinatorData]):
    """Poll the Healthbox and hold the latest data for every entity."""

    config_entry: HealthboxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HealthboxConfigEntry,
        client: HealthboxApiClient,
        *,
        advanced: bool,
        update_interval: timedelta,
    ) -> None:
        """Initialize the coordinator.

        `advanced` is whether an API key is active on the device.
        """
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.data[CONF_HOST]}",
            update_interval=update_interval,
        )
        self.client = client
        self.advanced = advanced
        self.boost_defaults: dict[int | str, BoostDefaults] = {}
        self._relocate_attempted = False
        self._v2_data_works = True
        self._tracked_issue_ids: set[str] = set()
        self._wifi_cache: WifiStatus | None = None
        self._wifi_cached_at: datetime | None = None
        self._key_checked_at: datetime | None = None
        # Registry id of the unit device, set by async_setup_entry.
        self.unit_device_id: str | None = None

    # --- boost defaults --------------------------------------------------

    def get_boost_defaults(self, key: int | str) -> BoostDefaults:
        """Return a zone's boost defaults, creating them if needed."""
        return self.boost_defaults.setdefault(key, BoostDefaults())

    # --- actions used by entities and services ---------------------------

    async def async_refresh_after_write(self) -> None:
        """Refresh straight away so a change shows without waiting.

        The debounced request_refresh can hold the old state for seconds,
        which makes a control look like it did nothing.
        """
        await self.async_refresh()

    async def async_start_boost(self, room_ids: list[int], level: float, timeout: int) -> None:
        """Start a boost in each room, then refresh.

        Raises HealthboxError listing the rooms that failed, after trying all.
        """
        await self._async_boost(room_ids, enable=True, level=level, timeout=timeout)

    async def async_stop_boost(self, room_ids: list[int]) -> None:
        """Stop the boost in each room, then refresh."""
        await self._async_boost(room_ids, enable=False)

    async def _async_boost(
        self,
        room_ids: list[int],
        *,
        enable: bool,
        level: float | None = None,
        timeout: int | None = None,
    ) -> None:
        if enable:
            active = [rid for rid in room_ids if (s := self.data.boost.get(rid)) and s.enable]
            if active:
                LOGGER.info(
                    "Restarting active boost for room(s) %s; the device restarts the "
                    "countdown from the new duration",
                    active,
                )
        results = await asyncio.gather(
            *(
                self.client.async_set_boost(rid, enable=enable, level=level, timeout=timeout)
                for rid in room_ids
            ),
            return_exceptions=True,
        )
        failed: list[int] = []
        for rid, result in zip(room_ids, results, strict=True):
            if isinstance(result, HealthboxError):
                LOGGER.error("Failed to %s boost for room %s: %s",
                             "start" if enable else "stop", rid, result)
                failed.append(rid)
            elif isinstance(result, BaseException):
                raise result
        await self.async_refresh_after_write()
        if failed:
            raise HealthboxError(f"Boost failed for room(s) {failed}")

    async def async_set_profile(self, room_id: int, profile: str) -> None:
        """Set a room's profile, then refresh."""
        await self.client.async_set_profile(room_id, profile)
        await self.async_refresh_after_write()

    # --- polling ---------------------------------------------------------

    @override
    async def _async_update_data(self) -> HealthboxCoordinatorData:
        async with asyncio.timeout(UPDATE_TIMEOUT):
            healthbox = await self._async_get_healthbox()
            await self._async_check_key()
            boost = await self._async_get_boost(healthbox)
            global_info = await self._optional(self.client.async_get_global_info, "global info")
            wifi = await self._async_get_wifi(global_info)
            fan = await self._optional(self.client.async_get_fan, "fan status")
            errors = await self._optional(self.client.async_get_errors, "device errors")
            device = decision = breeze = None
            room_co2: dict[int, RoomCO2Demand] = {}
            if self.advanced:
                device = await self._optional(self.client.async_get_device_status, "device")
                decision = await self._optional(self.client.async_get_decision, "decision")
                breeze = await self._optional(self.client.async_get_breeze, "breeze")
                room_co2 = (
                    await self._optional(self.client.async_get_room_co2_demand, "room CO2")
                    or {}
                )

        self._async_reconcile_error_issues(errors or [])
        self._async_sync_unit_device(global_info)
        polled_at = dt_util.utcnow()
        clock_offset = await _async_clock_offset(global_info, polled_at)
        self._async_track_internet(global_info, wifi)
        self._async_track_clock(clock_offset)
        return HealthboxCoordinatorData(
            healthbox=healthbox,
            polled_at=polled_at,
            clock_offset=clock_offset,
            boost=boost,
            global_info=global_info,
            wifi=wifi,
            fan=fan,
            errors=errors,
            device=device,
            decision=decision,
            breeze=breeze,
            room_co2=room_co2,
        )

    async def _optional[T](self, fetch: Callable[[], Awaitable[T]], what: str) -> T | None:
        """Run a non-essential read. A failure only makes its entities unavailable."""
        try:
            return await fetch()
        except HealthboxError as err:
            LOGGER.debug("Could not read %s: %s", what, err)
            return None

    async def _async_get_healthbox(self) -> HealthboxData:
        """Read `data/current`, preferring v2.

        v2 carries profiles and, with an active key, the room sensors. When the
        key stops being valid the integration keeps running on v1 data and
        asks for reauthentication, rather than taking every entity down.
        """
        if self._v2_data_works or self.advanced:
            try:
                data = await self.client.async_get_v2_data()
            except HealthboxConnectionError as err:
                await self._async_unreachable(err)
            except HealthboxError as err:
                if self.advanced and not await self._async_key_still_valid():
                    self._async_handle_key_invalid()
                elif not self.advanced:
                    LOGGER.debug("v2 data unavailable without an API key, using v1: %s", err)
                    self._v2_data_works = False
                else:
                    self._async_unexpected_response(err)
            else:
                self._async_reachable()
                return data

        try:
            data = await self.client.async_get_v1_data()
        except HealthboxConnectionError as err:
            await self._async_unreachable(err)
        except HealthboxError as err:
            self._async_unexpected_response(err)
        self._async_reachable()
        return data

    async def _async_unreachable(self, err: HealthboxError) -> NoReturn:
        """Look for the device elsewhere, note the outage and fail the poll."""
        await self._async_try_relocate()
        async_report_problem(
            self.hass,
            self.config_entry,
            Problem.UNREACHABLE,
            {"host": self.config_entry.data[CONF_HOST]},
        )
        raise UpdateFailed(f"Cannot reach the Healthbox: {err}") from err

    def _async_unexpected_response(self, err: HealthboxError) -> NoReturn:
        """Note an answer that could not be understood and fail the poll."""
        async_report_problem(
            self.hass, self.config_entry, Problem.UNEXPECTED_RESPONSE, {"error": str(err)}
        )
        raise UpdateFailed(f"Unexpected answer from the Healthbox: {err}") from err

    def _async_reachable(self) -> None:
        """Clear outage state after a successful read."""
        self._relocate_attempted = False
        async_resolve_problem(self.hass, self.config_entry, Problem.UNREACHABLE)
        async_resolve_problem(self.hass, self.config_entry, Problem.UNEXPECTED_RESPONSE)

    async def _async_check_key(self) -> None:
        """Recheck an active API key now and then.

        v2 data keeps answering after a key is revoked, so a failing read alone
        would not reveal it.
        """
        if not self.advanced:
            return
        now = dt_util.utcnow()
        if self._key_checked_at is not None and now - self._key_checked_at < API_KEY_CHECK_INTERVAL:
            return
        self._key_checked_at = now
        status = await self._optional(self.client.async_get_api_key_status, "API key status")
        if status is not None and not status.is_valid:
            self._async_handle_key_invalid()

    def _async_track_internet(self, global_info: GlobalInfo | None, wifi: WifiStatus | None) -> None:
        """Raise a repair when a Wi-Fi unit has been offline for a while."""
        if global_info is not None and global_info.interface_type == "ETHERNET":
            async_resolve_problem(self.hass, self.config_entry, Problem.NO_INTERNET)
        elif wifi is not None and wifi.internet_connection is False:
            async_report_problem(self.hass, self.config_entry, Problem.NO_INTERNET)
        elif wifi is not None and wifi.internet_connection:
            async_resolve_problem(self.hass, self.config_entry, Problem.NO_INTERNET)

    def _async_track_clock(self, offset: float | None) -> None:
        """Raise a repair when the device clock is far off.

        Silent mode follows the device's own clock.
        """
        if offset is None:
            return
        if abs(offset) >= CLOCK_OFFSET_PROBLEM_SECONDS:
            async_report_problem(
                self.hass,
                self.config_entry,
                Problem.CLOCK_WRONG,
                {"minutes": str(round(offset / 60))},
            )
        else:
            async_resolve_problem(self.hass, self.config_entry, Problem.CLOCK_WRONG)

    async def _async_key_still_valid(self) -> bool:
        """Tell a revoked key apart from a transient parse failure."""
        try:
            status = await self.client.async_get_api_key_status()
        except HealthboxError:
            return True
        return status.is_valid

    def _async_handle_key_invalid(self) -> None:
        """Fall back to keyless operation and ask for a new key."""
        LOGGER.warning(
            "The Healthbox API key is no longer valid; continuing with basic "
            "functionality until it is re-entered"
        )
        self.advanced = False
        self.config_entry.async_start_reauth(self.hass)

    async def _async_get_boost(self, healthbox: HealthboxData) -> dict[int, BoostStatus]:
        """Read each room's boost state. A failing room is left out."""
        boost: dict[int, BoostStatus] = {}
        for room in healthbox.rooms:
            try:
                status = await self.client.async_get_boost(room.id)
            except HealthboxError as err:
                LOGGER.debug("Could not read boost for room %s: %s", room.id, err)
                continue
            boost[room.id] = status
            if room.id not in self.boost_defaults:
                self.boost_defaults[room.id] = _seed_defaults(status)
        return boost

    async def _async_get_wifi(self, global_info: GlobalInfo | None) -> WifiStatus | None:
        """Read Wi-Fi status for a Wi-Fi unit, at most once per cache TTL."""
        if global_info is not None and global_info.interface_type == "ETHERNET":
            return None
        now = dt_util.utcnow()
        if self._wifi_cached_at is not None and now - self._wifi_cached_at < WIFI_STATUS_CACHE_TTL:
            return self._wifi_cache
        self._wifi_cache = await self._optional(self.client.async_get_wifi_status, "Wi-Fi status")
        self._wifi_cached_at = now
        return self._wifi_cache

    # --- side effects ----------------------------------------------------

    def _async_reconcile_error_issues(self, errors: list[DeviceError]) -> None:
        """Keep one repair issue per active device fault, and drop resolved ones.

        Not fixable from Home Assistant: the device only offers a bulk "clear
        all", which could dismiss faults the user has not looked at.
        """
        entry_id = self.config_entry.entry_id
        current: set[str] = set()
        for error in errors:
            issue_id = f"device_error_{entry_id}_{error.association_id}"
            current.add(issue_id)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=_ERROR_SEVERITY.get(error.severity, ir.IssueSeverity.WARNING),
                translation_key=(
                    "device_error_unknown"
                    if error.category == UNKNOWN_ERROR_CATEGORY
                    else "device_error"
                ),
                translation_placeholders={
                    "code": error.code,
                    "description": error.description,
                    "time": error.time,
                    "severity": error.severity,
                    "category": error.category,
                },
            )
        for stale in self._tracked_issue_ids - current:
            ir.async_delete_issue(self.hass, DOMAIN, stale)
        self._tracked_issue_ids = current

    def async_clear_issues(self) -> None:
        """Remove every repair issue this coordinator created."""
        for issue_id in self._tracked_issue_ids:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._tracked_issue_ids = set()

    def _async_sync_unit_device(self, global_info: GlobalInfo | None) -> None:
        """Keep the unit device's MAC, web UI link and firmware current."""
        if global_info is None or self.unit_device_id is None:
            return
        registry = dr.async_get(self.hass)
        device = registry.async_get(self.unit_device_id)
        if device is None:
            return
        changes: dict[str, Any] = {}
        if global_info.mac:
            connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(global_info.mac))
            if connection not in device.connections:
                changes["merge_connections"] = {connection}
        if global_info.ip:
            url = f"http://{global_info.ip}"
            if device.configuration_url != url:
                changes["configuration_url"] = url
        if global_info.firmware_version and device.sw_version != global_info.firmware_version:
            changes["sw_version"] = global_info.firmware_version
        if changes:
            registry.async_update_device(device.id, **changes)

    async def _async_try_relocate(self) -> None:
        """Look for this device at a new address, once per outage.

        Only finds a candidate. The config flow confirms it over HTTP before
        changing the stored host.
        """
        if self._relocate_attempted:
            return
        self._relocate_attempted = True
        serial = self.config_entry.unique_id
        if not serial or serial.startswith(f"{DOMAIN}_"):
            return
        try:
            devices = await async_discover_broadcast()
        except OSError:
            LOGGER.debug("Broadcast discovery failed", exc_info=True)
            return
        match = next((d for d in devices if d.serial == serial), None)
        if match is None or match.ip == self.config_entry.data[CONF_HOST]:
            return
        LOGGER.info("Healthbox %s answered at %s; reconnecting", serial, match.ip)
        discovery_flow.async_create_flow(
            self.hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_HOST: match.ip},
        )

