"""Constants for the Renson Healthbox integration."""

from __future__ import annotations

from datetime import timedelta
from logging import Logger, getLogger

from homeassistant.const import Platform

try:  # Home Assistant 2026.8+
    from homeassistant.const import UnitOfRatio

    PARTS_PER_MILLION: str = UnitOfRatio.PARTS_PER_MILLION
except ImportError:  # older releases
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION

    PARTS_PER_MILLION = CONCENTRATION_PARTS_PER_MILLION

LOGGER: Logger = getLogger(__package__)

DOMAIN = "healthbox"
MANUFACTURER = "Renson"

# Model string used for room devices. services.yaml's device selectors filter
# on it, so it must not change.
ROOM_DEVICE_MODEL = "Healthbox Room"

CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 15
MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 300

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.FAN,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]

# --- Local HTTP API -------------------------------------------------------

# Always available, no API key needed.
API_V1_DATA_CURRENT = "/v1/api/data/current"
API_V1_BOOST = "/v1/api/boost/{room_id}"
API_V2_DATA_CURRENT = "/v2/api/data/current"
API_V2_API_KEY = "/v2/api/api_key"
API_V2_API_KEY_STATUS = "/v2/api/api_key/status"
API_V2_PROFILE_NAME = "/v2/api/data/current/room/{room_id}/profile_name"
API_V2_DEVICE_FAN = "/v2/device/fan"
API_V2_DEVICE_ERROR = "/v2/device/error"
API_RENSON_CORE_V2_GLOBAL = "/renson_core/v2/global"
API_RENSON_CORE_V1_WIFI_STATUS = "/renson_core/v1/wifi/client/status"

# Not in Renson's documentation. They come from the device's own web UI.
# They are only used while an API key is active.
API_V1_DEVICE = "/v1/device"
API_V1_DECISION = "/v1/decision"
API_V2_DECISION_BREEZE = "/v2/decision/breeze"
API_V2_DECISION_ROOM = "/v2/decision/room"

# Used by Renson's app (seen in its native library, app 3.3.0).
API_V1_ERROR = "/v1/error"
API_V1_ERROR_CLEAR = "/v1/error/clear"
# Read only for the diagnostics download; their shape is not known yet.
API_V1_GLOBAL = "/v1/global"
API_V1_CONSTELLATION = "/v1/constellation"

API_KEY_STATE_VALID = "valid"

# The device takes a few seconds to validate a newly uploaded key.
API_KEY_STATUS_ATTEMPTS = 6
API_KEY_STATUS_RETRY_DELAY = 2.0

# UDP discovery (documented in Renson's third-party API document).
DISCOVERY_PORT = 49152
DISCOVERY_MESSAGE = b"RENSON_DEVICE/JSON?"
DISCOVERY_TIMEOUT = 3.0

# --- Sensor types as they appear on the wire -------------------------------

SENSOR_TYPE_TEMPERATURE = "indoor temperature"
SENSOR_TYPE_HUMIDITY = "indoor relative humidity"
SENSOR_TYPE_CO2 = "indoor CO2"
SENSOR_TYPE_VOC = "indoor volatile organic compounds"
SENSOR_TYPE_AQI = "indoor air quality index"
SENSOR_TYPE_GLOBAL_AQI = "global air quality index"

# --- Profiles --------------------------------------------------------------

# The device uses lowercase names. Entities and services keep the capitalized
# names they have always shown, so existing automations keep working.
PROFILES = ["Eco", "Health", "Intense"]

# --- Boost -----------------------------------------------------------------

# Boost level is a percentage of a room's nominal flow, 10-200%.
BOOST_LEVEL_RANGE = (10, 200)

# Duration presets offered by the boost fans, label -> seconds. Order is the
# order shown in the UI.
BOOST_DURATION_PRESETS: dict[str, int] = {
    "5 min": 300,
    "10 min": 600,
    "15 min": 900,
    "20 min": 1200,
    "30 min": 1800,
    "45 min": 2700,
    "1 hour": 3600,
    "2 hours": 7200,
    "4 hours": 14400,
}
DEFAULT_BOOST_DURATION_PRESET = "30 min"
DEFAULT_BOOST_LEVEL = 100

# Key for the "all rooms" boost fan's defaults, distinct from any room id.
BOOST_DEFAULTS_ALL_ROOMS_KEY = "all"

# --- Device settings (API key required) ------------------------------------

# The range Renson's app offers.
GLOBAL_MINIMUM_VENTILATION_MIN = 10.0
GLOBAL_MINIMUM_VENTILATION_MAX = 30.0

# The range the device's own web UI offers.
BREEZE_TEMP_MIN = 15.0
BREEZE_TEMP_MAX = 35.0

CO2_THRESHOLD_MIN = 650.0
CO2_THRESHOLD_MAX = 2000.0
CO2_THRESHOLD_STEP = 50.0

SILENT_REDUCTION_MIN = 5.0
SILENT_REDUCTION_MAX = 25.0

SILENT_WEEKDAYS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]

# --- Polling details ---------------------------------------------------------

# Wi-Fi status changes rarely and is slow to answer on some units.
WIFI_STATUS_CACHE_TTL = timedelta(minutes=5)
# How often an active API key is rechecked. A revoked key does not make v2
# data fail, so it would otherwise go unnoticed.
API_KEY_CHECK_INTERVAL = timedelta(minutes=5)
# A device clock off by this much raises a repair (silent mode follows it).
CLOCK_OFFSET_PROBLEM_SECONDS = 15 * 60

# A poll is abandoned after this long, so one stuck request cannot hold the
# coordinator forever.
UPDATE_TIMEOUT = 60.0

# Longest gap between two power samples that is still integrated into energy.
ENERGY_MAX_GAP_SECONDS = 15 * 60

# --- Services --------------------------------------------------------------

SERVICE_START_ROOM_BOOST = "start_room_boost"
SERVICE_STOP_ROOM_BOOST = "stop_room_boost"
SERVICE_CHANGE_ROOM_PROFILE = "change_room_profile"

ATTR_BOOST_LEVEL = "boost_level"
ATTR_BOOST_TIMEOUT = "boost_timeout"
ATTR_PROFILE_NAME = "profile_name"
