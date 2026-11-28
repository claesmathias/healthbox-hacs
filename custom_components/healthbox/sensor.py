"""Sensor platform for the Renson Healthbox integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any, override

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .api import AQI_LEVELS, Room, categorize_aqi
from .const import (
    PARTS_PER_MILLION,
    ENERGY_MAX_GAP_SECONDS,
    SENSOR_TYPE_AQI,
    SENSOR_TYPE_CO2,
    SENSOR_TYPE_GLOBAL_AQI,
    SENSOR_TYPE_HUMIDITY,
    SENSOR_TYPE_TEMPERATURE,
    SENSOR_TYPE_VOC,
)
from .coordinator import (
    HealthboxConfigEntry,
    HealthboxCoordinatorData,
    HealthboxDataUpdateCoordinator,
)
from .entity import HealthboxEntity, HealthboxRoomEntity

PARALLEL_UPDATES = 0

type SensorValue = StateType | datetime


def format_remaining(seconds: float | None) -> str | None:
    """Format a countdown as e.g. "1h 2m 3s", leaving out leading zero units."""
    if seconds is None:
        return None
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if hours or minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _aqi_attributes(sensor_params: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any] | None:
    attributes: dict[str, Any] = {}
    for key in keys:
        param = sensor_params.get(key)
        if param is not None and param.value:
            attributes[key] = str(param.value)
    index = sensor_params.get("index")
    value = _number(index.value) if index is not None else None
    if value is not None:
        attributes["qualification"] = categorize_aqi(value)
    return attributes or None


# --- Unit sensors ------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class HealthboxSensorDescription(SensorEntityDescription):
    """Describes a unit-level sensor."""

    value_fn: Callable[[HealthboxCoordinatorData], SensorValue]
    exists_fn: Callable[[HealthboxDataUpdateCoordinator], bool] = lambda _: True
    attributes_fn: Callable[[HealthboxCoordinatorData], dict[str, Any] | None] | None = None


def _global_aqi(data: HealthboxCoordinatorData) -> float | None:
    sensor = data.healthbox.global_sensor(SENSOR_TYPE_GLOBAL_AQI)
    return _number(sensor.value("index")) if sensor else None


def _global_aqi_attributes(data: HealthboxCoordinatorData) -> dict[str, Any] | None:
    sensor = data.healthbox.global_sensor(SENSOR_TYPE_GLOBAL_AQI)
    if sensor is None:
        return None
    return _aqi_attributes(sensor.parameters, ("main_pollutant", "room"))


def _latest_error(data: HealthboxCoordinatorData) -> dict[str, Any] | None:
    if not data.errors:
        return None
    latest = max(data.errors, key=lambda error: error.time)
    return {
        "code": latest.code,
        "description": latest.description,
        "severity": latest.severity,
        "time": latest.time,
        "category": latest.category,
    }


def _fan(field: str) -> Callable[[HealthboxCoordinatorData], float | None]:
    return lambda data: getattr(data.fan, field) if data.fan else None


def _has_fan(field: str) -> Callable[[HealthboxDataUpdateCoordinator], bool]:
    return lambda c: c.data.fan is not None and getattr(c.data.fan, field) is not None


def _advanced(coordinator: HealthboxDataUpdateCoordinator) -> bool:
    return coordinator.advanced


def _is_wifi_unit(coordinator: HealthboxDataUpdateCoordinator) -> bool:
    info = coordinator.data.global_info
    if info is not None and info.interface_type is not None:
        return info.interface_type == "WIFI"
    return coordinator.data.wifi is not None


UNIT_SENSORS: tuple[HealthboxSensorDescription, ...] = (
    HealthboxSensorDescription(
        key="global_aqi",
        translation_key="global_aqi",
        device_class=SensorDeviceClass.AQI,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_global_aqi,
        exists_fn=lambda c: c.data.healthbox.global_sensor(SENSOR_TYPE_GLOBAL_AQI) is not None,
        attributes_fn=_global_aqi_attributes,
    ),
    HealthboxSensorDescription(
        key="global_aqi_level",
        translation_key="global_aqi_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(AQI_LEVELS),
        value_fn=lambda data: categorize_aqi(v) if (v := _global_aqi(data)) is not None else None,
        exists_fn=lambda c: c.data.healthbox.global_sensor(SENSOR_TYPE_GLOBAL_AQI) is not None,
    ),
    HealthboxSensorDescription(
        key="global_ventilation_level",
        translation_key="global_ventilation_level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.decision.global_ventilation_level if data.decision else None,
        exists_fn=_advanced,
    ),
    HealthboxSensorDescription(
        key="error_count",
        translation_key="error_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: len(data.errors) if data.errors is not None else None,
        attributes_fn=_latest_error,
    ),
    HealthboxSensorDescription(
        key="power",
        translation_key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        value_fn=lambda data: data.power,
        exists_fn=_advanced,
    ),
    HealthboxSensorDescription(
        key="fan_flow",
        translation_key="fan_flow",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        suggested_display_precision=0,
        value_fn=_fan("flow"),
        exists_fn=_has_fan("flow"),
    ),
    HealthboxSensorDescription(
        key="fan_power",
        translation_key="fan_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        value_fn=_fan("power"),
        exists_fn=_has_fan("power"),
    ),
    HealthboxSensorDescription(
        key="fan_pressure",
        translation_key="fan_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.PA,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_fan("pressure"),
        exists_fn=_has_fan("pressure"),
    ),
    HealthboxSensorDescription(
        key="fan_voltage",
        translation_key="fan_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_fan("voltage"),
        exists_fn=_has_fan("voltage"),
    ),
    HealthboxSensorDescription(
        key="fan_rpm",
        translation_key="fan_rpm",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_fan("rpm"),
        exists_fn=_has_fan("rpm"),
    ),
    HealthboxSensorDescription(
        # The device's process state: "done" when idle, other values while
        # calibrating or testing.
        key="device_state",
        translation_key="device_state",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.device.state if data.device else None,
        exists_fn=lambda c: c.data.device is not None and c.data.device.state is not None,
        attributes_fn=lambda data: (
            {
                key: value
                for key, value in (
                    ("progress", data.device.state_progress),
                    ("remaining", data.device.state_remaining),
                )
                if value is not None
            }
            or None
            if data.device
            else None
        ),
    ),
    HealthboxSensorDescription(
        key="clock_offset",
        translation_key="clock_offset",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: (
            round(data.clock_offset) if data.clock_offset is not None else None
        ),
        exists_fn=lambda c: c.data.clock_offset is not None,
        attributes_fn=lambda data: (
            {"timezone": data.global_info.timezone}
            if data.global_info and data.global_info.timezone
            else None
        ),
    ),
    HealthboxSensorDescription(
        key="firmware_version",
        translation_key="firmware_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.firmware_version,
        exists_fn=lambda c: c.data.firmware_version is not None,
    ),
    HealthboxSensorDescription(
        key="connection_type",
        translation_key="connection_type",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.global_info.interface_type if data.global_info else None,
        exists_fn=lambda c: c.data.global_info is not None
        and c.data.global_info.interface_type is not None,
    ),
    HealthboxSensorDescription(
        key="wifi_status",
        translation_key="wifi_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.wifi.status if data.wifi else None,
        exists_fn=_is_wifi_unit,
    ),
    HealthboxSensorDescription(
        # Why the unit last failed to join Wi-Fi; "none" when it did not.
        key="wifi_connection_error",
        translation_key="wifi_connection_error",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (data.wifi.connection_error or "none") if data.wifi else None,
        exists_fn=_is_wifi_unit,
    ),
    HealthboxSensorDescription(
        # Superseded by the "Internet access" binary sensor; kept for
        # existing installs, off by default for new ones.
        key="wifi_internet_connection",
        translation_key="wifi_internet_connection",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: (
            str(data.wifi.internet_connection)
            if data.wifi and data.wifi.internet_connection is not None
            else None
        ),
        exists_fn=_is_wifi_unit,
    ),
    HealthboxSensorDescription(
        # Names your network, so off by default.
        key="wifi_ssid",
        translation_key="wifi_ssid",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.wifi.ssid if data.wifi else None,
        exists_fn=_is_wifi_unit,
    ),
)


# --- Room sensors ------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class HealthboxRoomSensorDescription(SensorEntityDescription):
    """Describes a per-room sensor.

    The unique_id key is `{room_id}_{key}`, matching earlier releases.
    """

    value_fn: Callable[[HealthboxCoordinatorData, Room], SensorValue]
    exists_fn: Callable[[HealthboxDataUpdateCoordinator, Room], bool]
    # Whether None means "unavailable" (the default) or just "unknown".
    none_is_unavailable: bool = True
    attributes_fn: Callable[[HealthboxCoordinatorData, Room], dict[str, Any] | None] | None = None


def _room_value(sensor_type: str, *keys: str) -> Callable[[HealthboxCoordinatorData, Room], SensorValue]:
    def value(_: HealthboxCoordinatorData, room: Room) -> SensorValue:
        sensor = room.sensor(sensor_type)
        return _number(sensor.value(*keys)) if sensor else None

    return value


def _room_has(sensor_type: str) -> Callable[[HealthboxDataUpdateCoordinator, Room], bool]:
    return lambda c, room: c.advanced and room.sensor(sensor_type) is not None


def _room_aqi_level(data: HealthboxCoordinatorData, room: Room) -> str | None:
    value = _room_value(SENSOR_TYPE_AQI, "index")(data, room)
    return categorize_aqi(value) if isinstance(value, float) else None


def _room_aqi_attributes(_: HealthboxCoordinatorData, room: Room) -> dict[str, Any] | None:
    sensor = room.sensor(SENSOR_TYPE_AQI)
    return _aqi_attributes(sensor.parameters, ("main_pollutant",)) if sensor else None


def _extra_parameters(
    room: Room, sensor_type: str, keys: tuple[str, ...]
) -> dict[str, Any] | None:
    """Return a sensor's secondary readings (e.g. VOC raw and maximum)."""
    sensor = room.sensor(sensor_type)
    if sensor is None:
        return None
    values = {key: _number(sensor.value(key)) for key in keys}
    return {key: value for key, value in values.items() if value is not None} or None


def _has_boost(coordinator: HealthboxDataUpdateCoordinator, room: Room) -> bool:
    return room.id in coordinator.data.boost


def _boost_remaining(data: HealthboxCoordinatorData, room: Room) -> int | None:
    status = data.boost.get(room.id)
    return status.remaining if status else None


def _boost_end(data: HealthboxCoordinatorData, room: Room) -> datetime | None:
    status = data.boost.get(room.id)
    if status is None or not status.enable or status.remaining <= 0:
        return None
    return data.polled_at + timedelta(seconds=status.remaining)


ROOM_SENSORS: tuple[HealthboxRoomSensorDescription, ...] = (
    HealthboxRoomSensorDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=_room_value(SENSOR_TYPE_TEMPERATURE, "temperature"),
        exists_fn=_room_has(SENSOR_TYPE_TEMPERATURE),
    ),
    HealthboxRoomSensorDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=_room_value(SENSOR_TYPE_HUMIDITY, "humidity"),
        exists_fn=_room_has(SENSOR_TYPE_HUMIDITY),
    ),
    HealthboxRoomSensorDescription(
        key="co2_concentration",
        translation_key="co2_concentration",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PARTS_PER_MILLION,
        suggested_display_precision=0,
        value_fn=_room_value(SENSOR_TYPE_CO2, "concentration"),
        exists_fn=_room_has(SENSOR_TYPE_CO2),
    ),
    HealthboxRoomSensorDescription(
        key="voc",
        translation_key="voc",
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PARTS_PER_MILLION,
        suggested_display_precision=0,
        value_fn=_room_value(SENSOR_TYPE_VOC, "concentration", "voc_calc_embedded"),
        exists_fn=_room_has(SENSOR_TYPE_VOC),
        attributes_fn=lambda _, room: _extra_parameters(
            room, SENSOR_TYPE_VOC, ("concentration_maximum", "raw")
        ),
    ),
    HealthboxRoomSensorDescription(
        key="aqi",
        translation_key="aqi",
        device_class=SensorDeviceClass.AQI,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_room_value(SENSOR_TYPE_AQI, "index"),
        exists_fn=_room_has(SENSOR_TYPE_AQI),
        attributes_fn=_room_aqi_attributes,
    ),
    HealthboxRoomSensorDescription(
        key="aqi_level",
        translation_key="aqi_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(AQI_LEVELS),
        value_fn=_room_aqi_level,
        exists_fn=_room_has(SENSOR_TYPE_AQI),
    ),
    HealthboxRoomSensorDescription(
        key="airflow_ventilation_rate",
        translation_key="airflow_ventilation_rate",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda _, room: (
            ratio * 100 if (ratio := room.airflow_ratio) is not None else None
        ),
        exists_fn=lambda _, room: room.airflow_ratio is not None,
    ),
    HealthboxRoomSensorDescription(
        key="flow_rate",
        translation_key="flow_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        suggested_display_precision=1,
        value_fn=lambda _, room: room.flow_rate,
        exists_fn=lambda _, room: room.flow_rate is not None,
    ),
    HealthboxRoomSensorDescription(
        key="nominal_flow_rate",
        translation_key="nominal_flow_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda _, room: room.nominal_flow,
        exists_fn=lambda _, room: room.nominal_flow is not None,
        attributes_fn=lambda _, room: (
            {"offset": room.offset_flow} if room.offset_flow else None
        ),
    ),
    HealthboxRoomSensorDescription(
        key="profile",
        translation_key="profile",
        value_fn=lambda _, room: room.profile_name.capitalize() if room.profile_name else None,
        exists_fn=lambda _, room: room.profile_name is not None,
    ),
    HealthboxRoomSensorDescription(
        key="boost_level",
        translation_key="boost_level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data, room: s.level if (s := data.boost.get(room.id)) else None,
        exists_fn=_has_boost,
    ),
    HealthboxRoomSensorDescription(
        key="boost_remaining",
        translation_key="boost_remaining",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=_boost_remaining,
        exists_fn=_has_boost,
    ),
    HealthboxRoomSensorDescription(
        key="boost_remaining_formatted",
        translation_key="boost_remaining_formatted",
        value_fn=lambda data, room: format_remaining(_boost_remaining(data, room)),
        exists_fn=_has_boost,
    ),
    HealthboxRoomSensorDescription(
        # A timestamp, so the frontend shows a live countdown between polls.
        key="boost_end",
        translation_key="boost_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_boost_end,
        exists_fn=_has_boost,
        none_is_unavailable=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HealthboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        HealthboxSensor(coordinator, description)
        for description in UNIT_SENSORS
        if description.exists_fn(coordinator)
    ]
    entities.extend(
        HealthboxRoomSensor(coordinator, room, description)
        for room in coordinator.data.healthbox.rooms
        for description in ROOM_SENSORS
        if description.exists_fn(coordinator, room)
    )
    if coordinator.advanced:
        entities.append(HealthboxEnergySensor(coordinator))
    async_add_entities(entities)


