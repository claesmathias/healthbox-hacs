"""The Renson Healthbox integration."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_DEVICE_ID, CONF_HOST
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import HealthboxApiClient, HealthboxConnectionError, HealthboxError
from .const import (
    ATTR_BOOST_LEVEL,
    ATTR_BOOST_TIMEOUT,
    ATTR_PROFILE_NAME,
    BOOST_LEVEL_RANGE,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    PLATFORMS,
    PROFILES,
    SERVICE_CHANGE_ROOM_PROFILE,
    SERVICE_START_ROOM_BOOST,
    SERVICE_STOP_ROOM_BOOST,
)
from .coordinator import HealthboxConfigEntry, HealthboxDataUpdateCoordinator
from .entity import unit_device_info
from .issues import Problem, async_delete_issues, async_report_problem

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_URL_BASE = "/healthbox_files"
CARD_VERSION = "3.2.0"  # keep in sync with CARD_VERSION in www/ventilation-boost-card.js

_ROOM_SCHEMA = vol.Schema({vol.Required(CONF_DEVICE_ID): cv.string})
_START_BOOST_SCHEMA = _ROOM_SCHEMA.extend(
    {
        vol.Required(ATTR_BOOST_LEVEL): vol.All(
            vol.Coerce(int), vol.Range(min=BOOST_LEVEL_RANGE[0], max=BOOST_LEVEL_RANGE[1])
        ),
        vol.Required(ATTR_BOOST_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=5, max=720)
        ),
    }
)
_PROFILE_SCHEMA = _ROOM_SCHEMA.extend(
    {
        vol.Required(ATTR_PROFILE_NAME): vol.All(
            cv.string, vol.Lower, vol.In([p.lower() for p in PROFILES])
        )
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services and the bundled dashboard card."""
    _async_register_services(hass)
    await _async_register_frontend_card(hass)
    return True


async def _async_register_frontend_card(hass: HomeAssistant) -> None:
    """Serve the bundled Lovelace card and load it in the frontend."""
    www_dir = Path(__file__).parent / "www"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL_BASE, str(www_dir), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{CARD_URL_BASE}/ventilation-boost-card.js?v={CARD_VERSION}")


async def async_migrate_entry(hass: HomeAssistant, entry: HealthboxConfigEntry) -> bool:
    """Migrate an entry's unique_id from the host to the device serial.

    Entries created before serial-based identity used `healthbox_<host>`,
    tied to the very address that changes. Room devices were identified by
    `<unique_id>_<room>`, so they are renamed too, keeping their entities,
    areas and history.

    If the device cannot be reached, the entry loads unchanged and the
    migration is retried on the next start.
    """
    if entry.version > 1:
        return False
    if entry.minor_version >= 2:
        return True

    old_unique_id = entry.unique_id
    if old_unique_id and not old_unique_id.startswith(f"{DOMAIN}_"):
        hass.config_entries.async_update_entry(entry, minor_version=2)
        return True

    client = HealthboxApiClient(entry.data[CONF_HOST], async_get_clientsession(hass))
    try:
        serial = (await client.async_get_v1_data()).serial
    except HealthboxError as err:
        LOGGER.warning(
            "Could not reach the Healthbox at %s to finish migrating its entry (%s); "
            "will retry on the next start",
            entry.data[CONF_HOST],
            err,
        )
        return True

    device_registry = dr.async_get(hass)
    old_prefix = f"{old_unique_id}_"
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        new_identifiers = {
            (domain, f"{serial}_{value.removeprefix(old_prefix)}")
            if domain == DOMAIN and value.startswith(old_prefix)
            else (domain, value)
            for domain, value in device.identifiers
        }
        if new_identifiers != device.identifiers:
            device_registry.async_update_device(device.id, new_identifiers=new_identifiers)

    hass.config_entries.async_update_entry(entry, unique_id=serial, minor_version=2)
    LOGGER.info("Migrated Healthbox entry %s to serial-based identity", entry.title)
    return True


async def _async_api_key_active(
    hass: HomeAssistant, entry: HealthboxConfigEntry, client: HealthboxApiClient
) -> bool:
    """Return whether an API key is active, activating the stored one if needed.

    Activation lives on the device, so a key activated outside Home Assistant
    is picked up even when none is stored. If the stored key is refused, the
    entry keeps running without it and a reauthentication is requested.
    """
    try:
        if (await client.async_get_api_key_status()).is_valid:
            return True
        api_key = entry.data.get(CONF_API_KEY)
        if not api_key:
            return False
        if await client.async_activate_api_key_and_wait(api_key):
            return True
    except HealthboxConnectionError as err:
        async_report_problem(hass, entry, Problem.UNREACHABLE, {"host": entry.data[CONF_HOST]})
        raise ConfigEntryNotReady(
            f"Cannot reach the Healthbox at {entry.data[CONF_HOST]}: {err}"
        ) from err
    except HealthboxError as err:
        LOGGER.debug("API key status unavailable, continuing without a key: %s", err)
        return False

    LOGGER.warning("The Healthbox refused the stored API key; asking for a new one")
    entry.async_start_reauth(hass)
    return False


async def async_setup_entry(hass: HomeAssistant, entry: HealthboxConfigEntry) -> bool:
    """Set up a Healthbox from a config entry."""
    client = HealthboxApiClient(entry.data[CONF_HOST], async_get_clientsession(hass))
    advanced = await _async_api_key_active(hass, entry, client)

    coordinator = HealthboxDataUpdateCoordinator(
        hass,
        entry,
        client,
        advanced=advanced,
        update_interval=timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        ),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    unit = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **unit_device_info(coordinator)
    )
    coordinator.unit_device_id = unit.id

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HealthboxConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.async_clear_issues()
        async_delete_issues(hass, entry.entry_id, forget=False)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: HealthboxConfigEntry) -> None:
    """Drop this entry's repairs when it is deleted."""
    async_delete_issues(hass, entry.entry_id, forget=True)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HealthboxConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing a room device the Healthbox no longer reports."""
    if (DOMAIN, entry.entry_id) in device.identifiers:
        return False
    coordinator: HealthboxDataUpdateCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return True
    current = {f"{entry.unique_id}_{room.id}" for room in coordinator.data.healthbox.rooms}
    return not any(
        domain == DOMAIN and value in current for domain, value in device.identifiers
    )


# --- Services ----------------------------------------------------------------


def _resolve_room(hass: HomeAssistant, device_id: str) -> tuple[HealthboxDataUpdateCoordinator, int]:
    """Return the coordinator and room id behind a room device."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    # Newer releases give a device exactly one entry (`config_entry_id`).
    entry_ids = (
        [device.config_entry_id]
        if getattr(device, "config_entry_id", None)
        else list(device.config_entries)
    )
    for entry_id in entry_ids:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            continue
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_loaded"
            )
        coordinator: HealthboxDataUpdateCoordinator = entry.runtime_data
        prefix = f"{entry.unique_id}_"
        for domain, value in device.identifiers:
            if domain == DOMAIN and value.startswith(prefix):
                suffix = value.removeprefix(prefix)
                if suffix.isdigit() and coordinator.data.healthbox.room(int(suffix)):
                    return coordinator, int(suffix)
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_a_room",
        translation_placeholders={"device_id": device_id},
    )


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the integration's services (once, for every entry)."""

    async def start_room_boost(call: ServiceCall) -> None:
        coordinator, room_id = _resolve_room(hass, call.data[CONF_DEVICE_ID])
        try:
            await coordinator.async_start_boost(
                [room_id], call.data[ATTR_BOOST_LEVEL], call.data[ATTR_BOOST_TIMEOUT] * 60
            )
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="boost_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def stop_room_boost(call: ServiceCall) -> None:
        coordinator, room_id = _resolve_room(hass, call.data[CONF_DEVICE_ID])
        try:
            await coordinator.async_stop_boost([room_id])
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="boost_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def change_room_profile(call: ServiceCall) -> None:
        coordinator, room_id = _resolve_room(hass, call.data[CONF_DEVICE_ID])
        try:
            await coordinator.async_set_profile(room_id, call.data[ATTR_PROFILE_NAME])
        except HealthboxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    hass.services.async_register(
        DOMAIN, SERVICE_START_ROOM_BOOST, start_room_boost, _START_BOOST_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_STOP_ROOM_BOOST, stop_room_boost, _ROOM_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_CHANGE_ROOM_PROFILE, change_room_profile, _PROFILE_SCHEMA
    )
