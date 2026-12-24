"""Config flow and Options flow for Zigbee Universal Migrator."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_AUTO_BACKUP_BEFORE_MIGRATE,
    CONF_AUTO_GENERATE_QUIRKS,
    CONF_AUTO_UPDATE_COORDINATOR_PORT,
    CONF_BAUDRATE,
    CONF_COORDINATOR_PORT,
    CONF_CUSTOM_COORDINATOR_URL,
    CONF_FRAME_COUNTER_MARGIN,
    CONF_KEEP_LEGACY_ENTITIES,
    CONF_LEGACY_SUFFIX,
    CONF_NETWORK_COORDINATORS,
    CONF_SOURCE_STACK,
    CONF_TARGET_STACK,
    DEFAULT_BAUDRATE,
    DEFAULT_FRAME_COUNTER_MARGIN,
    DEFAULT_LEGACY_SUFFIX,
    DOMAIN,
    STACK_DECONZ,
    STACK_Z2M,
    STACK_ZHA,
    UNIVERSAL_STACKS,
)
from .coordinator_hw import async_discover_coordinators, normalize_socket_url

_BAUDRATES = (38400, 57600, 115200, 230400, 460800, 921600)


class ZigbeeMigratorConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Zigbee Universal Migrator."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Initial setup step: select source/target stacks and coordinator port."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            cleaned = dict(user_input)
            custom_url = str(cleaned.pop(CONF_CUSTOM_COORDINATOR_URL, "") or "").strip()
            if custom_url:
                norm_socket = normalize_socket_url(custom_url)
                if norm_socket:
                    cleaned[CONF_COORDINATOR_PORT] = norm_socket
                    cleaned[CONF_NETWORK_COORDINATORS] = norm_socket
                elif custom_url.startswith("/dev/"):
                    cleaned[CONF_COORDINATOR_PORT] = custom_url
                else:
                    errors[CONF_CUSTOM_COORDINATOR_URL] = "invalid_coordinator_url"

            if not errors:
                return self.async_create_entry(
                    title="Zigbee Universal Migrator",
                    data=cleaned,
                )

        coordinators = await async_discover_coordinators(self.hass, probe_network=False)
        port_choices = {
            c.path: f"{c.manufacturer} — {c.model} ({c.chip_family})"
            for c in coordinators
        }
        port_choices["auto"] = "Auto-detect / Manual"

        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCE_STACK, default=STACK_ZHA): vol.In(
                    UNIVERSAL_STACKS
                ),
                vol.Required(CONF_TARGET_STACK, default=STACK_Z2M): vol.In(
                    (STACK_ZHA, STACK_Z2M, STACK_DECONZ)
                ),
                vol.Optional(CONF_COORDINATOR_PORT, default="auto"): vol.In(
                    port_choices
                ),
                vol.Optional(CONF_CUSTOM_COORDINATOR_URL, default=""): str,
                vol.Optional(CONF_BAUDRATE, default=DEFAULT_BAUDRATE): vol.In(
                    _BAUDRATES
                ),
                vol.Optional(
                    CONF_FRAME_COUNTER_MARGIN, default=DEFAULT_FRAME_COUNTER_MARGIN
                ): vol.All(vol.Coerce(int), vol.Range(min=500, max=50000)),
                vol.Optional(CONF_AUTO_GENERATE_QUIRKS, default=True): bool,
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ZigbeeMigratorOptionsFlow:
        return ZigbeeMigratorOptionsFlow(config_entry)


class ZigbeeMigratorOptionsFlow(config_entries.OptionsFlow):
    """Options flow for tuning migration safety, coordinators, and legacy entities."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            cleaned = dict(user_input)
            raw_net = str(cleaned.get(CONF_NETWORK_COORDINATORS, "") or "").strip()
            normalized_urls: list[str] = []
            if raw_net:
                for token in raw_net.split(","):
                    t = token.strip()
                    if not t:
                        continue
                    norm = normalize_socket_url(t)
                    if not norm:
                        errors[CONF_NETWORK_COORDINATORS] = "invalid_coordinator_url"
                        break
                    normalized_urls.append(norm)
            if not errors:
                cleaned[CONF_NETWORK_COORDINATORS] = ", ".join(normalized_urls)
                return self.async_create_entry(title="", data=cleaned)

        opts = self._config_entry.options
        data = self._config_entry.data

        def _val(key: str, default: Any) -> Any:
            return opts.get(key, data.get(key, default))

        coordinators = await async_discover_coordinators(self.hass, probe_network=False)
        port_choices = {
            c.path: f"{c.manufacturer} — {c.model} ({c.chip_family})"
            for c in coordinators
        }
        port_choices["auto"] = "Auto-detect / Manual"
        current_port = _val(CONF_COORDINATOR_PORT, "auto")
        if current_port not in port_choices:
            port_choices[current_port] = current_port

        raw_net_default = _val(CONF_NETWORK_COORDINATORS, "")
        if isinstance(raw_net_default, list):
            raw_net_default = ", ".join(raw_net_default)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SOURCE_STACK, default=_val(CONF_SOURCE_STACK, STACK_ZHA)
                ): vol.In(UNIVERSAL_STACKS),
                vol.Optional(
                    CONF_TARGET_STACK, default=_val(CONF_TARGET_STACK, STACK_Z2M)
                ): vol.In((STACK_ZHA, STACK_Z2M, STACK_DECONZ)),
                vol.Optional(
                    CONF_COORDINATOR_PORT, default=current_port
                ): vol.In(port_choices),
                vol.Optional(
                    CONF_NETWORK_COORDINATORS, default=raw_net_default
                ): str,
                vol.Optional(
                    CONF_BAUDRATE, default=_val(CONF_BAUDRATE, DEFAULT_BAUDRATE)
                ): vol.In(_BAUDRATES),
                vol.Optional(
                    CONF_FRAME_COUNTER_MARGIN,
                    default=_val(CONF_FRAME_COUNTER_MARGIN, DEFAULT_FRAME_COUNTER_MARGIN),
                ): vol.All(vol.Coerce(int), vol.Range(min=500, max=50000)),
                vol.Optional(
                    CONF_AUTO_GENERATE_QUIRKS,
                    default=_val(CONF_AUTO_GENERATE_QUIRKS, True),
                ): bool,
                vol.Optional(
                    CONF_AUTO_BACKUP_BEFORE_MIGRATE,
                    default=_val(CONF_AUTO_BACKUP_BEFORE_MIGRATE, True),
                ): bool,
                vol.Optional(
                    CONF_AUTO_UPDATE_COORDINATOR_PORT,
                    default=_val(CONF_AUTO_UPDATE_COORDINATOR_PORT, False),
                ): bool,
                vol.Optional(
                    CONF_KEEP_LEGACY_ENTITIES,
                    default=_val(CONF_KEEP_LEGACY_ENTITIES, True),
                ): bool,
                vol.Optional(
                    CONF_LEGACY_SUFFIX,
                    default=_val(CONF_LEGACY_SUFFIX, DEFAULT_LEGACY_SUFFIX),
                ): str,
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=schema, errors=errors
        )
