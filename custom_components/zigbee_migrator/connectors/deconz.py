"""deCONZ / Dresden Elektronik connector.

Handles stopping/starting the deCONZ add-on/integration and bidirectional
SQLite conversion between `zll.db` and PivotNetwork / PivotDevice.
"""

from __future__ import annotations

import logging
from pathlib import Path
import sqlite3
from typing import Any

from ..const import DECONZ_ADDON_SLUG, STACK_DECONZ
from ..models import (
    NetworkKey,
    NetworkMetadata,
    PivotDevice,
    PivotNetwork,
    PivotNetworkNode,
    TrustCenterLinkKey,
    normalize_hex_key,
    normalize_ieee,
    normalize_pan_id,
)
from .base import BaseRadioConnector, ConnectorError

_LOGGER = logging.getLogger(__name__)


class DeconzConnector(BaseRadioConnector):
    """Connector for Dresden Elektronik deCONZ (`zll.db`)."""

    stack_id = STACK_DECONZ

    def __init__(
        self,
        hass: Any,
        config_dir: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._db_path = db_path or self._locate_zll_db()

    def _locate_zll_db(self) -> Path:
        candidates = [
            self._config_dir / "deconz" / "zll.db",
            self._config_dir / ".local" / "share" / "dresden-elektronik" / "deCONZ" / "zll.db",
            self._config_dir / "zll.db",
        ]
        for cand in candidates:
            if cand.exists():
                return cand
        return candidates[0]

    @property
    def db_path(self) -> Path:
        return self._db_path

    async def is_available(self) -> bool:
        return await self._run_io(self._db_path.exists)

    async def stop_service(self) -> None:
        status, _body = await self._call_supervisor(
            "POST", f"/addons/{DECONZ_ADDON_SLUG}/stop"
        )
        if status in (200, 202):
            _LOGGER.info("Stopped deCONZ Supervisor add-on")
        if self._hass is not None and hasattr(self._hass, "config_entries"):
            for entry in self._hass.config_entries.async_entries("deconz"):
                await self._hass.config_entries.async_unload(entry.entry_id)

    async def start_service(self) -> None:
        status, _body = await self._call_supervisor(
            "POST", f"/addons/{DECONZ_ADDON_SLUG}/start"
        )
        if status in (200, 202):
            _LOGGER.info("Started deCONZ Supervisor add-on")
        if self._hass is not None and hasattr(self._hass, "config_entries"):
            for entry in self._hass.config_entries.async_entries("deconz"):
                await self._hass.config_entries.async_reload(entry.entry_id)

    async def _open_aiosqlite(self) -> Any:
        try:
            import aiosqlite
        except ImportError as err:
            raise ConnectorError("aiosqlite is required for deCONZ zll.db access") from err
        return await aiosqlite.connect(str(self._db_path))

    async def extract_network(self) -> PivotNetwork:
        """Extract Zigbee network parameters and nodes from deCONZ `zll.db`."""
        if not await self.is_available():
            raise ConnectorError(f"deCONZ zll.db not found at {self._db_path}")

        db = await self._open_aiosqlite()
        try:
            cfg: dict[str, str] = {}
            async with db.execute("SELECT key, value FROM config") as cursor:
                async for key, val in cursor:
                    cfg[str(key).lower()] = str(val)

            coord_ieee = normalize_ieee(cfg.get("mac") or "00:21:2e:ff:ff:00:00:01")
            pan_id = normalize_pan_id(cfg.get("panid") or "1a62")
            ext_pan_id = normalize_ieee(cfg.get("extpanid") or coord_ieee)
            channel = int(cfg.get("channel") or cfg.get("currentchannel") or 15)
            nwk_key_hex = normalize_hex_key(
                cfg.get("networkkey") or "01030507090b0d0f00020406080a0c0d", 16
            )
            frame_counter = int(cfg.get("framecounter") or 0)
            tc_link_key_hex = cfg.get("tclinkkey") or "5a6967426565416c6c69616e63653039"

            nodes: list[PivotNetworkNode] = []
            async with db.execute(
                "SELECT id, mac, nwk, state, name FROM nodes"
            ) as cursor:
                async for _nid, mac, nwk, state, _name in cursor:
                    if not mac:
                        continue
                    try:
                        ieee_norm = normalize_ieee(str(mac))
                    except ValueError:
                        continue
                    nwk_hex = normalize_pan_id(nwk if nwk is not None else 0)
                    is_coord = nwk_hex == "0000" or ieee_norm == coord_ieee
                    is_router = not is_coord and (
                        "router" in str(state).lower() or str(state) == "1"
                    )
                    nodes.append(
                        PivotNetworkNode(
                            ieee_address=ieee_norm,
                            nwk_address=nwk_hex,
                            is_router=is_router,
                            is_coordinator=is_coord,
                        )
                    )

            return PivotNetwork(
                metadata=NetworkMetadata(source_stack=STACK_DECONZ),
                coordinator_ieee=coord_ieee,
                pan_id=pan_id,
                extended_pan_id=ext_pan_id,
                channel=channel,
                network_key=NetworkKey(
                    key=nwk_key_hex,
                    sequence_number=int(cfg.get("keyseqnum") or 0),
                    frame_counter=frame_counter,
                ),
                tc_link_key=TrustCenterLinkKey(
                    key=normalize_hex_key(tc_link_key_hex, 16),
                    partner_ieee=coord_ieee,
                ),
                devices_network_table=nodes,
            )
        finally:
            await db.close()

    async def extract_devices(self) -> list[PivotDevice]:
        """Extract paired devices, names, and basic cluster metadata from `zll.db`."""
        if not await self.is_available():
            raise ConnectorError(f"deCONZ zll.db not found at {self._db_path}")

        db = await self._open_aiosqlite()
        try:
            devices: list[PivotDevice] = []
            async with db.execute(
                "SELECT id, mac, nwk, manufacturername, modelid, swversion, name "
                "FROM nodes"
            ) as cursor:
                async for nid, mac, nwk, manuf, model, sw_ver, name in cursor:
                    if not mac:
                        continue
                    try:
                        ieee_norm = normalize_ieee(str(mac))
                    except ValueError:
                        continue
                    nwk_hex = normalize_pan_id(nwk if nwk is not None else 0)
                    if nwk_hex == "0000":
                        continue

                    devices.append(
                        PivotDevice(
                            internal_id=str(nid),
                            ieee_address=ieee_norm,
                            manufacturer=str(manuf or "Unknown"),
                            model=str(model or "Unknown"),
                            sw_version=str(sw_ver) if sw_ver else None,
                            original_name=str(name) if name else None,
                            custom_name=str(name) if name else None,
                            source_domain=STACK_DECONZ,
                            extra_metadata={"nwk": nwk_hex},
                        )
                    )
            return devices
        finally:
            await db.close()

    def _create_minimal_zll_db_sync(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS config (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                CREATE TABLE IF NOT EXISTS nodes (
                    id INTEGER PRIMARY KEY,
                    mac TEXT UNIQUE,
                    nwk INTEGER,
                    state TEXT,
                    manufacturername TEXT,
                    modelid TEXT,
                    swversion TEXT,
                    name TEXT
                );
                CREATE TABLE IF NOT EXISTS groups (
                    id INTEGER PRIMARY KEY,
                    gid TEXT,
                    name TEXT
                );
                CREATE TABLE IF NOT EXISTS scenes (
                    id INTEGER PRIMARY KEY,
                    gid TEXT,
                    sid INTEGER,
                    name TEXT
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    async def inject_network(self, network: PivotNetwork) -> None:
        """Write network parameters and node table into deCONZ `zll.db`."""
        if not await self.is_available():
            await self._run_io(self._create_minimal_zll_db_sync)

        db = await self._open_aiosqlite()
        try:
            cfg_items = {
                "mac": network.coordinator_ieee,
                "panid": f"0x{network.pan_id}",
                "extpanid": network.extended_pan_id,
                "channel": str(network.channel),
                "currentchannel": str(network.channel),
                "networkkey": network.network_key.key,
                "keyseqnum": str(network.network_key.sequence_number),
                "framecounter": str(network.network_key.frame_counter),
            }
            if network.tc_link_key:
                cfg_items["tclinkkey"] = network.tc_link_key.key

            for k, v in cfg_items.items():
                await db.execute(
                    "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
                    (k, v),
                )

            for node in network.devices_network_table:
                nwk_int = int(node.nwk_address, 16)
                state = "coordinator" if node.is_coordinator else ("router" if node.is_router else "enddevice")
                await db.execute(
                    "INSERT OR REPLACE INTO nodes (mac, nwk, state, manufacturername, modelid) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        node.ieee_address,
                        nwk_int,
                        state,
                        node.manufacturer_name or "",
                        node.model_id or "",
                    ),
                )
            await db.commit()
        finally:
            await db.close()

    async def inject_devices(self, devices: list[PivotDevice]) -> None:
        """Update device names and metadata in deCONZ `zll.db`."""
        if not devices:
            return
        if not await self.is_available():
            await self._run_io(self._create_minimal_zll_db_sync)

        db = await self._open_aiosqlite()
        try:
            for dev in devices:
                if not dev.ieee_address:
                    continue
                nwk_raw = dev.extra_metadata.get("nwk", "fffe")
                nwk_int = (
                    nwk_raw
                    if isinstance(nwk_raw, int)
                    else int(normalize_pan_id(str(nwk_raw)), 16)
                )
                await db.execute(
                    "INSERT OR REPLACE INTO nodes (mac, nwk, manufacturername, modelid, swversion, name) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        dev.ieee_address,
                        nwk_int,
                        dev.manufacturer,
                        dev.model,
                        dev.sw_version or "",
                        dev.custom_name or dev.original_name or dev.ieee_address,
                    ),
                )
            await db.commit()
        finally:
            await db.close()
