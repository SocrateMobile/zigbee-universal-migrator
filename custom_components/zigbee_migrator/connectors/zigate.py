"""ZiGate connector (`/config/zigate.json`).

Extracts IEEE addresses, short NWK addresses, endpoints/clusters, and device
names from ZiGate JSON persistence for export to ZHA or Zigbee2MQTT.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..const import STACK_ZIGATE
from ..models import (
    NetworkKey,
    NetworkMetadata,
    PivotDevice,
    PivotNetwork,
    PivotNetworkNode,
    QuirkSpec,
    normalize_hex_key,
    normalize_ieee,
    normalize_pan_id,
)
from .base import BaseRadioConnector, ConnectorError

_LOGGER = logging.getLogger(__name__)


class ZiGateConnector(BaseRadioConnector):
    """Connector for ZiGate (`zigate.json`)."""

    stack_id = STACK_ZIGATE

    def __init__(
        self,
        hass: Any,
        config_dir: Path | None = None,
        json_path: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._json_path = json_path or (self._config_dir / "zigate.json")

    async def is_available(self) -> bool:
        return await self._run_io(self._json_path.exists)

    async def stop_service(self) -> None:
        if self._hass is not None and hasattr(self._hass, "config_entries"):
            for entry in self._hass.config_entries.async_entries("zigate"):
                await self._hass.config_entries.async_unload(entry.entry_id)

    async def start_service(self) -> None:
        if self._hass is not None and hasattr(self._hass, "config_entries"):
            for entry in self._hass.config_entries.async_entries("zigate"):
                await self._hass.config_entries.async_reload(entry.entry_id)

    async def _load_raw(self) -> dict[str, Any]:
        if not await self.is_available():
            raise ConnectorError(f"ZiGate JSON not found at {self._json_path}")
        data = await self._read_json(self._json_path)
        if not isinstance(data, dict):
            raise ConnectorError("Invalid zigate.json structure")
        return data

    async def extract_network(self) -> PivotNetwork:
        raw = await self._load_raw()
        net_info = raw.get("network") or raw.get("coordinator") or {}

        coord_ieee = normalize_ieee(
            net_info.get("ieee") or net_info.get("mac") or "00:15:8d:00:00:00:00:01"
        )
        pan_id = normalize_pan_id(net_info.get("pan_id") or "1a62")
        ext_pan = normalize_ieee(net_info.get("extended_pan_id") or coord_ieee)
        channel = int(net_info.get("channel") or 11)
        nwk_key = normalize_hex_key(
            net_info.get("network_key") or "01030507090b0d0f00020406080a0c0d", 16
        )

        nodes: list[PivotNetworkNode] = []
        for dev_key, dev in _iter_zigate_devices(raw):
            ieee_raw = dev.get("ieee") or dev_key
            try:
                ieee_norm = normalize_ieee(str(ieee_raw))
            except ValueError:
                continue
            nwk_hex = normalize_pan_id(dev.get("addr") or dev.get("nwk") or "0000")
            is_router = str(dev.get("type", "")).lower() == "router" or bool(
                dev.get("receiver_on_when_idle", False)
            )
            nodes.append(
                PivotNetworkNode(
                    ieee_address=ieee_norm,
                    nwk_address=nwk_hex,
                    is_router=is_router,
                    is_coordinator=(nwk_hex == "0000"),
                )
            )

        return PivotNetwork(
            metadata=NetworkMetadata(source_stack=STACK_ZIGATE),
            coordinator_ieee=coord_ieee,
            pan_id=pan_id,
            extended_pan_id=ext_pan,
            channel=channel,
            network_key=NetworkKey(key=nwk_key, frame_counter=0),
            devices_network_table=nodes,
        )

    async def extract_devices(self) -> list[PivotDevice]:
        raw = await self._load_raw()
        devices: list[PivotDevice] = []
        for dev_key, dev in _iter_zigate_devices(raw):
            ieee_raw = dev.get("ieee") or dev_key
            try:
                ieee_norm = normalize_ieee(str(ieee_raw))
            except ValueError:
                continue

            ep_map: dict[int, dict[str, list[int]]] = {}
            for ep_id_str, ep_data in (dev.get("endpoints") or {}).items():
                try:
                    ep_id = int(ep_id_str)
                except ValueError:
                    continue
                in_clusters = [
                    int(c, 16) if isinstance(c, str) else int(c)
                    for c in (ep_data.get("in_clusters") or ep_data.get("clusters") or [])
                ]
                out_clusters = [
                    int(c, 16) if isinstance(c, str) else int(c)
                    for c in (ep_data.get("out_clusters") or [])
                ]
                ep_map[ep_id] = {
                    "in_clusters": in_clusters,
                    "out_clusters": out_clusters,
                }

            manuf = str(dev.get("manufacturer") or "Unknown")
            model = str(dev.get("type") or dev.get("model") or "Unknown")
            name = dev.get("name") or dev.get("friendly_name")

            devices.append(
                PivotDevice(
                    internal_id=str(dev.get("addr") or ieee_norm),
                    ieee_address=ieee_norm,
                    manufacturer=manuf,
                    model=model,
                    original_name=str(name) if name else None,
                    custom_name=str(name) if name else None,
                    source_domain=STACK_ZIGATE,
                    quirk_spec=QuirkSpec(
                        manufacturer=manuf,
                        model=model,
                        ieee_address=ieee_norm,
                        uses_tuya_ef00=any(
                            0xEF00 in ep["in_clusters"] for ep in ep_map.values()
                        ),
                        endpoints=ep_map,
                        source_stack=STACK_ZIGATE,
                    ),
                    extra_metadata={"nwk": dev.get("addr")},
                )
            )
        return devices

    async def inject_network(self, network: PivotNetwork) -> None:
        """Write PivotNetwork into zigate.json structure."""
        payload = {
            "network": {
                "ieee": network.coordinator_ieee,
                "pan_id": network.pan_id,
                "extended_pan_id": network.extended_pan_id,
                "channel": network.channel,
                "network_key": network.network_key.key,
            },
            "devices": {
                n.ieee_address: {"ieee": n.ieee_address, "addr": n.nwk_address}
                for n in network.devices_network_table
                if not n.is_coordinator
            },
        }
        await self._write_json_atomic(self._json_path, payload)

    async def inject_devices(self, devices: list[PivotDevice]) -> None:
        raw = await self._load_raw() if await self.is_available() else {"devices": {}}
        devs = raw.setdefault("devices", {})
        for dev in devices:
            if not dev.ieee_address:
                continue
            devs[dev.ieee_address] = {
                "ieee": dev.ieee_address,
                "addr": dev.extra_metadata.get("nwk", "fffe"),
                "manufacturer": dev.manufacturer,
                "model": dev.model,
                "name": dev.custom_name or dev.original_name or dev.ieee_address,
            }
        await self._write_json_atomic(self._json_path, raw)


def _iter_zigate_devices(raw: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    devs = raw.get("devices")
    if isinstance(devs, dict):
        return [(str(k), v) for k, v in devs.items() if isinstance(v, dict)]
    if isinstance(devs, list):
        return [(str(d.get("ieee", i)), d) for i, d in enumerate(devs) if isinstance(d, dict)]
    return []
