"""Zigbee Universal Migrator Home Assistant integration."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .backup_manager import BackupManager
from .connectors import ProprietaryHubConnector
from .const import (
    DEFAULT_FRAME_COUNTER_MARGIN,
    DOMAIN,
    SERVICE_EXPORT_NETWORK,
    SERVICE_GENERATE_QUIRK,
    SERVICE_IMPORT_NETWORK,
    SERVICE_REMAP_ENTITIES,
    SERVICE_START_DP_SNIFFER,
    STACK_ZHA,
    VERSION,
)
from .engine import (
    ETLOrchestrator,
    GuidedPairingEngine,
    QuirkGenerator,
    RegistryMapper,
)
from .http_views import async_register_http_views
from .models import QuirkSpec
from .websocket_api import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the Zigbee Universal Migrator component."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Zigbee Universal Migrator from a config entry."""
    config_dir = Path(hass.config.config_dir)
    backup_mgr = BackupManager(hass, config_dir)
    mapper = RegistryMapper(hass, config_dir)
    quirk_gen = QuirkGenerator(hass, config_dir)
    orchestrator = ETLOrchestrator(hass, config_dir)
    guided_pairing = GuidedPairingEngine(hass, mapper)

    hass.data[DOMAIN] = {
        "entry": entry,
        "backup_manager": backup_mgr,
        "registry_mapper": mapper,
        "quirk_generator": quirk_gen,
        "orchestrator": orchestrator,
        "guided_pairing": guided_pairing,
    }

    async_register_websocket_commands(hass)
    async_register_http_views(hass)
    _async_register_services(hass, orchestrator, mapper, quirk_gen)

    # Register static frontend & DomoLink-style sidebar panel
    await _async_register_frontend(hass)

    _LOGGER.info("Zigbee Universal Migrator initialized")
    return True


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Register static frontend assets and admin-only sidebar panel."""
    frontend_dir = Path(__file__).resolve().parent / "frontend"
    static_url = "/zigbee_migrator_static"
    if frontend_dir.exists() and hasattr(hass, "http"):
        try:
            from homeassistant.components.http import StaticPathConfig

            await hass.http.async_register_static_paths(
                [StaticPathConfig(static_url, str(frontend_dir), cache_headers=False)]
            )
        except Exception as err:
            _LOGGER.debug("Static path registration failed: %s", err)

    if "frontend" in hass.config.components:
        try:
            from homeassistant.components import frontend

            frontend.async_register_built_in_panel(
                hass,
                component_name="custom",
                sidebar_title="Zigbee Migrator",
                sidebar_icon="mdi:zigbee",
                frontend_url_path="zigbee-migrator",
                config={
                    "_panel_custom": {
                        "name": "zigbee-migrator-panel",
                        "module_url": f"{static_url}/zigbee-migrator-panel.js?v={VERSION}",
                        "embed_iframe": False,
                        "trust_external": False,
                    }
                },
                require_admin=True,
                update=True,
            )
        except Exception as err:
            _LOGGER.debug("Sidebar panel registration skipped: %s", err)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    runtime = hass.data.get(DOMAIN, {})
    pairing: GuidedPairingEngine | None = runtime.get("guided_pairing")
    if pairing is not None:
        await pairing.async_stop_session()

    for srv in (
        SERVICE_EXPORT_NETWORK,
        SERVICE_IMPORT_NETWORK,
        SERVICE_REMAP_ENTITIES,
        SERVICE_GENERATE_QUIRK,
        SERVICE_START_DP_SNIFFER,
    ):
        if hass.services.has_service(DOMAIN, srv):
            hass.services.async_remove(DOMAIN, srv)

    hass.data.pop(DOMAIN, None)
    return True


def _async_register_services(
    hass: HomeAssistant,
    orchestrator: ETLOrchestrator,
    mapper: RegistryMapper,
    quirk_gen: QuirkGenerator,
) -> None:
    """Register Home Assistant services."""

    async def handle_export_network(call: ServiceCall) -> None:
        ext_path = call.data.get("external_archive_path")
        await orchestrator.async_export_encrypted_bundle(
            source_stack=call.data["source_stack"],
            output_path=Path(call.data["output_path"]),
            password=call.data["password"],
            frame_counter_margin=call.data.get(
                "frame_counter_margin", DEFAULT_FRAME_COUNTER_MARGIN
            ),
            external_archive_path=Path(ext_path) if ext_path else None,
        )

    async def handle_import_network(call: ServiceCall) -> None:
        await orchestrator.async_import_encrypted_bundle(
            bundle_path=Path(call.data["bundle_path"]),
            password=call.data["password"],
            target_stack=call.data["target_stack"],
            frame_counter_margin=call.data.get(
                "frame_counter_margin", DEFAULT_FRAME_COUNTER_MARGIN
            ),
            auto_generate_quirks=call.data.get("auto_generate_quirks", True),
        )

    async def handle_remap_entities(call: ServiceCall) -> None:
        src_stack = call.data["source_stack"]
        tgt_stack = call.data["target_stack"]
        keep_legacy = call.data.get("keep_legacy", True)

        if src_stack in ("zha", "zigbee2mqtt", "deconz", "zigate"):
            conn = orchestrator.get_radio_connector(src_stack)
            devices = await conn.extract_devices()
        else:
            hub = ProprietaryHubConnector(hass, domains=[src_stack])
            devices = await hub.extract_devices()

        await mapper.async_remap_devices(
            source_devices=devices,
            target_stack=tgt_stack,
            source_stack=src_stack,
            keep_legacy=keep_legacy,
        )

    async def handle_generate_quirk(call: ServiceCall) -> None:
        role_map = call.data.get("role_assignments")
        ieee = call.data.get("ieee_address")
        if role_map and ieee:
            spec = quirk_gen.build_spec_from_sniffed_dps(
                ieee_address=ieee,
                manufacturer=call.data["manufacturer"],
                model=call.data["model"],
                role_assignments={int(k): str(v) for k, v in role_map.items()},
            )
        else:
            spec = QuirkSpec(
                manufacturer=call.data["manufacturer"],
                model=call.data["model"],
                ieee_address=ieee,
            )

        if call.data["target_stack"] == STACK_ZHA:
            await quirk_gen.async_generate_zha_quirk(spec)
        else:
            await quirk_gen.async_generate_z2m_converter(spec)

    async def handle_start_dp_sniffer(call: ServiceCall) -> None:
        await quirk_gen.async_start_dp_sniffer(
            ieee_address=call.data["ieee_address"],
            duration_seconds=call.data.get("duration_seconds", 30),
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_EXPORT_NETWORK,
        handle_export_network,
        schema=vol.Schema(
            {
                vol.Required("source_stack"): cv.string,
                vol.Required("output_path"): cv.string,
                vol.Required("password"): cv.string,
                vol.Optional("frame_counter_margin", default=DEFAULT_FRAME_COUNTER_MARGIN): vol.Coerce(int),
                vol.Optional("external_archive_path"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_NETWORK,
        handle_import_network,
        schema=vol.Schema(
            {
                vol.Required("bundle_path"): cv.string,
                vol.Required("password"): cv.string,
                vol.Required("target_stack"): cv.string,
                vol.Optional("frame_counter_margin", default=DEFAULT_FRAME_COUNTER_MARGIN): vol.Coerce(int),
                vol.Optional("auto_generate_quirks", default=True): cv.boolean,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_REMAP_ENTITIES,
        handle_remap_entities,
        schema=vol.Schema(
            {
                vol.Required("source_stack"): cv.string,
                vol.Required("target_stack"): cv.string,
                vol.Optional("keep_legacy", default=True): cv.boolean,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GENERATE_QUIRK,
        handle_generate_quirk,
        schema=vol.Schema(
            {
                vol.Required("target_stack"): cv.string,
                vol.Required("manufacturer"): cv.string,
                vol.Required("model"): cv.string,
                vol.Optional("ieee_address"): cv.string,
                vol.Optional("role_assignments"): dict,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_START_DP_SNIFFER,
        handle_start_dp_sniffer,
        schema=vol.Schema(
            {
                vol.Required("ieee_address"): cv.string,
                vol.Optional("duration_seconds", default=30): vol.Coerce(int),
            }
        ),
    )
