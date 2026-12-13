"""Config flow and Options flow for Zigbee Universal Migrator."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_AUTO_GENERATE_QUIRKS,
    CONF_COORDINATOR_PORT,
    CONF_FRAME_COUNTER_MARGIN,
    CONF_KEEP_LEGACY_ENTITIES,
    CONF_LEGACY_SUFFIX,
    CONF_SOURCE_STACK,
    CONF_TARGET_STACK,
    DEFAULT_FRAME_COUNTER_MARGIN,
    DEFAULT_LEGACY_SUFFIX,
    DOMAIN,
    STACK_Z2M,
    STACK_ZHA,
    UNIVERSAL_STACKS,
)
from .coordinator_hw import async_discover_coordinators


class ZigbeeMigratorConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Zigbee Universal Migrator."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Initial setup step: select source/target stacks and coordinator port."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            return self.async_create_entry(
                title="Zigbee Universal Migrator",
                data=user_input,
            )

        coordinators = await async_discover_coordinators(self.hass)
        port_choices = {c.path: f"{c.name} ({c.chip_family})" for c in coordinators}
        port_choices["auto"] = "Auto-detect / Manual"

        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCE_STACK, default=STACK_ZHA): vol.In(
                    UNIVERSAL_STACKS
                ),
                vol.Required(CONF_TARGET_STACK, default=STACK_Z2M): vol.In(
                    (STACK_ZHA, STACK_Z2M, "deconz")
                ),
                vol.Optional(CONF_COORDINATOR_PORT, default="auto"): vol.In(
                    port_choices
                ),
                vol.Optional(
                    CONF_FRAME_COUNTER_MARGIN, default=DEFAULT_FRAME_COUNTER_MARGIN
                ): vol.All(vol.Coerce(int), vol.Range(min=500, max=50000)),
                vol.Optional(CONF_AUTO_GENERATE_QUIRKS, default=True): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ZigbeeMigratorOptionsFlow:
        return ZigbeeMigratorOptionsFlow(config_entry)


class ZigbeeMigratorOptionsFlow(config_entries.OptionsFlow):
    """Options flow for tuning migration safety and legacy entity behavior."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        opts = self._config_entry.options
        data = self._config_entry.data

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_FRAME_COUNTER_MARGIN,
                    default=opts.get(
                        CONF_FRAME_COUNTER_MARGIN,
                        data.get(CONF_FRAME_COUNTER_MARGIN, DEFAULT_FRAME_COUNTER_MARGIN),
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=500, max=50000)),
                vol.Optional(
                    CONF_AUTO_GENERATE_QUIRKS,
                    default=opts.get(
                        CONF_AUTO_GENERATE_QUIRKS,
                        data.get(CONF_AUTO_GENERATE_QUIRKS, True),
                    ),
                ): bool,
                vol.Optional(
                    CONF_KEEP_LEGACY_ENTITIES,
                    default=opts.get(CONF_KEEP_LEGACY_ENTITIES, True),
                ): bool,
                vol.Optional(
                    CONF_LEGACY_SUFFIX,
                    default=opts.get(CONF_LEGACY_SUFFIX, DEFAULT_LEGACY_SUFFIX),
                ): str,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
