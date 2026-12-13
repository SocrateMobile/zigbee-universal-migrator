"""ZHA (Zigbee Home Automation) connector.

Supports async SQLite reading/writing of `/config/zigbee.db` (v12/v13 schema),
native `zigpy.backups.BackupManager` Open ZigBee Backup generation/restore,
and ZHA config_entry management.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any

from ..const import STACK_ZHA
from ..models import (
    NetworkKey,
    NetworkMetadata,
    PivotDevice,
    PivotEntity,
    PivotNetwork,
    PivotNetworkNode,
    QuirkSpec,
    TrustCenterLinkKey,
    normalize_hex_key,
    normalize_ieee,
    normalize_pan_id,
)
from .base import BaseRadioConnector, ConnectorError

_LOGGER = logging.getLogger(__name__)


class ZHAConnector(BaseRadioConnector):
    """Connector for Home Assistant's built-in ZHA integration."""

    stack_id = STACK_ZHA

    def __init__(
        self,
        hass: Any,
        config_dir: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._db_path = db_path or (self._config_dir / "zigbee.db")

    @property
    def db_path(self) -> Path:
        return self._db_path

    async def is_available(self) -> bool:
        return await self._run_io(self._db_path.exists)

    def _get_zha_config_entry(self) -> Any | None:
        if self._hass is None or not hasattr(self._hass, "config_entries"):
            return None
        entries = self._hass.config_entries.async_entries("zha")
        return entries[0] if entries else None

    async def stop_service(self) -> None:
        """Unload ZHA config entry cleanly so zigbee.db is unlocked."""
        entry = self._get_zha_config_entry()
        if entry is not None and self._hass is not None:
            _LOGGER.info("Unloading ZHA config entry %s before DB access", entry.entry_id)
            await self._hass.config_entries.async_unload(entry.entry_id)

    async def start_service(self) -> None:
        """Reload/setup ZHA config entry after migration."""
        entry = self._get_zha_config_entry()
        if entry is not None and self._hass is not None:
            _LOGGER.info("Reloading ZHA config entry %s", entry.entry_id)
            await self._hass.config_entries.async_reload(entry.entry_id)

    def _get_zha_gateway(self) -> Any | None:
        """Retrieve live ZHA gateway / zigpy ControllerApplication if loaded."""
        if self._hass is None:
            return None
        zha_data = self._hass.data.get("zha")
        if zha_data is None:
            return None
        gateway = getattr(zha_data, "gateway_proxy", None)
        if gateway is not None:
            return getattr(gateway, "gateway", gateway)
        if isinstance(zha_data, dict):
            return zha_data.get("gateway")
        return getattr(zha_data, "gateway", None)

    async def _detect_schema_suffix(self, db: Any) -> str:
        """Detect highest devices_vXX table suffix in zigbee.db (v11..v15+)."""
        async with db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'devices_v%'"
        ) as cursor:
            rows = await cursor.fetchall()
        versions: list[tuple[int, str]] = []
        for (name,) in rows:
            suffix = str(name).replace("devices_", "", 1)
            if suffix.startswith("v") and suffix[1:].isdigit():
                versions.append((int(suffix[1:]), suffix))
        if versions:
            versions.sort(reverse=True)
            return versions[0][1]
        raise ConnectorError("No supported devices_vXX table found in zigbee.db")

    async def _open_aiosqlite(self) -> Any:
        try:
            import aiosqlite
        except ImportError as err:
            raise ConnectorError("aiosqlite is required for ZHA DB access") from err
        return await aiosqlite.connect(str(self._db_path))

    async def extract_network(self) -> PivotNetwork:
        """Extract network credentials via live zigpy BackupManager or zigbee.db."""
        gateway = self._get_zha_gateway()
        app = getattr(gateway, "application_controller", None) if gateway else None

        if app is not None and hasattr(app, "backups"):
            try:
                backup = await app.backups.create_backup(load_devices=True)
                return PivotNetwork.from_open_zigbee_backup(
                    backup.as_dict(), source_stack=STACK_ZHA
                )
            except Exception as err:
                _LOGGER.warning(
                    "Live zigpy BackupManager failed (%s), falling back to zigbee.db", err
                )

        if not await self.is_available():
            raise ConnectorError(f"ZHA database not found at {self._db_path}")

        db = await self._open_aiosqlite()
        try:
            ver = await self._detect_schema_suffix(db)
            backup_row = None
            async with db.execute(
                f"SELECT backup_json FROM network_backups_{ver} ORDER BY id DESC LIMIT 1"
            ) as cursor:
                backup_row = await cursor.fetchone()

            if backup_row and backup_row[0]:
                backup_dict = json.loads(backup_row[0])
                pivot = PivotNetwork.from_open_zigbee_backup(
                    backup_dict, source_stack=STACK_ZHA
                )
            else:
                raise ConnectorError(
                    "No network_backups entry in zigbee.db; ensure ZHA has created at least one backup"
                )

            # Enrich node table from devices & node_descriptors tables
            nodes_by_ieee: dict[str, PivotNetworkNode] = {
                n.ieee_address: n for n in pivot.devices_network_table
            }
            dev_cols = await _table_columns(db, f"devices_{ver}")
            nd_cols = await _table_columns(db, f"node_descriptors_{ver}")
            nwk_expr = (
                "d.nwk"
                if "nwk" in dev_cols
                else ("d.nwk_address" if "nwk_address" in dev_cols else "'fffe'")
            )
            nd_expr = "nd.value" if "value" in nd_cols else "NULL"
            join_clause = (
                f"LEFT JOIN node_descriptors_{ver} nd ON d.ieee = nd.ieee"
                if "value" in nd_cols
                else ""
            )
            if "ieee" in dev_cols:
                query = f"SELECT d.ieee, {nwk_expr}, {nd_expr} FROM devices_{ver} d {join_clause}"
                async with db.execute(query) as cursor:
                    async for ieee, nwk, nd_blob in cursor:
                        ieee_norm = normalize_ieee(str(ieee))
                        nwk_hex = (
                            normalize_pan_id(int(nwk))
                            if isinstance(nwk, int)
                            else normalize_pan_id(str(nwk or "fffe"))
                        )
                        nd_hex = (
                            nd_blob.hex()
                            if isinstance(nd_blob, (bytes, bytearray))
                            else None
                        )
                        if ieee_norm in nodes_by_ieee:
                            nodes_by_ieee[ieee_norm].nwk_address = nwk_hex
                            if nd_hex:
                                nodes_by_ieee[ieee_norm].node_descriptor = nd_hex
                        else:
                            nodes_by_ieee[ieee_norm] = PivotNetworkNode(
                                ieee_address=ieee_norm,
                                nwk_address=nwk_hex,
                                node_descriptor=nd_hex,
                                is_coordinator=(nwk_hex == "0000"),
                            )

            pivot.devices_network_table = list(nodes_by_ieee.values())
            return pivot
        finally:
            await db.close()

    async def extract_devices(self) -> list[PivotDevice]:
        """Extract ZHA devices via live zigpy app.devices or introspected zigbee.db."""
        ha_devices_by_ieee, ha_entities_by_dev = self._read_ha_registries_for_zha()

        # Fast path: read directly from live zigpy ControllerApplication when ZHA is running
        gateway = self._get_zha_gateway()
        app = getattr(gateway, "application_controller", None) if gateway else None
        live_devices = getattr(app, "devices", None) if app is not None else None
        if isinstance(live_devices, dict) and live_devices:
            devices: list[PivotDevice] = []
            seen_ieees: set[str] = set()
            for dev in live_devices.values():
                if getattr(dev, "nwk", None) == 0:
                    continue
                ieee_norm = normalize_ieee(str(dev.ieee))
                seen_ieees.add(ieee_norm)
                manuf = str(getattr(dev, "manufacturer", None) or "Unknown")
                model = str(getattr(dev, "model", None) or "Unknown")
                ep_map: dict[int, dict[str, list[int]]] = {}
                for ep_id, ep in getattr(dev, "endpoints", {}).items():
                    if ep_id == 0:
                        continue
                    in_cls = [int(c) for c in getattr(ep, "in_clusters", {})]
                    out_cls = [int(c) for c in getattr(ep, "out_clusters", {})]
                    ep_map[int(ep_id)] = {
                        "in_clusters": in_cls,
                        "out_clusters": out_cls,
                    }
                uses_ef00 = any(
                    0xEF00 in ep["in_clusters"] or 0xEF00 in ep["out_clusters"]
                    for ep in ep_map.values()
                )
                ha_dev = ha_devices_by_ieee.get(ieee_norm, {})
                dev_id = ha_dev.get("id", ieee_norm)
                devices.append(
                    PivotDevice(
                        internal_id=str(dev_id),
                        ieee_address=ieee_norm,
                        manufacturer=str(ha_dev.get("manufacturer") or manuf),
                        model=str(ha_dev.get("model") or model),
                        sw_version=ha_dev.get("sw_version"),
                        original_name=ha_dev.get("name"),
                        custom_name=ha_dev.get("name_by_user"),
                        area_name=ha_dev.get("area_name"),
                        source_domain=STACK_ZHA,
                        entities=ha_entities_by_dev.get(dev_id, []),
                        quirk_spec=QuirkSpec(
                            manufacturer=manuf,
                            model=model,
                            ieee_address=ieee_norm,
                            uses_tuya_ef00=uses_ef00,
                            endpoints=ep_map,
                            source_stack=STACK_ZHA,
                        ),
                        extra_metadata={"nwk": int(getattr(dev, "nwk", 0) or 0)},
                    )
                )
            if devices:
                return devices

        if not await self.is_available():
            if ha_devices_by_ieee:
                return self._build_devices_from_ha_only(
                    ha_devices_by_ieee, ha_entities_by_dev
                )
            raise ConnectorError(f"ZHA database not found at {self._db_path}")

        db = await self._open_aiosqlite()
        try:
            ver = await self._detect_schema_suffix(db)

            # Load attributes cache (supports both cluster_id/attr_id and legacy cluster/attrid)
            attrs_by_ieee: dict[str, dict[tuple[int, int, int], Any]] = {}
            attr_table = f"attributes_cache_{ver}"
            attr_cols = await _table_columns(db, attr_table)
            cluster_col = (
                "cluster_id"
                if "cluster_id" in attr_cols
                else ("cluster" if "cluster" in attr_cols else None)
            )
            attr_col = (
                "attr_id"
                if "attr_id" in attr_cols
                else ("attrid" if "attrid" in attr_cols else None)
            )
            if cluster_col and attr_col and "value" in attr_cols:
                async with db.execute(
                    f"SELECT ieee, endpoint_id, {cluster_col}, {attr_col}, value FROM {attr_table}"
                ) as cursor:
                    async for ieee, ep_id, cluster, attrid, value in cursor:
                        ieee_norm = normalize_ieee(str(ieee))
                        attrs_by_ieee.setdefault(ieee_norm, {})[
                            (int(ep_id), int(cluster), int(attrid))
                        ] = value

            # Load endpoints & clusters (supports in_clusters_vXX/out_clusters_vXX & legacy clusters_vXX)
            eps_by_ieee: dict[str, dict[int, dict[str, list[int]]]] = {}
            if await _table_exists(db, f"endpoints_{ver}"):
                async with db.execute(
                    f"SELECT ieee, endpoint_id FROM endpoints_{ver}"
                ) as cursor:
                    async for ieee, ep_id in cursor:
                        ieee_norm = normalize_ieee(str(ieee))
                        eps_by_ieee.setdefault(ieee_norm, {})[int(ep_id)] = {
                            "in_clusters": [],
                            "out_clusters": [],
                        }

            in_cl_cols = await _table_columns(db, f"in_clusters_{ver}")
            if in_cl_cols:
                c_col = "cluster_id" if "cluster_id" in in_cl_cols else ("cluster" if "cluster" in in_cl_cols else None)
                if c_col:
                    async with db.execute(
                        f"SELECT ieee, endpoint_id, {c_col} FROM in_clusters_{ver}"
                    ) as cursor:
                        async for ieee, ep_id, cluster in cursor:
                            ieee_norm = normalize_ieee(str(ieee))
                            ep_dict = eps_by_ieee.setdefault(ieee_norm, {}).setdefault(
                                int(ep_id), {"in_clusters": [], "out_clusters": []}
                            )
                            ep_dict["in_clusters"].append(int(cluster))

            out_cl_cols = await _table_columns(db, f"out_clusters_{ver}")
            if out_cl_cols:
                c_col = "cluster_id" if "cluster_id" in out_cl_cols else ("cluster" if "cluster" in out_cl_cols else None)
                if c_col:
                    async with db.execute(
                        f"SELECT ieee, endpoint_id, {c_col} FROM out_clusters_{ver}"
                    ) as cursor:
                        async for ieee, ep_id, cluster in cursor:
                            ieee_norm = normalize_ieee(str(ieee))
                            ep_dict = eps_by_ieee.setdefault(ieee_norm, {}).setdefault(
                                int(ep_id), {"in_clusters": [], "out_clusters": []}
                            )
                            ep_dict["out_clusters"].append(int(cluster))
            else:
                cl_cols = await _table_columns(db, f"clusters_{ver}")
                if cl_cols:
                    c_col = "cluster_id" if "cluster_id" in cl_cols else ("cluster" if "cluster" in cl_cols else None)
                    if c_col and "cluster_type" in cl_cols:
                        async with db.execute(
                            f"SELECT ieee, endpoint_id, cluster_type, {c_col} FROM clusters_{ver}"
                        ) as cursor:
                            async for ieee, ep_id, ctype, cluster in cursor:
                                ieee_norm = normalize_ieee(str(ieee))
                                ep_dict = eps_by_ieee.setdefault(ieee_norm, {}).setdefault(
                                    int(ep_id), {"in_clusters": [], "out_clusters": []}
                                )
                                key = "in_clusters" if int(ctype) == 0 else "out_clusters"
                                ep_dict[key].append(int(cluster))
                    elif c_col:
                        async with db.execute(
                            f"SELECT ieee, endpoint_id, {c_col} FROM clusters_{ver}"
                        ) as cursor:
                            async for ieee, ep_id, cluster in cursor:
                                ieee_norm = normalize_ieee(str(ieee))
                                ep_dict = eps_by_ieee.setdefault(ieee_norm, {}).setdefault(
                                    int(ep_id), {"in_clusters": [], "out_clusters": []}
                                )
                                ep_dict["in_clusters"].append(int(cluster))

            devices: list[PivotDevice] = []
            seen_ieees: set[str] = set()
            dev_cols = await _table_columns(db, f"devices_{ver}")
            nwk_col = (
                "nwk"
                if "nwk" in dev_cols
                else ("nwk_address" if "nwk_address" in dev_cols else None)
            )
            nwk_expr = nwk_col if nwk_col else "'fffe'"
            async with db.execute(
                f"SELECT ieee, {nwk_expr} FROM devices_{ver}"
            ) as cursor:
                async for ieee, nwk in cursor:
                    ieee_norm = normalize_ieee(str(ieee))
                    if nwk in (0, "0", "0000", "0x0000"):
                        continue  # Skip coordinator
                    seen_ieees.add(ieee_norm)

                    dev_attrs = attrs_by_ieee.get(ieee_norm, {})
                    manuf = _find_basic_attr(dev_attrs, 0x0004) or "Unknown"
                    model = _find_basic_attr(dev_attrs, 0x0005) or "Unknown"
                    sw_ver = _find_basic_attr(dev_attrs, 0x4000)

                    ha_dev = ha_devices_by_ieee.get(ieee_norm, {})
                    dev_id = ha_dev.get("id", ieee_norm)
                    entities = ha_entities_by_dev.get(dev_id, [])

                    ep_map = eps_by_ieee.get(ieee_norm, {})
                    uses_ef00 = any(
                        0xEF00 in ep.get("in_clusters", [])
                        or 0xEF00 in ep.get("out_clusters", [])
                        for ep in ep_map.values()
                    )

                    quirk_spec = QuirkSpec(
                        manufacturer=str(manuf),
                        model=str(model),
                        ieee_address=ieee_norm,
                        uses_tuya_ef00=uses_ef00,
                        endpoints=ep_map,
                        source_stack=STACK_ZHA,
                    )

                    devices.append(
                        PivotDevice(
                            internal_id=str(dev_id),
                            ieee_address=ieee_norm,
                            manufacturer=str(ha_dev.get("manufacturer") or manuf),
                            model=str(ha_dev.get("model") or model),
                            sw_version=str(ha_dev.get("sw_version") or sw_ver or "") or None,
                            original_name=ha_dev.get("name"),
                            custom_name=ha_dev.get("name_by_user"),
                            area_name=ha_dev.get("area_name"),
                            source_domain=STACK_ZHA,
                            entities=entities,
                            quirk_spec=quirk_spec,
                            extra_metadata={"nwk": nwk},
                        )
                    )

            # Fallback: include any ZHA devices present in HA registry not found in zigbee.db
            for dev in self._build_devices_from_ha_only(
                ha_devices_by_ieee, ha_entities_by_dev
            ):
                if dev.ieee_address not in seen_ieees:
                    devices.append(dev)
            return devices
        finally:
            await db.close()

    @staticmethod
    def _build_devices_from_ha_only(
        ha_devices_by_ieee: dict[str, dict[str, Any]],
        ha_entities_by_dev: dict[str, list[PivotEntity]],
    ) -> list[PivotDevice]:
        devices: list[PivotDevice] = []
        for ieee_norm, ha_dev in ha_devices_by_ieee.items():
            dev_id = ha_dev.get("id", ieee_norm)
            devices.append(
                PivotDevice(
                    internal_id=str(dev_id),
                    ieee_address=ieee_norm,
                    manufacturer=str(ha_dev.get("manufacturer") or "Unknown"),
                    model=str(ha_dev.get("model") or "Unknown"),
                    sw_version=ha_dev.get("sw_version"),
                    original_name=ha_dev.get("name"),
                    custom_name=ha_dev.get("name_by_user"),
                    area_name=ha_dev.get("area_name"),
                    source_domain=STACK_ZHA,
                    entities=ha_entities_by_dev.get(dev_id, []),
                )
            )
        return devices

    def _read_ha_registries_for_zha(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[PivotEntity]]]:
        """Extract ZHA device and entity metadata from HA registries."""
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

        devices_by_ieee: dict[str, dict[str, Any]] = {}
        entities_by_dev: dict[str, list[PivotEntity]] = {}

        dev_iter = (
            dev_reg.devices.values()
            if isinstance(dev_reg.devices, dict)
            else dev_reg.devices
        )
        for dev in dev_iter:
            zha_ieee: str | None = None
            for ident_tuple in dev.identifiers:
                if len(ident_tuple) >= 2 and ident_tuple[0] == "zha":
                    try:
                        zha_ieee = normalize_ieee(str(ident_tuple[1]))
                    except ValueError:
                        continue
            if not zha_ieee:
                continue

            area_name = None
            if dev.area_id:
                area = area_reg.async_get_area(dev.area_id)
                if area:
                    area_name = area.name

            devices_by_ieee[zha_ieee] = {
                "id": dev.id,
                "name": dev.name,
                "name_by_user": dev.name_by_user,
                "manufacturer": dev.manufacturer,
                "model": dev.model,
                "sw_version": dev.sw_version,
                "area_name": area_name,
            }

            ent_list: list[PivotEntity] = []
            for ent in er.async_entries_for_device(
                ent_reg, dev.id, include_disabled_entities=True
            ):
                ent_list.append(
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
                )
            entities_by_dev[dev.id] = ent_list

        return (devices_by_ieee, entities_by_dev)

    async def inject_network(self, network: PivotNetwork) -> None:
        """Restore PivotNetwork into zigbee.db (and live zigpy BackupManager if active)."""
        open_backup = network.to_open_zigbee_backup()

        gateway = self._get_zha_gateway()
        app = getattr(gateway, "application_controller", None) if gateway else None
        if app is not None and hasattr(app, "backups"):
            try:
                from zigpy.backups import NetworkBackup

                zigpy_backup = NetworkBackup.from_dict(open_backup)
                await app.backups.restore_backup(zigpy_backup)
                _LOGGER.info("Restored Open ZigBee Backup directly via zigpy BackupManager")
                return
            except Exception as err:
                _LOGGER.warning(
                    "Live zigpy restore_backup failed (%s); writing directly to zigbee.db",
                    err,
                )

        if not await self.is_available():
            await self._run_io(self._create_minimal_zha_db_sync)

        db = await self._open_aiosqlite()
        try:
            ver = await self._detect_schema_suffix(db)
            backup_json = json.dumps(open_backup)
            await db.execute(
                f"INSERT INTO network_backups_{ver} (id, backup_json) "
                f"VALUES ((SELECT COALESCE(MAX(id), 0) + 1 FROM network_backups_{ver}), ?)",
                (backup_json,),
            )

            # Upsert devices and node descriptors
            dev_cols = await _table_columns(db, f"devices_{ver}")
            nwk_col = (
                "nwk"
                if "nwk" in dev_cols
                else ("nwk_address" if "nwk_address" in dev_cols else "nwk")
            )
            has_status = "status" in dev_cols
            nd_cols = await _table_columns(db, f"node_descriptors_{ver}")
            for node in network.devices_network_table:
                nwk_int = int(node.nwk_address, 16)
                if has_status:
                    await db.execute(
                        f"INSERT OR REPLACE INTO devices_{ver} (ieee, {nwk_col}, status) VALUES (?, ?, ?)",
                        (node.ieee_address, nwk_int, 2),
                    )
                else:
                    await db.execute(
                        f"INSERT OR REPLACE INTO devices_{ver} (ieee, {nwk_col}) VALUES (?, ?)",
                        (node.ieee_address, nwk_int),
                    )
                if node.node_descriptor and "value" in nd_cols:
                    nd_bytes = bytes.fromhex(node.node_descriptor)
                    await db.execute(
                        f"INSERT OR REPLACE INTO node_descriptors_{ver} (ieee, value) VALUES (?, ?)",
                        (node.ieee_address, nd_bytes),
                    )
            await db.commit()
            _LOGGER.info(
                "Injected PivotNetwork (%d nodes) into %s",
                len(network.devices_network_table),
                self._db_path,
            )
        finally:
            await db.close()

    def _create_minimal_zha_db_sync(self) -> None:
        """Create a minimal v13 zigbee.db schema if migrating onto a fresh HA instance."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices_v13 (
                    ieee TEXT PRIMARY KEY,
                    nwk INTEGER,
                    status INTEGER
                );
                CREATE TABLE IF NOT EXISTS endpoints_v13 (
                    ieee TEXT,
                    endpoint_id INTEGER,
                    profile_id INTEGER,
                    device_type INTEGER,
                    status INTEGER,
                    PRIMARY KEY (ieee, endpoint_id)
                );
                CREATE TABLE IF NOT EXISTS in_clusters_v13 (
                    ieee TEXT,
                    endpoint_id INTEGER,
                    cluster INTEGER,
                    PRIMARY KEY (ieee, endpoint_id, cluster)
                );
                CREATE TABLE IF NOT EXISTS out_clusters_v13 (
                    ieee TEXT,
                    endpoint_id INTEGER,
                    cluster INTEGER,
                    PRIMARY KEY (ieee, endpoint_id, cluster)
                );
                CREATE TABLE IF NOT EXISTS attributes_cache_v13 (
                    ieee TEXT,
                    endpoint_id INTEGER,
                    cluster_type INTEGER,
                    cluster_id INTEGER,
                    attr_id INTEGER,
                    value BLOB,
                    timestamp REAL,
                    PRIMARY KEY (ieee, endpoint_id, cluster_type, cluster_id, attr_id)
                );
                CREATE TABLE IF NOT EXISTS node_descriptors_v13 (
                    ieee TEXT PRIMARY KEY,
                    value BLOB
                );
                CREATE TABLE IF NOT EXISTS network_backups_v13 (
                    id INTEGER PRIMARY KEY,
                    backup_json TEXT
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    async def inject_devices(self, devices: list[PivotDevice]) -> None:
        """Populate ZHA attributes_cache & endpoints so devices are recognized without re-interview."""
        if not devices:
            return
        if not await self.is_available():
            await self._run_io(self._create_minimal_zha_db_sync)

        db = await self._open_aiosqlite()
        try:
            ver = await self._detect_schema_suffix(db)
            now_ts = datetime.now(UTC).timestamp()
            attr_cols = await _table_columns(db, f"attributes_cache_{ver}")
            has_v13_attrs = {"cluster_type", "cluster_id", "attr_id"}.issubset(attr_cols)
            in_cl_cols = await _table_columns(db, f"in_clusters_{ver}")
            out_cl_cols = await _table_columns(db, f"out_clusters_{ver}")
            leg_cl_cols = await _table_columns(db, f"clusters_{ver}")
            has_in_clusters = bool(in_cl_cols)
            has_out_clusters = bool(out_cl_cols)
            has_legacy_clusters = bool(leg_cl_cols)
            in_c_col = "cluster_id" if "cluster_id" in in_cl_cols else "cluster"
            out_c_col = "cluster_id" if "cluster_id" in out_cl_cols else "cluster"
            leg_c_col = "cluster_id" if "cluster_id" in leg_cl_cols else "cluster"

            dev_cols = await _table_columns(db, f"devices_{ver}")
            nwk_col = (
                "nwk"
                if "nwk" in dev_cols
                else ("nwk_address" if "nwk_address" in dev_cols else "nwk")
            )
            has_status = "status" in dev_cols

            for dev in devices:
                if not dev.ieee_address:
                    continue
                nwk_raw = dev.extra_metadata.get("nwk", "fffe")
                nwk_int = (
                    nwk_raw
                    if isinstance(nwk_raw, int)
                    else int(normalize_pan_id(str(nwk_raw)), 16)
                )
                if has_status:
                    await db.execute(
                        f"INSERT OR IGNORE INTO devices_{ver} (ieee, {nwk_col}, status) VALUES (?, ?, ?)",
                        (dev.ieee_address, nwk_int, 2),
                    )
                else:
                    await db.execute(
                        f"INSERT OR IGNORE INTO devices_{ver} (ieee, {nwk_col}) VALUES (?, ?)",
                        (dev.ieee_address, nwk_int),
                    )
                # Populate Basic cluster manufacturer & model
                if has_v13_attrs:
                    ts_col = "timestamp" if "timestamp" in attr_cols else "last_updated"
                    await db.execute(
                        f"INSERT OR REPLACE INTO attributes_cache_{ver} "
                        f"(ieee, endpoint_id, cluster_type, cluster_id, attr_id, value, {ts_col}) "
                        "VALUES (?, 1, 0, 0, 4, ?, ?)",
                        (dev.ieee_address, dev.manufacturer, now_ts),
                    )
                    await db.execute(
                        f"INSERT OR REPLACE INTO attributes_cache_{ver} "
                        f"(ieee, endpoint_id, cluster_type, cluster_id, attr_id, value, {ts_col}) "
                        "VALUES (?, 1, 0, 0, 5, ?, ?)",
                        (dev.ieee_address, dev.model, now_ts),
                    )
                elif {"cluster", "attrid"}.issubset(attr_cols):
                    await db.execute(
                        f"INSERT OR REPLACE INTO attributes_cache_{ver} "
                        "(ieee, endpoint_id, cluster, attrid, value, last_updated) "
                        "VALUES (?, 1, 0, 4, ?, ?)",
                        (dev.ieee_address, dev.manufacturer, now_ts),
                    )
                    await db.execute(
                        f"INSERT OR REPLACE INTO attributes_cache_{ver} "
                        "(ieee, endpoint_id, cluster, attrid, value, last_updated) "
                        "VALUES (?, 1, 0, 5, ?, ?)",
                        (dev.ieee_address, dev.model, now_ts),
                    )

                if dev.quirk_spec and dev.quirk_spec.endpoints:
                    for ep_id, clusters in dev.quirk_spec.endpoints.items():
                        await db.execute(
                            f"INSERT OR IGNORE INTO endpoints_{ver} "
                            "(ieee, endpoint_id, profile_id, device_type, status) "
                            "VALUES (?, ?, 260, 0, 1)",
                            (dev.ieee_address, int(ep_id)),
                        )
                        for cid in clusters.get("in_clusters", []):
                            if has_in_clusters:
                                await db.execute(
                                    f"INSERT OR IGNORE INTO in_clusters_{ver} "
                                    f"(ieee, endpoint_id, {in_c_col}) VALUES (?, ?, ?)",
                                    (dev.ieee_address, int(ep_id), int(cid)),
                                )
                            elif has_legacy_clusters:
                                await db.execute(
                                    f"INSERT OR IGNORE INTO clusters_{ver} "
                                    f"(ieee, endpoint_id, cluster_type, {leg_c_col}) VALUES (?, ?, 0, ?)",
                                    (dev.ieee_address, int(ep_id), int(cid)),
                                )
                        for cid in clusters.get("out_clusters", []):
                            if has_out_clusters:
                                await db.execute(
                                    f"INSERT OR IGNORE INTO out_clusters_{ver} "
                                    f"(ieee, endpoint_id, {out_c_col}) VALUES (?, ?, ?)",
                                    (dev.ieee_address, int(ep_id), int(cid)),
                                )
                            elif has_legacy_clusters:
                                await db.execute(
                                    f"INSERT OR IGNORE INTO clusters_{ver} "
                                    f"(ieee, endpoint_id, cluster_type, {leg_c_col}) VALUES (?, ?, 1, ?)",
                                    (dev.ieee_address, int(ep_id), int(cid)),
                                )
            await db.commit()
        finally:
            await db.close()

    async def update_config_entry_serial_port(self, new_port: str) -> bool:
        """Update ZHA coordinator serial/socket path in `.storage/core.config_entries`."""
        entry = self._get_zha_config_entry()
        if entry is not None and self._hass is not None:
            new_data = dict(entry.data)
            device_cfg = dict(new_data.get("device", {}))
            device_cfg["path"] = new_port
            new_data["device"] = device_cfg
            self._hass.config_entries.async_update_entry(entry, data=new_data)
            return True
        return False


def _find_basic_attr(
    attrs: dict[tuple[int, int, int], Any], attr_id: int
) -> Any | None:
    """Find an attribute on Basic cluster (0x0000) across any endpoint."""
    for (_ep, cluster, aid), value in attrs.items():
        if cluster == 0x0000 and aid == attr_id and value not in (None, ""):
            if isinstance(value, (bytes, bytearray)):
                return value.decode("utf-8", errors="ignore").strip("\x00")
            return value
    return None


async def _table_exists(db: Any, table_name: str) -> bool:
    """Return True if `table_name` exists in SQLite database."""
    async with db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ) as cursor:
        row = await cursor.fetchone()
    return row is not None


async def _table_columns(db: Any, table_name: str) -> set[str]:
    """Return set of column names for `table_name` via PRAGMA table_info."""
    if not await _table_exists(db, table_name):
        return set()
    async with db.execute(f"PRAGMA table_info({table_name})") as cursor:
        rows = await cursor.fetchall()
    return {str(r[1]) for r in rows}
