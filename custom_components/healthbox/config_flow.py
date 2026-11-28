"""Config flow for the Renson Healthbox integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, override

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .api import (
    DiscoveryInfo,
    HealthboxApiClient,
    HealthboxAuthenticationError,
    HealthboxConnectionError,
    HealthboxError,
    async_discover_broadcast,
)
from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_TEXT = selector.TextSelector()
_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


class HealthboxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Renson Healthbox."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize the flow."""
        self._host: str | None = None
        self._serial: str | None = None
        self._description = "Healthbox 3.0"
        self._discovered: DiscoveryInfo | None = None
        self._discovered_list: list[DiscoveryInfo] = []

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return HealthboxOptionsFlow()

    # --- helpers -----------------------------------------------------------

    async def _async_validate_host(self, host: str) -> dict[str, str]:
        """Check the host answers like a Healthbox and record its serial.

        Aborts if that serial is already configured.
        """
        client = HealthboxApiClient(host, async_get_clientsession(self.hass))
        try:
            data = await client.async_get_v1_data()
        except HealthboxConnectionError:
            return {"base": "cannot_connect"}
        except HealthboxError:
            LOGGER.exception("Unexpected answer from %s", host)
            return {"base": "unknown"}
        await self.async_set_unique_id(data.serial)
        self._abort_if_unique_id_configured()
        self._host = host
        self._serial = data.serial
        self._description = data.description
        return {}

    async def _async_validate_api_key(self, host: str, api_key: str) -> dict[str, str]:
        """Activate `api_key` on the device and confirm it was accepted."""
        client = HealthboxApiClient(host, async_get_clientsession(self.hass))
        try:
            if await client.async_activate_api_key_and_wait(api_key):
                return {}
        except HealthboxConnectionError:
            return {"base": "cannot_connect"}
        except HealthboxAuthenticationError:
            return {"base": "invalid_auth"}
        except HealthboxError:
            # Never log the key or the device's answer to it.
            LOGGER.warning("Unexpected answer while activating the Healthbox API key")
            return {"base": "unknown"}
        return {"base": "invalid_auth"}

    async def _async_discover(self) -> list[DiscoveryInfo]:
        """Broadcast for devices, leaving out configured ones. Never fails."""
        try:
            devices = await async_discover_broadcast()
        except OSError:
            LOGGER.debug("Broadcast discovery failed", exc_info=True)
            return []
        configured = self._async_current_ids(include_ignore=False)
        return [d for d in devices if d.serial not in configured]

    def _host_schema(self, default: str | None = None) -> vol.Schema:
        return vol.Schema(
            {vol.Required(CONF_HOST, default=default or vol.UNDEFINED): _TEXT}
        )

    # --- user setup --------------------------------------------------------

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Look for devices first; fall back to entering an address."""
        if user_input is None:
            devices = await self._async_discover()
            if len(devices) == 1:
                self._discovered = devices[0]
                return await self.async_step_discovery_confirm()
            if len(devices) > 1:
                self._discovered_list = devices
                return await self.async_step_discovery_select()
            return await self.async_step_manual()
        return await self.async_step_manual(user_input)

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the device's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            errors = await self._async_validate_host(host)
            if not errors:
                return await self.async_step_api_key()
        return self.async_show_form(
            step_id="manual",
            data_schema=self._host_schema((user_input or {}).get(CONF_HOST)),
            errors=errors,
        )

    async def async_step_discovery_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick one of several devices found on the network."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_validate_host(user_input[CONF_HOST])
            if not errors:
                return await self.async_step_api_key()
        options = [
            selector.SelectOptionDict(value=d.ip, label=f"{d.description} ({d.ip})")
            for d in self._discovered_list
        ]
        return self.async_show_form(
            step_id="discovery_select",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=options)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the one device found on the network.

        The broadcast reply only suggests a device; it is checked over HTTP
        before anything is created.
        """
        device = self._discovered
        assert device is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_validate_host(device.ip)
            if not errors:
                return await self.async_step_api_key()
        self._set_confirm_only()
        self.context["title_placeholders"] = {"name": device.description}
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "description": device.description,
                "ip": device.ip,
                "serial": device.serial,
            },
            errors=errors,
        )

    async def async_step_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optionally enter an API key, then create the entry."""
        assert self._host is not None and self._serial is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = (user_input.get(CONF_API_KEY) or "").strip()
            if api_key:
                errors = await self._async_validate_api_key(self._host, api_key)
            if not errors:
                data: dict[str, Any] = {CONF_HOST: self._host}
                if api_key:
                    data[CONF_API_KEY] = api_key
                return self.async_create_entry(
                    title=f"{self._description} ({self._serial})", data=data
                )
        return self.async_show_form(
            step_id="api_key",
            data_schema=vol.Schema({vol.Optional(CONF_API_KEY): _PASSWORD}),
            errors=errors,
            description_placeholders={"serial": self._serial},
        )

    # --- relocation ----------------------------------------------------------

    async def _async_relocate_or_abort(self, host: str) -> ConfigFlowResult:
        """Move a configured device to `host` if the serial there matches.

        Never creates an entry: these steps only follow a device that moved.
        """
        client = HealthboxApiClient(host, async_get_clientsession(self.hass))
        try:
            data = await client.async_get_v1_data()
        except HealthboxError:
            return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(data.serial)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        return self.async_abort(reason="no_matching_entry")

    @override
    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Follow a configured device to a new DHCP address.

        Healthbox 3 units ask for the hostname `HEALTHBOX3<serial>`.
        """
        return await self._async_relocate_or_abort(discovery_info.ip)

    @override
    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """Follow a configured device found by the coordinator's broadcast."""
        return await self._async_relocate_or_abort(discovery_info[CONF_HOST])

    # --- reconfigure and reauth ---------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or API key of a configured device.

        The new address must answer with the same serial. A blank API key
        keeps the stored one.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            client = HealthboxApiClient(host, async_get_clientsession(self.hass))
            try:
                data = await client.async_get_v1_data()
            except HealthboxConnectionError:
                errors["base"] = "cannot_connect"
            except HealthboxError:
                LOGGER.exception("Unexpected answer from %s", host)
                errors["base"] = "unknown"
            else:
                if entry.unique_id and not entry.unique_id.startswith(f"{DOMAIN}_"):
                    await self.async_set_unique_id(data.serial)
                    self._abort_if_unique_id_mismatch(reason="wrong_device")
                updates: dict[str, Any] = {CONF_HOST: host}
                api_key = (user_input.get(CONF_API_KEY) or "").strip()
                if api_key:
                    errors = await self._async_validate_api_key(host, api_key)
                    updates[CONF_API_KEY] = api_key
                if not errors:
                    return self.async_update_reload_and_abort(entry, data_updates=updates)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOST, default=(user_input or entry.data)[CONF_HOST]
                    ): _TEXT,
                    vol.Optional(CONF_API_KEY): _PASSWORD,
                }
            ),
            errors=errors,
        )

    @override
    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication when the stored API key stops working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            errors = await self._async_validate_api_key(entry.data[CONF_HOST], api_key)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: api_key}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): _PASSWORD}),
            errors=errors,
        )


class HealthboxOptionsFlow(OptionsFlowWithReload):
    """Options: how often to poll the device. Saving reloads the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )
