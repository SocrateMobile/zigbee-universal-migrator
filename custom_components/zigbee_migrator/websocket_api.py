"""Home Assistant WebSocket API endpoints for Zigbee Universal Migrator UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .backup_manager import BackupManager
from .connectors import ProprietaryHubConnector
from .const import (
    CONF_AUTO_BACKUP_BEFORE_MIGRATE,
    CONF_AUTO_GENERATE_QUIRKS,
    CONF_AUTO_UPDATE_COORDINATOR_PORT,
    CONF_BAUDRATE,
    CONF_COORDINATOR_PORT,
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
    STACK_Z2M,
    STACK_ZHA,
)
from .coordinator_hw import (
    async_discover_coordinators,
    async_probe_tcp_coordinator,
    build_network_coordinator_device,
    check_ieee_migration_compatibility,
    get_signature_catalog_summary,
    normalize_socket_url,
)
from .engine import ETLOrchestrator, GuidedPairingEngine, QuirkGenerator
from .models import QuirkSpec


def _get_runtime(hass: HomeAssistant) -> dict[str, Any]:
    return hass.data.setdefault(DOMAIN, {})


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register all `zigbee_migrator/*` WebSocket commands."""
    websocket_api.async_register_command(hass, ws_audit)
    websocket_api.async_register_command(hass, ws_diff)
    websocket_api.async_register_command(hass, ws_migrate)
    websocket_api.async_register_command(hass, ws_export_bundle)
    websocket_api.async_register_command(hass, ws_import_bundle)
    websocket_api.async_register_command(hass, ws_pairing_start)
    websocket_api.async_register_command(hass, ws_pairing_confirm)
    websocket_api.async_register_command(hass, ws_pairing_stop)
    websocket_api.async_register_command(hass, ws_dp_sniffer_start)
    websocket_api.async_register_command(hass, ws_generate_quirk)
    websocket_api.async_register_command(hass, ws_rollback)
    websocket_api.async_register_command(hass, ws_wizard_snapshot)
    websocket_api.async_register_command(hass, ws_wizard_source_devices)
    websocket_api.async_register_command(hass, ws_wizard_prepare_conversions)
    websocket_api.async_register_command(hass, ws_system_restart)
    websocket_api.async_register_command(hass, ws_coordinator_probe)
    websocket_api.async_register_command(hass, ws_coordinator_apply)
    websocket_api.async_register_command(hass, ws_settings_update)


