"""Zigbee2MQTT (Z2M) connector.

Supports Supervisor add-on lifecycle control, MQTT restart fallback,
`coordinator_backup.json` (Open ZigBee Backup), line-by-line `database.db`,
`configuration.yaml` device mapping, and `state.json` cleanup.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import yaml

from ..const import STACK_Z2M, Z2M_ADDON_SLUG, Z2M_DIR_NAME
from ..models import (
    PivotDevice,
    PivotEntity,
    PivotNetwork,
    PivotNetworkNode,
    QuirkSpec,
    ieee_to_hex_compact,
    normalize_ieee,
    normalize_pan_id,
)
from .base import BaseRadioConnector, ConnectorError

_LOGGER = logging.getLogger(__name__)


class Z2MConnector(BaseRadioConnector):
    """Connector for Zigbee2MQTT (HA Add-on or external Docker/standalone)."""

    stack_id = STACK_Z2M

    def __init__(
        self,
        hass: Any,
        config_dir: Path | None = None,
        z2m_dir: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._z2m_dir = z2m_dir or (self._config_dir / Z2M_DIR_NAME)
        self._db_path = self._z2m_dir / "database.db"
        self._backup_path = self._z2m_dir / "coordinator_backup.json"
        self._cfg_path = self._z2m_dir / "configuration.yaml"
        self._state_path = self._z2m_dir / "state.json"

    @property
    def z2m_dir(self) -> Path:
        return self._z2m_dir

    async def is_available(self) -> bool:
        def _check() -> bool:
            return self._z2m_dir.exists() and (
                self._db_path.exists()
                or self._backup_path.exists()
                or self._cfg_path.exists()
            )

        return await self._run_io(_check)

    async def stop_service(self) -> None:
        """Stop Z2M via official Supervisor API; log guidance if running externally."""
        if await self._async_addon_action(Z2M_ADDON_SLUG, "stop"):
            _LOGGER.info("Stopped Zigbee2MQTT Supervisor add-on")
            return
        _LOGGER.info(
            "Supervisor stop for Zigbee2MQTT unavailable; "
            "assuming external container or manual stop."
        )

    async def start_service(self) -> None:
        """Start Z2M via official Supervisor API or trigger MQTT bridge restart."""
        if await self._async_addon_action(Z2M_ADDON_SLUG, "start"):
            _LOGGER.info("Started Zigbee2MQTT Supervisor add-on")
            return

        # Fallback: MQTT bridge restart if MQTT integration is loaded
        if self._hass is not None and self._hass.services.has_service("mqtt", "publish"):
            await self._hass.services.async_call(
                "mqtt",
                "publish",
                {"topic": "zigbee2mqtt/bridge/request/restart", "payload": "{}"},
                blocking=False,
            )
            _LOGGER.info("Published MQTT restart request to zigbee2mqtt/bridge/request/restart")

    async def extract_network(self) -> PivotNetwork:
        """Extract network backup from `coordinator_backup.json` and enrich with `database.db`."""
        if not await self._run_io(self._backup_path.exists):
            raise ConnectorError(
                f"Z2M coordinator_backup.json not found at {self._backup_path}"
            )
        backup_data = await self._read_json(self._backup_path)
        pivot = PivotNetwork.from_open_zigbee_backup(
            backup_data, source_stack=STACK_Z2M
        )

        # Enrich with database.db nodes (powerSource, manufName, modelId, epList)
        if await self._run_io(self._db_path.exists):
            db_entries = await self._read_database_lines()
            nodes_by_ieee: dict[str, PivotNetworkNode] = {
                n.ieee_address: n for n in pivot.devices_network_table
            }
            for entry in db_entries:
                ieee_raw = entry.get("ieeeAddr")
                if not ieee_raw:
                    continue
                ieee_norm = normalize_ieee(str(ieee_raw))
                nwk_hex = normalize_pan_id(entry.get("nwkAddr", 0))
                dev_type = str(entry.get("type", "")).lower()
                is_coord = dev_type == "coordinator" or nwk_hex == "0000"
                is_router = dev_type == "router"

                node = nodes_by_ieee.get(ieee_norm)
                if node is None:
                    node = PivotNetworkNode(
                        ieee_address=ieee_norm,
                        nwk_address=nwk_hex,
                        is_router=is_router,
                        is_coordinator=is_coord,
                    )
                    nodes_by_ieee[ieee_norm] = node
                node.is_router = is_router
                node.is_coordinator = is_coord
                node.manufacturer_code = entry.get("manufId")
                node.manufacturer_name = entry.get("manufName")
                node.model_id = entry.get("modelId")
                node.power_source = entry.get("powerSource")
            pivot.devices_network_table = list(nodes_by_ieee.values())

        return pivot

    async def _read_database_lines(self) -> list[dict[str, Any]]:
        """Read NDJSON `database.db` line-by-line without blocking."""

        def _read() -> list[dict[str, Any]]:
            entries: list[dict[str, Any]] = []
            if not self._db_path.exists():
                return entries
            for line in self._db_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                    if isinstance(obj, dict):
                        entries.append(obj)
                except json.JSONDecodeError:
                    _LOGGER.warning("Skipping malformed line in Z2M database.db")
            return entries

        return await self._run_io(_read)

    async def _write_database_lines(self, entries: list[dict[str, Any]]) -> None:
        """Write NDJSON `database.db` atomically."""

        def _write() -> None:
            self._z2m_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._db_path.with_suffix(".db.tmp")
            lines = [json.dumps(e, separators=(",", ":"), ensure_ascii=False) for e in entries]
            tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            os.replace(tmp, self._db_path)

        await self._run_io(_write)

    async def _read_z2m_config(self) -> dict[str, Any]:
        def _read() -> dict[str, Any]:
            if not self._cfg_path.exists():
                return {}
            loaded = yaml.safe_load(self._cfg_path.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}

        return await self._run_io(_read)

    async def _write_z2m_config(self, cfg: dict[str, Any]) -> None:
        def _write() -> None:
            self._z2m_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._cfg_path.with_suffix(".yaml.tmp")
            tmp.write_text(
                yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
            os.replace(tmp, self._cfg_path)

        await self._run_io(_write)

    async def _read_z2m_devices_map(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Load Z2M devices map whether inline dict or external devices.yaml."""
        raw_devs = cfg.get("devices")
        if isinstance(raw_devs, dict):
            return dict(raw_devs)
        ext_files: list[str] = []
        if isinstance(raw_devs, str) and raw_devs.strip():
            ext_files = [raw_devs.strip()]
        elif isinstance(raw_devs, list):
            ext_files = [str(f).strip() for f in raw_devs if str(f).strip()]

        merged: dict[str, Any] = {}
        for rel in ext_files:
            ext_path = self._z2m_dir / rel
            loaded = await self._run_io(
                lambda p=ext_path: (
                    yaml.safe_load(p.read_text(encoding="utf-8"))
                    if p.exists()
                    else {}
                )
            )
            if isinstance(loaded, dict):
                merged.update(loaded)
        return merged

    async def _write_z2m_devices_map(
        self, cfg: dict[str, Any], cfg_devices: dict[str, Any]
    ) -> None:
        """Persist Z2M devices map back to inline configuration.yaml or devices.yaml."""
        raw_devs = cfg.get("devices")
        target_rel: str | None = None
        if isinstance(raw_devs, str) and raw_devs.strip():
            target_rel = raw_devs.strip()
        elif isinstance(raw_devs, list) and raw_devs:
            target_rel = str(raw_devs[0]).strip()

        if target_rel:
            ext_path = self._z2m_dir / target_rel

            def _write_ext() -> None:
                ext_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = ext_path.with_suffix(ext_path.suffix + ".tmp")
                tmp.write_text(
                    yaml.safe_dump(cfg_devices, sort_keys=False, allow_unicode=True),
                    encoding="utf-8",
                )
                os.replace(tmp, ext_path)

            await self._run_io(_write_ext)
        else:
            cfg["devices"] = cfg_devices
            await self._write_z2m_config(cfg)

    async def extract_devices(self) -> list[PivotDevice]:
        """Extract Z2M devices from `database.db`, `configuration.yaml`, and HA registries."""
        db_entries = await self._read_database_lines()
        cfg = await self._read_z2m_config()
        cfg_devices = await self._read_z2m_devices_map(cfg)
        ha_devs, ha_ents = self._read_ha_registries_for_z2m()

        devices: list[PivotDevice] = []
        for entry in db_entries:
            if str(entry.get("type", "")).lower() == "coordinator":
                continue
            ieee_raw = entry.get("ieeeAddr")
            if not ieee_raw:
                continue
            ieee_norm = normalize_ieee(str(ieee_raw))
            hex_key = ieee_to_hex_compact(ieee_norm)
            dev_cfg = cfg_devices.get(hex_key, {}) or {}
            friendly_name = dev_cfg.get("friendly_name") or hex_key

            ep_map: dict[int, dict[str, list[int]]] = {}
            for ep_id_raw, ep_obj in (entry.get("endpoints") or {}).items():
                try:
                    ep_id = int(ep_id_raw)
                except ValueError:
                    continue
                ep_map[ep_id] = {
                    "in_clusters": [int(c) for c in ep_obj.get("inClusterList", [])],
                    "out_clusters": [int(c) for c in ep_obj.get("outClusterList", [])],
                }

            uses_ef00 = any(
                0xEF00 in ep.get("in_clusters", []) or 0xEF00 in ep.get("out_clusters", [])
                for ep in ep_map.values()
            )

            manuf = str(entry.get("manufName") or "Unknown")
            model = str(entry.get("modelId") or "Unknown")
            ha_dev = ha_devs.get(ieee_norm, {}) or ha_devs.get(friendly_name, {})
            entities = ha_ents.get(ha_dev.get("id", ""), [])

            devices.append(
                PivotDevice(
                    internal_id=str(ha_dev.get("id") or entry.get("id") or ieee_norm),
                    ieee_address=ieee_norm,
                    manufacturer=str(ha_dev.get("manufacturer") or manuf),
                    model=str(ha_dev.get("model") or model),
                    sw_version=entry.get("swBuildId") or ha_dev.get("sw_version"),
                    original_name=friendly_name,
                    custom_name=ha_dev.get("name_by_user") or friendly_name,
                    area_name=ha_dev.get("area_name"),
                    source_domain=STACK_Z2M,
                    entities=entities,
                    quirk_spec=QuirkSpec(
                        manufacturer=manuf,
                        model=model,
                        ieee_address=ieee_norm,
                        uses_tuya_ef00=uses_ef00,
                        endpoints=ep_map,
                        source_stack=STACK_Z2M,
                    ),
                    extra_metadata={
                        "nwkAddr": entry.get("nwkAddr"),
                        "type": entry.get("type"),
                        "manufId": entry.get("manufId"),
                        "powerSource": entry.get("powerSource"),
                        "z2m_options": dev_cfg,
                    },
                )
            )
        return devices

    def _read_ha_registries_for_z2m(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[PivotEntity]]]:
        if self._hass is None:
            return ({}, {})
        try:
            from homeassistant.helpers import (
                area_registry as ar,
                device_registry as dr,
                entity_registry as er,
            )

            dev_reg = dr.async_get(self._hass)
            ent_reg = er.async_get(self._hass)
            area_reg = ar.async_get(self._hass)
        except Exception:
            return ({}, {})

        devs_by_key: dict[str, dict[str, Any]] = {}
        ents_by_dev: dict[str, list[PivotEntity]] = {}

        dev_iter = (
            dev_reg.devices.values()
            if isinstance(dev_reg.devices, dict)
            else dev_reg.devices
        )
        for dev in dev_iter:
            z2m_key: str | None = None
            for ident_tuple in dev.identifiers:
                if len(ident_tuple) >= 2 and ident_tuple[0] == "mqtt" and "zigbee2mqtt_" in str(ident_tuple[1]):
                    z2m_key = str(ident_tuple[1]).split("zigbee2mqtt_", 1)[1]
                    break
            if not z2m_key:
                continue

            area_name = None
            if dev.area_id:
                area = area_reg.async_get_area(dev.area_id)
                if area:
                    area_name = area.name

            info = {
                "id": dev.id,
                "name": dev.name,
                "name_by_user": dev.name_by_user,
                "manufacturer": dev.manufacturer,
                "model": dev.model,
                "sw_version": dev.sw_version,
                "area_name": area_name,
            }
            devs_by_key[z2m_key] = info
            try:
                devs_by_key[normalize_ieee(z2m_key)] = info
            except ValueError:
                pass

            ents_by_dev[dev.id] = [
                PivotEntity(
                    old_entity_id=ent.entity_id,
                    unique_id=ent.unique_id,
                    domain=ent.domain,
                    device_class=ent.device_class or ent.original_device_class,
                    unit_of_measurement=ent.unit_of_measurement,
                    entity_category=(
                        str(ent.entity_category) if ent.entity_category else None
                    ),
                    disabled_by=str(ent.disabled_by) if ent.disabled_by else None,
                    custom_name=ent.name,
                    icon=ent.icon,
                    original_name=ent.original_name,
                    platform=ent.platform,
                )
                for ent in er.async_entries_for_device(
                    ent_reg, dev.id, include_disabled_entities=True
                )
            ]
        return (devs_by_key, ents_by_dev)

    async def inject_network(self, network: PivotNetwork) -> None:
        """Write `coordinator_backup.json` and seed `database.db` coordinator/nodes."""
        open_backup = network.to_open_zigbee_backup()
        await self._write_json_atomic(self._backup_path, open_backup)

        existing = await self._read_database_lines()
        by_ieee: dict[str, dict[str, Any]] = {
            normalize_ieee(str(e["ieeeAddr"])): e
            for e in existing
            if e.get("ieeeAddr")
        }

        next_id = max((int(e.get("id", 0)) for e in existing), default=0) + 1
        coord_ieee = network.coordinator_ieee
        if coord_ieee not in by_ieee:
            by_ieee[coord_ieee] = {
                "id": next_id,
                "type": "Coordinator",
                "ieeeAddr": ieee_to_hex_compact(coord_ieee),
                "nwkAddr": 0,
                "manufId": 0,
                "epList": [1, 242],
                "endpoints": {},
                "interviewCompleted": True,
                "meta": {},
            }
            next_id += 1

        for node in network.devices_network_table:
            if node.is_coordinator or node.ieee_address == coord_ieee:
                continue
            if node.ieee_address not in by_ieee:
                by_ieee[node.ieee_address] = {
                    "id": next_id,
                    "type": "Router" if node.is_router else "EndDevice",
                    "ieeeAddr": ieee_to_hex_compact(node.ieee_address),
                    "nwkAddr": int(node.nwk_address, 16),
                    "manufId": node.manufacturer_code or 0,
                    "manufName": node.manufacturer_name or "",
                    "powerSource": node.power_source
                    or ("Mains (single phase)" if node.is_router else "Battery"),
                    "modelId": node.model_id or "",
                    "epList": [1],
                    "endpoints": {},
                    "interviewCompleted": True,
                    "meta": {},
                }
                next_id += 1

        await self._write_database_lines(list(by_ieee.values()))
        _LOGGER.info(
            "Injected Z2M coordinator_backup.json and %d database.db entries",
            len(by_ieee),
        )

    async def inject_devices(self, devices: list[PivotDevice]) -> None:
        """Update `database.db` metadata, `configuration.yaml` devices, and clean `state.json`."""
        existing = await self._read_database_lines()
        by_ieee: dict[str, dict[str, Any]] = {
            normalize_ieee(str(e["ieeeAddr"])): e
            for e in existing
            if e.get("ieeeAddr")
        }
        next_id = max((int(e.get("id", 0)) for e in existing), default=1) + 1

        cfg = await self._read_z2m_config()
        cfg_devices = await self._read_z2m_devices_map(cfg)

        for dev in devices:
            if not dev.ieee_address:
                continue
            hex_key = ieee_to_hex_compact(dev.ieee_address)
            friendly = dev.custom_name or dev.original_name or hex_key

            # Update configuration.yaml / devices.yaml devices section
            dev_opts = dict(cfg_devices.get(hex_key) or {})
            dev_opts["friendly_name"] = friendly
            cfg_devices[hex_key] = dev_opts

            nwk_raw = dev.extra_metadata.get("nwkAddr", dev.extra_metadata.get("nwk", 0))
            if isinstance(nwk_raw, str):
                try:
                    nwk_int = int(nwk_raw, 16) if nwk_raw.startswith("0x") else int(nwk_raw)
                except ValueError:
                    nwk_int = 0
            else:
                nwk_int = int(nwk_raw or 0)

            # Enrich database.db entry
            entry = by_ieee.get(dev.ieee_address)
            if entry is None:
                entry = {
                    "id": next_id,
                    "type": dev.extra_metadata.get("type", "EndDevice"),
                    "ieeeAddr": hex_key,
                    "nwkAddr": nwk_int,
                    "manufId": dev.extra_metadata.get("manufId", 0),
                    "manufName": dev.manufacturer,
                    "powerSource": dev.extra_metadata.get("powerSource", "Battery"),
                    "modelId": dev.model,
                    "epList": [1],
                    "endpoints": {},
                    "interviewCompleted": True,
                    "meta": {},
                }
                next_id += 1
                by_ieee[dev.ieee_address] = entry
            else:
                if dev.manufacturer and not entry.get("manufName"):
                    entry["manufName"] = dev.manufacturer
                if dev.model and not entry.get("modelId"):
                    entry["modelId"] = dev.model

            if dev.quirk_spec and dev.quirk_spec.endpoints:
                ep_list = sorted(dev.quirk_spec.endpoints.keys())
                entry["epList"] = ep_list
                endpoints_obj = entry.setdefault("endpoints", {})
                for ep_id, cl in dev.quirk_spec.endpoints.items():
                    ep_str = str(ep_id)
                    if ep_str not in endpoints_obj:
                        endpoints_obj[ep_str] = {
                            "profId": 260,
                            "epId": ep_id,
                            "devId": 0,
                            "inClusterList": cl.get("in_clusters", []),
                            "outClusterList": cl.get("out_clusters", []),
                            "clusters": {},
                            "binds": [],
                        }

        await self._write_z2m_devices_map(cfg, cfg_devices)
        await self._write_database_lines(list(by_ieee.values()))

    async def update_configuration_serial(
        self,
        new_port: str,
        adapter: str | None = None,
        baudrate: int | None = None,
    ) -> bool:
        """Update Z2M `serial.port`, `serial.adapter`, and `serial.baudrate` atomically."""
        if not await self._run_io(self._cfg_path.exists):
            return False
        cfg = await self._read_z2m_config()
        serial_cfg = cfg.get("serial")
        if not isinstance(serial_cfg, dict):
            serial_cfg = {}
        serial_cfg["port"] = new_port
        if adapter and adapter != "unknown":
            serial_cfg["adapter"] = adapter
        if baudrate:
            serial_cfg["baudrate"] = int(baudrate)
        cfg["serial"] = serial_cfg
        await self._write_z2m_config(cfg)
        _LOGGER.info("Updated Z2M serial configuration to port=%s adapter=%s", new_port, adapter)
        return True
