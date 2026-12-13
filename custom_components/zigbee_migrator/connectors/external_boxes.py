"""External home automation box importers.

Supports ZIP/JSON exports from:
- Jeedom (official `zigbee` plugin based on zigpy & `z2m` / JeeZigbee)
- Domoticz (`Zigbee4Domoticz`)
- ioBroker (`ioBroker.zigbee` / zigbee-herdsman)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
import zipfile

from ..const import (
    STACK_DOMOTICZ,
    STACK_IOBROKER,
    STACK_JEEDOM_Z2M,
    STACK_JEEDOM_ZIGBEE,
)
from ..models import (
    MigrationBundle,
    NetworkKey,
    NetworkMetadata,
    PivotDevice,
    PivotNetwork,
    PivotNetworkNode,
    normalize_hex_key,
    normalize_ieee,
    normalize_pan_id,
)
from .base import BaseHubConnector, ConnectorError
from .z2m import Z2MConnector
from .zha import ZHAConnector

_LOGGER = logging.getLogger(__name__)


class ExternalBoxImporter(BaseHubConnector):
    """Imports Zigbee network + devices from Jeedom, Domoticz, or ioBroker exports."""

    stack_id = "external_box"

    def __init__(
        self,
        hass: Any,
        source_box: str,
        archive_path: Path,
        config_dir: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._source_box = source_box
        self._archive_path = archive_path

    async def extract_bundle(self) -> MigrationBundle:
        """Extract both PivotNetwork and PivotDevice list from an external archive."""
        if not await self._run_io(self._archive_path.exists):
            raise ConnectorError(f"Archive/file not found: {self._archive_path}")

        if self._archive_path.suffix.lower() == ".zip":
            return await self._extract_from_zip()
        return await self._extract_from_single_file(self._archive_path)

    async def extract_devices(self) -> list[PivotDevice]:
        bundle = await self.extract_bundle()
        return bundle.devices

    async def _extract_from_zip(self) -> MigrationBundle:
        def _unpack() -> Path:
            tmp_dir = Path(tempfile.mkdtemp(prefix="zbmig_ext_"))
            with zipfile.ZipFile(self._archive_path, "r") as zf:
                for member in zf.infolist():
                    # Guard against zip-slip path traversal
                    target = (tmp_dir / member.filename).resolve()
                    if not str(target).startswith(str(tmp_dir.resolve())):
                        continue
                    zf.extract(member, tmp_dir)
            return tmp_dir

        tmp_dir = await self._run_io(_unpack)

        if self._source_box == STACK_JEEDOM_Z2M:
            # Jeedom JeeZigbee embeds zigbee2mqtt data directory
            z2m_root = await self._run_io(
                self._find_parent_of, tmp_dir, "coordinator_backup.json"
            )
            if z2m_root is None:
                raise ConnectorError(
                    "No coordinator_backup.json found in Jeedom JeeZigbee archive"
                )
            z2m = Z2MConnector(self._hass, z2m_dir=z2m_root)
            return MigrationBundle(
                network=await z2m.extract_network(),
                devices=await z2m.extract_devices(),
                source_host=STACK_JEEDOM_Z2M,
            )

        if self._source_box == STACK_JEEDOM_ZIGBEE:
            zigbee_db = await self._run_io(self._find_file, tmp_dir, "zigbee.db")
            if zigbee_db is None:
                # Try any .db file inside Jeedom zigbee plugin backup
                zigbee_db = await self._run_io(self._find_file_ext, tmp_dir, ".db")
            if zigbee_db is None:
                raise ConnectorError("No zigbee.db found in Jeedom Zigbee archive")
            zha = ZHAConnector(self._hass, db_path=zigbee_db)
            return MigrationBundle(
                network=await zha.extract_network(),
                devices=await zha.extract_devices(),
                source_host=STACK_JEEDOM_ZIGBEE,
            )

        if self._source_box == STACK_DOMOTICZ:
            json_file = await self._run_io(self._find_file_ext, tmp_dir, ".json")
            if json_file is not None:
                return await self._parse_domoticz_json(json_file)
            db_file = await self._run_io(self._find_file_ext, tmp_dir, ".db")
            if db_file is not None:
                return await self._parse_domoticz_sqlite(db_file)
            raise ConnectorError("No Zigbee4Domoticz JSON or SQLite file found in archive")

        if self._source_box == STACK_IOBROKER:
            z2m_root = await self._run_io(
                self._find_parent_of, tmp_dir, "shepherd.db"
            ) or await self._run_io(self._find_parent_of, tmp_dir, "database.db")
            if z2m_root is not None:
                return await self._parse_iobroker_dir(z2m_root)
            json_file = await self._run_io(self._find_file_ext, tmp_dir, ".json")
            if json_file is not None:
                return await self._parse_iobroker_json(json_file)
            raise ConnectorError("No ioBroker.zigbee backup data found in archive")

        raise ConnectorError(f"Unsupported external box type: {self._source_box}")

    async def _extract_from_single_file(self, path: Path) -> MigrationBundle:
        if self._source_box == STACK_DOMOTICZ:
            if path.suffix.lower() == ".json":
                return await self._parse_domoticz_json(path)
            return await self._parse_domoticz_sqlite(path)
        if self._source_box == STACK_IOBROKER:
            return await self._parse_iobroker_json(path)
        if self._source_box == STACK_JEEDOM_ZIGBEE:
            zha = ZHAConnector(self._hass, db_path=path)
            return MigrationBundle(
                network=await zha.extract_network(),
                devices=await zha.extract_devices(),
                source_host=STACK_JEEDOM_ZIGBEE,
            )
        raise ConnectorError(
            f"Unsupported single-file import for {self._source_box}: {path.name}"
        )

    async def _parse_domoticz_json(self, path: Path) -> MigrationBundle:
        data = await self._read_json(path)
        net_raw = data.get("network") or data.get("coordinator") or {}
        network = None
        if net_raw.get("network_key") or net_raw.get("NetworkKey"):
            coord_ieee = normalize_ieee(
                net_raw.get("coordinator_ieee") or net_raw.get("IEEE") or "00:15:8d:00:00:00:00:01"
            )
            network = PivotNetwork(
                metadata=NetworkMetadata(source_stack=STACK_DOMOTICZ),
                coordinator_ieee=coord_ieee,
                pan_id=normalize_pan_id(net_raw.get("pan_id") or net_raw.get("PanId") or "1a62"),
                extended_pan_id=normalize_ieee(
                    net_raw.get("extended_pan_id") or net_raw.get("ExtPanId") or coord_ieee
                ),
                channel=int(net_raw.get("channel") or net_raw.get("Channel") or 11),
                network_key=NetworkKey(
                    key=normalize_hex_key(
                        net_raw.get("network_key") or net_raw.get("NetworkKey"), 16
                    ),
                    frame_counter=int(net_raw.get("frame_counter") or 0),
                ),
            )

        devices: list[PivotDevice] = []
        raw_devs = data.get("devices") or data.get("Devices") or {}
        items = raw_devs.items() if isinstance(raw_devs, dict) else enumerate(raw_devs)
        for key, dev in items:
            if not isinstance(dev, dict):
                continue
            ieee_raw = dev.get("IEEE") or dev.get("ieee") or str(key)
            try:
                ieee_norm = normalize_ieee(str(ieee_raw))
            except ValueError:
                continue
            devices.append(
                PivotDevice(
                    internal_id=str(dev.get("NWK") or ieee_norm),
                    ieee_address=ieee_norm,
                    manufacturer=str(dev.get("Manufacturer") or dev.get("manufacturer") or "Unknown"),
                    model=str(dev.get("Model") or dev.get("model") or "Unknown"),
                    original_name=dev.get("Name") or dev.get("ZDeviceName"),
                    custom_name=dev.get("Name") or dev.get("ZDeviceName"),
                    source_domain=STACK_DOMOTICZ,
                    extra_metadata={"nwk": dev.get("NWK")},
                )
            )
        return MigrationBundle(network=network, devices=devices, source_host=STACK_DOMOTICZ)

    async def _parse_domoticz_sqlite(self, db_path: Path) -> MigrationBundle:
        def _read_db() -> list[PivotDevice]:
            conn = sqlite3.connect(str(db_path))
            try:
                cur = conn.execute(
                    "SELECT Name, DeviceID, Unit FROM DeviceStatus WHERE Used = 1"
                )
                devs: list[PivotDevice] = []
                for name, dev_id, unit in cur.fetchall():
                    try:
                        ieee_norm = normalize_ieee(str(dev_id))
                    except ValueError:
                        continue
                    devs.append(
                        PivotDevice(
                            internal_id=f"{dev_id}_{unit}",
                            ieee_address=ieee_norm,
                            manufacturer="Unknown",
                            model="Unknown",
                            original_name=str(name),
                            custom_name=str(name),
                            source_domain=STACK_DOMOTICZ,
                        )
                    )
                return devs
            finally:
                conn.close()

        devices = await self._run_io(_read_db)
        return MigrationBundle(network=None, devices=devices, source_host=STACK_DOMOTICZ)

    async def _parse_iobroker_dir(self, root: Path) -> MigrationBundle:
        shepherd_db = root / "shepherd.db"
        if shepherd_db.exists() and not (root / "database.db").exists():
            # ioBroker stores zigbee-herdsman DB as shepherd.db
            z2m = Z2MConnector(self._hass, z2m_dir=root)
            z2m._db_path = shepherd_db  # noqa: SLF001
        else:
            z2m = Z2MConnector(self._hass, z2m_dir=root)

        network = None
        if (root / "coordinator_backup.json").exists():
            network = await z2m.extract_network()
        devices = await z2m.extract_devices()

        # Enrich friendly names from ioBroker objects JSON if present
        nv_backup = root / "nvbackup.json"
        if nv_backup.exists() and network is None:
            nv_data = await self._read_json(nv_backup)
            if isinstance(nv_data, dict) and nv_data.get("network_key"):
                network = PivotNetwork.from_open_zigbee_backup(
                    nv_data, source_stack=STACK_IOBROKER
                )

        return MigrationBundle(network=network, devices=devices, source_host=STACK_IOBROKER)

    async def _parse_iobroker_json(self, path: Path) -> MigrationBundle:
        data = await self._read_json(path)
        if "coordinator_ieee" in data and "network_key" in data:
            network = PivotNetwork.from_open_zigbee_backup(
                data, source_stack=STACK_IOBROKER
            )
            nodes = [
                PivotDevice(
                    internal_id=n.ieee_address,
                    ieee_address=n.ieee_address,
                    manufacturer=n.manufacturer_name or "Unknown",
                    model=n.model_id or "Unknown",
                    source_domain=STACK_IOBROKER,
                )
                for n in network.devices_network_table
                if not n.is_coordinator
            ]
            return MigrationBundle(network=network, devices=nodes, source_host=STACK_IOBROKER)

        # Generic ioBroker object tree export
        devices: list[PivotDevice] = []
        for obj_id, obj in data.items() if isinstance(data, dict) else []:
            if not isinstance(obj, dict) or obj.get("type") != "device":
                continue
            common = obj.get("common") or {}
            native = obj.get("native") or {}
            ieee_raw = native.get("ieee") or str(obj_id).split(".")[-1]
            try:
                ieee_norm = normalize_ieee(str(ieee_raw))
            except ValueError:
                continue
            devices.append(
                PivotDevice(
                    internal_id=str(obj_id),
                    ieee_address=ieee_norm,
                    manufacturer=str(native.get("manufacturer") or "Unknown"),
                    model=str(native.get("model") or common.get("type") or "Unknown"),
                    original_name=common.get("name"),
                    custom_name=common.get("name"),
                    source_domain=STACK_IOBROKER,
                )
            )
        return MigrationBundle(network=None, devices=devices, source_host=STACK_IOBROKER)

    @staticmethod
    def _find_parent_of(root: Path, filename: str) -> Path | None:
        for p in root.rglob(filename):
            return p.parent
        return None

    @staticmethod
    def _find_file(root: Path, filename: str) -> Path | None:
        for p in root.rglob(filename):
            return p
        return None

    @staticmethod
    def _find_file_ext(root: Path, ext: str) -> Path | None:
        for p in root.rglob(f"*{ext}"):
            if p.is_file():
                return p
        return None