@websocket_api.websocket_command({vol.Required("type"): "zigbee_migrator/audit"})
@websocket_api.async_response
async def ws_audit(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return detected coordinators, available Zigbee stacks, proprietary hubs, settings, and snapshots."""
    runtime = _get_runtime(hass)
    orchestrator: ETLOrchestrator = runtime["orchestrator"]
    backup_mgr: BackupManager = runtime["backup_manager"]
    entry = runtime.get("entry")

    extra_urls: list[str] = []
    settings: dict[str, Any] = {
        CONF_SOURCE_STACK: STACK_ZHA,
        CONF_TARGET_STACK: STACK_Z2M,
        CONF_COORDINATOR_PORT: "auto",
        CONF_NETWORK_COORDINATORS: "",
        CONF_BAUDRATE: DEFAULT_BAUDRATE,
        CONF_FRAME_COUNTER_MARGIN: DEFAULT_FRAME_COUNTER_MARGIN,
        CONF_AUTO_GENERATE_QUIRKS: True,
        CONF_AUTO_BACKUP_BEFORE_MIGRATE: True,
        CONF_AUTO_UPDATE_COORDINATOR_PORT: False,
        CONF_KEEP_LEGACY_ENTITIES: True,
        CONF_LEGACY_SUFFIX: DEFAULT_LEGACY_SUFFIX,
    }
    if entry is not None:
        merged = {**(entry.data or {}), **(entry.options or {})}
        for key in settings:
            if key in merged:
                settings[key] = merged[key]
        raw_net = settings.get(CONF_NETWORK_COORDINATORS, "")
        if isinstance(raw_net, str):
            extra_urls = [x.strip() for x in raw_net.split(",") if x.strip()]
        elif isinstance(raw_net, list):
            extra_urls = [str(x).strip() for x in raw_net if str(x).strip()]

    coordinators = await async_discover_coordinators(
        hass, extra_socket_urls=extra_urls, probe_network=True
    )
    stacks: dict[str, bool] = {}
    for stack in (STACK_ZHA, STACK_Z2M, "deconz", "zigate"):
        conn = orchestrator.get_radio_connector(stack)
        stacks[stack] = await conn.is_available()

    hub_conn = ProprietaryHubConnector(hass)
    hub_devices = await hub_conn.extract_devices()
    proprietary_domains: dict[str, int] = {}
    for dev in hub_devices:
        dom = dev.source_domain or "unknown"
        proprietary_domains[dom] = proprietary_domains.get(dom, 0) + 1
    snapshots = await backup_mgr.async_list_snapshots()

    connection.send_result(
        msg["id"],
        {
            "coordinators": [c.to_dict() for c in coordinators],
            "signature_catalog": get_signature_catalog_summary(),
            "settings": settings,
            "available_stacks": stacks,
            "proprietary_devices_count": len(hub_devices),
            "proprietary_domains": proprietary_domains,
            "proprietary_devices": [d.to_dict() for d in hub_devices],
            "snapshots": snapshots,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/diff",
        vol.Required("source_stack"): str,
        vol.Required("target_stack"): str,
        vol.Optional("source_chip", default="unknown"): str,
        vol.Optional("target_chip", default="unknown"): str,
    }
)
@websocket_api.async_response
async def ws_diff(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Preview devices, entities, and hardware IEEE compatibility before migrating."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    src_conn = orchestrator.get_radio_connector(msg["source_stack"])
    network = await src_conn.extract_network()
    devices = await src_conn.extract_devices()

    hw_compat = check_ieee_migration_compatibility(
        source_chip=msg["source_chip"],
        target_chip=msg["target_chip"],
        source_ieee=network.coordinator_ieee,
    )

    connection.send_result(
        msg["id"],
        {
            "network": network.to_dict(),
            "devices": [d.to_dict() for d in devices],
            "hardware_compatibility": hw_compat,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/migrate",
        vol.Required("source_stack"): str,
        vol.Required("target_stack"): str,
        vol.Optional("frame_counter_margin", default=DEFAULT_FRAME_COUNTER_MARGIN): int,
        vol.Optional("auto_generate_quirks", default=True): bool,
        vol.Optional("remap_entities", default=True): bool,
        vol.Optional("external_archive_path"): str,
        vol.Optional("selected_device_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_migrate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Execute full or partial stack-to-stack migration."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    ext_path = (
        Path(msg["external_archive_path"])
        if msg.get("external_archive_path")
        else None
    )
    report = await orchestrator.async_migrate_stack(
        source_stack=msg["source_stack"],
        target_stack=msg["target_stack"],
        frame_counter_margin=msg["frame_counter_margin"],
        auto_generate_quirks=msg["auto_generate_quirks"],
        remap_entities=msg["remap_entities"],
        external_archive_path=ext_path,
        selected_device_ids=msg.get("selected_device_ids"),
    )
    connection.send_result(msg["id"], report.to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/export",
        vol.Required("source_stack"): str,
        vol.Required("output_path"): str,
        vol.Required("password"): str,
        vol.Optional("frame_counter_margin", default=DEFAULT_FRAME_COUNTER_MARGIN): int,
    }
)
@websocket_api.async_response
async def ws_export_bundle(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Export an encrypted `.zbmig` bundle."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    result = await orchestrator.async_export_encrypted_bundle(
        source_stack=msg["source_stack"],
        output_path=Path(msg["output_path"]),
        password=msg["password"],
        frame_counter_margin=msg["frame_counter_margin"],
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/import",
        vol.Required("bundle_path"): str,
        vol.Required("password"): str,
        vol.Required("target_stack"): str,
        vol.Optional("frame_counter_margin", default=DEFAULT_FRAME_COUNTER_MARGIN): int,
        vol.Optional("auto_generate_quirks", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_import_bundle(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Import an encrypted `.zbmig` bundle."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    report = await orchestrator.async_import_encrypted_bundle(
        bundle_path=Path(msg["bundle_path"]),
        password=msg["password"],
        target_stack=msg["target_stack"],
        frame_counter_margin=msg["frame_counter_margin"],
        auto_generate_quirks=msg["auto_generate_quirks"],
    )
    connection.send_result(msg["id"], report.to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/pairing/start",
        vol.Optional("target_stack", default=STACK_ZHA): str,
        vol.Optional("domains"): [str],
        vol.Optional("selected_device_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_pairing_start(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Start live guided re-pairing session for proprietary hubs."""
    pairing: GuidedPairingEngine = _get_runtime(hass)["guided_pairing"]
    hub_conn = ProprietaryHubConnector(hass, domains=msg.get("domains"))
    devices = await hub_conn.extract_devices()
    selected_ids = msg.get("selected_device_ids")
    if selected_ids is not None:
        wanted = {str(x).strip().lower() for x in selected_ids}
        devices = [
            d
            for d in devices
            if d.internal_id.strip().lower() in wanted
            or (d.ieee_address and d.ieee_address.strip().lower() in wanted)
        ]
    progress = await pairing.async_start_session(
        source_devices=devices, target_stack=msg["target_stack"]
    )
    connection.send_result(
        msg["id"],
        {
            "progress": progress,
            "pending_devices": [d.to_dict() for d in devices],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/pairing/confirm",
        vol.Required("source_internal_id"): str,
        vol.Required("target_device_id"): str,
        vol.Optional("keep_legacy", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_pairing_confirm(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Confirm a guided re-pairing match and remap entities atomically."""
    pairing: GuidedPairingEngine = _get_runtime(hass)["guided_pairing"]
    res = await pairing.async_confirm_match(
        source_internal_id=msg["source_internal_id"],
        target_device_id=msg["target_device_id"],
        keep_legacy=msg["keep_legacy"],
    )
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({vol.Required("type"): "zigbee_migrator/pairing/stop"})
@websocket_api.async_response
async def ws_pairing_stop(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stop active guided re-pairing session."""
    pairing: GuidedPairingEngine = _get_runtime(hass)["guided_pairing"]
    await pairing.async_stop_session()
    connection.send_result(msg["id"], {"stopped": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/dp_sniffer/start",
        vol.Required("ieee_address"): str,
        vol.Optional("duration_seconds", default=30): int,
    }
)
@websocket_api.async_response
async def ws_dp_sniffer_start(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Sniff Tuya 0xEF00 DataPoints for an unknown device."""
    quirk_gen: QuirkGenerator = _get_runtime(hass)["quirk_generator"]
    result = await quirk_gen.async_start_dp_sniffer(
        ieee_address=msg["ieee_address"],
        duration_seconds=msg["duration_seconds"],
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/quirk/generate",
        vol.Required("target_stack"): str,
        vol.Required("manufacturer"): str,
        vol.Required("model"): str,
        vol.Optional("ieee_address"): str,
        vol.Optional("role_assignments"): {int: str},
        vol.Optional("exposes"): [dict],
    }
)
@websocket_api.async_response
async def ws_generate_quirk(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Compile a ZHA Quirk v2 or Z2M External Converter from sniffed DPs or Z2M exposes."""
    quirk_gen: QuirkGenerator = _get_runtime(hass)["quirk_generator"]
    if msg.get("role_assignments") and msg.get("ieee_address"):
        spec = quirk_gen.build_spec_from_sniffed_dps(
            ieee_address=msg["ieee_address"],
            manufacturer=msg["manufacturer"],
            model=msg["model"],
            role_assignments={int(k): v for k, v in msg["role_assignments"].items()},
        )
    elif msg.get("exposes"):
        spec = quirk_gen.build_spec_from_z2m_exposes(
            manufacturer=msg["manufacturer"],
            model=msg["model"],
            exposes=msg["exposes"],
            ieee_address=msg.get("ieee_address"),
        )
    else:
        spec = QuirkSpec(
            manufacturer=msg["manufacturer"],
            model=msg["model"],
            ieee_address=msg.get("ieee_address"),
        )

    if msg["target_stack"] == STACK_ZHA:
        out_path = await quirk_gen.async_generate_zha_quirk(spec)
    else:
        out_path = await quirk_gen.async_generate_z2m_converter(spec)

    connection.send_result(msg["id"], {"generated_path": str(out_path)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/rollback",
        vol.Required("snapshot_path"): str,
    }
)
@websocket_api.async_response
async def ws_rollback(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Restore files from a pre-migration snapshot."""
    backup_mgr: BackupManager = _get_runtime(hass)["backup_manager"]
    restored = await backup_mgr.async_rollback(Path(msg["snapshot_path"]))
    connection.send_result(msg["id"], {"restored_files": restored})


@websocket_api.websocket_command(
    {vol.Required("type"): "zigbee_migrator/wizard/snapshot"}
)
@websocket_api.async_response
async def ws_wizard_snapshot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Step 1 of Guided Mode: create a pre-migration server snapshot."""
    backup_mgr: BackupManager = _get_runtime(hass)["backup_manager"]
    snap_dir = await backup_mgr.async_create_snapshot("guided_wizard")
    snapshots = await backup_mgr.async_list_snapshots()
    latest = snapshots[0] if snapshots else {}
    connection.send_result(
        msg["id"],
        {
            "snapshot_path": str(snap_dir),
            "created_at": latest.get("created_at"),
            "file_count": latest.get("file_count", 0),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/wizard/source_devices",
        vol.Required("source_stack"): str,
        vol.Optional("external_archive_path"): str,
    }
)
@websocket_api.async_response
async def ws_wizard_source_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return all devices found in the selected source stack for partial selection."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    ext_path = (
        Path(msg["external_archive_path"])
        if msg.get("external_archive_path")
        else None
    )
    try:
        devices = await orchestrator.async_list_source_devices(
            source_stack=msg["source_stack"],
            external_archive_path=ext_path,
        )
    except Exception as err:
        connection.send_error(msg["id"], "list_devices_failed", str(err))
        return
    devices_payload: list[dict[str, Any]] = []
    for d in devices:
        d_dict = d.to_dict()
        d_dict["is_online"] = _compute_device_online(hass, d.entities)
        devices_payload.append(d_dict)

    connection.send_result(
        msg["id"],
        {"devices": devices_payload},
    )


def _compute_device_online(hass: HomeAssistant, entities: list[Any]) -> bool:
    """Return True if at least one entity of the device is currently available in HA."""
    if not entities:
        return False
    saw_any = False
    for ent in entities:
        state_obj = hass.states.get(ent.old_entity_id)
        if state_obj is None:
            continue
        saw_any = True
        if state_obj.state not in ("unavailable", "unknown"):
            return True
    return False if saw_any else False


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/wizard/prepare_conversions",
        vol.Required("source_stack"): str,
        vol.Required("target_stack"): str,
        vol.Optional("external_archive_path"): str,
        vol.Optional("selected_device_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_wizard_prepare_conversions(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Step 4 of Guided Mode: generate Quirks v2 / Z2M Converters for the selected pair."""
    orchestrator: ETLOrchestrator = _get_runtime(hass)["orchestrator"]
    ext_path = (
        Path(msg["external_archive_path"])
        if msg.get("external_archive_path")
        else None
    )
    try:
        res = await orchestrator.async_prepare_conversions(
            source_stack=msg["source_stack"],
            target_stack=msg["target_stack"],
            external_archive_path=ext_path,
            selected_device_ids=msg.get("selected_device_ids"),
        )
    except Exception as err:
        connection.send_error(msg["id"], "conversion_failed", str(err))
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command(
    {vol.Required("type"): "zigbee_migrator/system/restart"}
)
@websocket_api.async_response
async def ws_system_restart(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Step 6 of Guided Mode: restart Home Assistant (admin only)."""
    if connection.user is not None and not connection.user.is_admin:
        connection.send_error(
            msg["id"], "unauthorized", "Droits administrateur requis pour redémarrer."
        )
        return
    await hass.services.async_call("homeassistant", "restart", blocking=False)
    connection.send_result(msg["id"], {"restarting": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/coordinator/probe",
        vol.Required("url"): str,
        vol.Optional("label"): str,
        vol.Optional("save", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_coordinator_probe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Probe a network RJ45/Wi-Fi coordinator (`socket://ip:port`) and optionally save it."""
    norm = normalize_socket_url(msg["url"])
    if not norm:
        connection.send_error(
            msg["id"],
            "invalid_url",
            "URL invalide : utilisez le format socket://IP:PORT (ex: socket://192.168.1.50:6638).",
        )
        return

    host_port = norm.replace("socket://", "")
    host, port_str = host_port.rsplit(":", 1)
    reachable = await async_probe_tcp_coordinator(host, int(port_str))
    dev = build_network_coordinator_device(
        norm, reachable=reachable, custom_label=msg.get("label")
    )

    if msg.get("save", True):
        entry = _get_runtime(hass).get("entry")
        if entry is not None:
            opts = dict(entry.options or {})
            raw_net = opts.get(CONF_NETWORK_COORDINATORS) or (entry.data or {}).get(
                CONF_NETWORK_COORDINATORS, ""
            )
            existing = (
                [x.strip() for x in raw_net.split(",") if x.strip()]
                if isinstance(raw_net, str)
                else [str(x).strip() for x in raw_net if str(x).strip()]
            )
            if norm not in existing:
                existing.append(norm)
            opts[CONF_NETWORK_COORDINATORS] = ", ".join(existing)
            hass.config_entries.async_update_entry(entry, options=opts)

    connection.send_result(
        msg["id"],
        {"coordinator": dev.to_dict() if dev else None, "reachable": reachable},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/coordinator/apply",
        vol.Required("target_stack"): str,
        vol.Required("port"): str,
        vol.Optional("adapter"): str,
        vol.Optional("baudrate"): int,
    }
)
@websocket_api.async_response
async def ws_coordinator_apply(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply a coordinator port/adapter/baudrate to ZHA or Zigbee2MQTT (admin only)."""
    if connection.user is not None and not connection.user.is_admin:
        connection.send_error(
            msg["id"], "unauthorized", "Droits administrateur requis."
        )
        return

    runtime = _get_runtime(hass)
    orchestrator: ETLOrchestrator = runtime["orchestrator"]
    backup_mgr: BackupManager = runtime["backup_manager"]
    await backup_mgr.async_create_snapshot(f"apply_port_{msg['target_stack']}")

    target = msg["target_stack"]
    port = msg["port"].strip()
    updated = False
    if target == STACK_ZHA:
        conn = orchestrator.get_radio_connector(STACK_ZHA)
        updated = await conn.update_config_entry_serial_port(port)  # type: ignore[attr-defined]
    elif target == STACK_Z2M:
        conn = orchestrator.get_radio_connector(STACK_Z2M)
        updated = await conn.update_configuration_serial(  # type: ignore[attr-defined]
            port, adapter=msg.get("adapter"), baudrate=msg.get("baudrate")
        )
    else:
        connection.send_error(
            msg["id"],
            "unsupported_stack",
            f"Mise à jour de port non supportée pour {target}.",
        )
        return

    connection.send_result(msg["id"], {"updated": updated, "port": port, "target_stack": target})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "zigbee_migrator/settings/update",
        vol.Required("settings"): dict,
    }
)
@websocket_api.async_response
async def ws_settings_update(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist refined integration settings into ConfigEntry options (admin only)."""
    if connection.user is not None and not connection.user.is_admin:
        connection.send_error(
            msg["id"], "unauthorized", "Droits administrateur requis."
        )
        return

    entry = _get_runtime(hass).get("entry")
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Intégration non initialisée.")
        return

    allowed_keys = {
        CONF_SOURCE_STACK,
        CONF_TARGET_STACK,
        CONF_COORDINATOR_PORT,
        CONF_NETWORK_COORDINATORS,
        CONF_BAUDRATE,
        CONF_FRAME_COUNTER_MARGIN,
        CONF_AUTO_GENERATE_QUIRKS,
        CONF_AUTO_BACKUP_BEFORE_MIGRATE,
        CONF_AUTO_UPDATE_COORDINATOR_PORT,
        CONF_KEEP_LEGACY_ENTITIES,
        CONF_LEGACY_SUFFIX,
    }
    opts = dict(entry.options or {})
    for k, v in (msg.get("settings") or {}).items():
        if k in allowed_keys:
            opts[k] = v
    hass.config_entries.async_update_entry(entry, options=opts)
    connection.send_result(msg["id"], {"saved": True, "settings": opts})