class HealthboxSensor(HealthboxEntity, SensorEntity):
    """A unit-level sensor."""

    entity_description: HealthboxSensorDescription

    def __init__(
        self, coordinator: HealthboxDataUpdateCoordinator, description: HealthboxSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return whether the device reported this value."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> SensorValue:
        """Return the current value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, if this sensor has any."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.data)


class HealthboxRoomSensor(HealthboxRoomEntity, SensorEntity):
    """A per-room sensor."""

    entity_description: HealthboxRoomSensorDescription

    def __init__(
        self,
        coordinator: HealthboxDataUpdateCoordinator,
        room: Room,
        description: HealthboxRoomSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, room, f"{room.id}_{description.key}")
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return whether the room reports this value."""
        if not super().available:
            return False
        if not self.entity_description.none_is_unavailable:
            return self.room_id in self.coordinator.data.boost
        return self.native_value is not None

    @property
    @override
    def native_value(self) -> SensorValue:
        """Return the current value."""
        room = self.room
        if room is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data, room)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, if this sensor has any."""
        room = self.room
        if room is None or self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.data, room)


class HealthboxEnergySensor(HealthboxEntity, RestoreSensor):
    """Energy used by the unit, integrated from its power draw.

    Consecutive samples contribute their trapezoid. A gap longer than
    ENERGY_MAX_GAP_SECONDS, or an outage, contributes nothing, since the
    power during it is unknown. The total survives restarts.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3
    _attr_translation_key = "energy"

    def __init__(
        self,
        coordinator: HealthboxDataUpdateCoordinator,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Initialize. `clock` is injectable for tests."""
        super().__init__(coordinator, "energy")
        self._clock = clock
        self._total_kwh = 0.0
        self._previous: tuple[float, float] | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the running total."""
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is None or last.native_value is None:
            return
        restored = last.native_value
        if isinstance(restored, (int, float, str, Decimal)):
            try:
                self._total_kwh = float(restored)
            except ValueError:
                self._total_kwh = 0.0

    @override
    def _handle_coordinator_update(self) -> None:
        """Add the energy since the previous sample."""
        watts = self.coordinator.data.power
        if watts is None:
            self._previous = None
        else:
            now = self._clock()
            if self._previous is not None:
                elapsed = now - self._previous[0]
                if 0 < elapsed <= ENERGY_MAX_GAP_SECONDS:
                    self._total_kwh += (self._previous[1] + watts) / 2 * elapsed / 3_600_000
            self._previous = (now, watts)
        super()._handle_coordinator_update()

    @property
    @override
    def native_value(self) -> float:
        """Return the energy accumulated so far, in kWh."""
        return round(self._total_kwh, 6)
