"""Pivot data models for Zigbee Universal Migrator.

All dataclasses implement `to_dict()` and `from_dict()` and serve as the
universal intermediate format across ZHA, Zigbee2MQTT, deCONZ, ZiGate,
external boxes, and proprietary hubs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import re
from typing import Any

from .const import (
    FRAME_COUNTER_SAFETY_MARGIN,
    OPEN_ZIGBEE_BACKUP_FORMAT,
    OPEN_ZIGBEE_BACKUP_VERSION,
)

_HEX_CLEAN_RE = re.compile(r"[^0-9a-fA-F]")


def normalize_ieee(ieee: str) -> str:
    """Normalize a 64-bit IEEE MAC address to lowercase colon-separated format.

    Example: ``00124B0018ED3A12`` or ``0x00124b0018ed3a12`` -> ``00:12:4b:00:18:ed:3a:12``.
    """
    cleaned = ieee.strip().lower()
    if cleaned.startswith("0x"):
        cleaned = cleaned[2:]
    hex_digits = _HEX_CLEAN_RE.sub("", cleaned)
    if len(hex_digits) != 16:
        raise ValueError(f"Invalid IEEE address (expected 16 hex chars): {ieee!r}")
    return ":".join(hex_digits[i : i + 2] for i in range(0, 16, 2))


def ieee_to_hex_compact(ieee: str) -> str:
    """Convert a normalized IEEE address to compact ``0x...`` 16-char hex."""
    return "0x" + normalize_ieee(ieee).replace(":", "")


def normalize_hex_key(key: str, expected_bytes: int = 16) -> str:
    """Normalize a hex key (network key / link key) to lowercase contiguous hex."""
    cleaned = key.strip().lower()
    if cleaned.startswith("0x"):
        cleaned = cleaned[2:]
    hex_digits = _HEX_CLEAN_RE.sub("", cleaned)
    if len(hex_digits) != expected_bytes * 2:
        raise ValueError(
            f"Invalid key length (expected {expected_bytes * 2} hex chars, got {len(hex_digits)})"
        )
    return hex_digits


def normalize_pan_id(pan_id: str | int) -> str:
    """Normalize a 16-bit PAN ID to 4-char lowercase hex (without 0x)."""
    if isinstance(pan_id, int):
        return f"{pan_id & 0xFFFF:04x}"
    cleaned = str(pan_id).strip().lower()
    if cleaned.startswith("0x"):
        cleaned = cleaned[2:]
    val = int(cleaned, 16)
    return f"{val & 0xFFFF:04x}"


@dataclass(slots=True)
class NetworkKey:
    """Zigbee network security key and frame counter."""

    key: str
    sequence_number: int = 0
    frame_counter: int = 0

    def with_safety_margin(self, margin: int = FRAME_COUNTER_SAFETY_MARGIN) -> NetworkKey:
        """Return a copy with the anti-replay frame counter bumped by `margin`."""
        return NetworkKey(
            key=normalize_hex_key(self.key, 16),
            sequence_number=self.sequence_number,
            frame_counter=max(0, self.frame_counter) + max(0, margin),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": normalize_hex_key(self.key, 16),
            "sequence_number": self.sequence_number,
            "frame_counter": self.frame_counter,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NetworkKey:
        raw_key = data["key"]
        if isinstance(raw_key, (bytes, bytearray, list)):
            key_hex = bytes(raw_key).hex()
        else:
            key_hex = str(raw_key)
        return cls(
            key=normalize_hex_key(key_hex, 16),
            sequence_number=int(data.get("sequence_number", data.get("seq", 0))),
            frame_counter=int(data.get("frame_counter", data.get("tx_counter", 0))),
        )


@dataclass(slots=True)
class TrustCenterLinkKey:
    """Trust Center link key entry."""

    key: str
    partner_ieee: str
    tx_counter: int = 0
    rx_counter: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": normalize_hex_key(self.key, 16),
            "partner_ieee": normalize_ieee(self.partner_ieee),
            "tx_counter": self.tx_counter,
            "rx_counter": self.rx_counter,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrustCenterLinkKey:
        return cls(
            key=normalize_hex_key(str(data["key"]), 16),
            partner_ieee=normalize_ieee(str(data["partner_ieee"])),
            tx_counter=int(data.get("tx_counter", 0)),
            rx_counter=int(data.get("rx_counter", 0)),
        )


@dataclass(slots=True)
class PivotNetworkNode:
    """Radio-level node entry in the Zigbee network table."""

    ieee_address: str
    nwk_address: str
    node_descriptor: str | None = None
    link_key: str | None = None
    is_router: bool = False
    is_coordinator: bool = False
    endpoints: list[dict[str, Any]] = field(default_factory=list)
    manufacturer_code: int | None = None
    manufacturer_name: str | None = None
    model_id: str | None = None
    power_source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ieee_address": normalize_ieee(self.ieee_address),
            "nwk_address": normalize_pan_id(self.nwk_address),
            "is_router": self.is_router,
            "is_coordinator": self.is_coordinator,
        }
        if self.node_descriptor is not None:
            result["node_descriptor"] = self.node_descriptor
        if self.link_key is not None:
            result["link_key"] = normalize_hex_key(self.link_key, 16)
        if self.endpoints:
            result["endpoints"] = self.endpoints
        if self.manufacturer_code is not None:
            result["manufacturer_code"] = self.manufacturer_code
        if self.manufacturer_name is not None:
            result["manufacturer_name"] = self.manufacturer_name
        if self.model_id is not None:
            result["model_id"] = self.model_id
        if self.power_source is not None:
            result["power_source"] = self.power_source
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PivotNetworkNode:
        nwk_raw = data.get("nwk_address") or data.get("nwk") or "0000"
        return cls(
            ieee_address=normalize_ieee(str(data["ieee_address"])),
            nwk_address=normalize_pan_id(nwk_raw),
            node_descriptor=data.get("node_descriptor"),
            link_key=(
                normalize_hex_key(str(data["link_key"]), 16)
                if data.get("link_key")
                else None
            ),
            is_router=bool(data.get("is_router", False)),
            is_coordinator=bool(data.get("is_coordinator", False)),
            endpoints=list(data.get("endpoints", [])),
            manufacturer_code=data.get("manufacturer_code"),
            manufacturer_name=data.get("manufacturer_name"),
            model_id=data.get("model_id"),
            power_source=data.get("power_source"),
        )


@dataclass(slots=True)
class NetworkMetadata:
    """Metadata block for PivotNetwork."""

    source_stack: str
    format: str = OPEN_ZIGBEE_BACKUP_FORMAT
    version: int = OPEN_ZIGBEE_BACKUP_VERSION
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    internal: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "version": self.version,
            "source_stack": self.source_stack,
            "timestamp": self.timestamp,
            "internal": self.internal,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NetworkMetadata:
        return cls(
            format=str(data.get("format", OPEN_ZIGBEE_BACKUP_FORMAT)),
            version=int(data.get("version", OPEN_ZIGBEE_BACKUP_VERSION)),
            source_stack=str(data.get("source_stack", "unknown")),
            timestamp=str(data.get("timestamp", datetime.now(UTC).isoformat())),
            internal=dict(data.get("internal", {})),
        )


@dataclass(slots=True)
class PivotNetwork:
    """Universal Zigbee network backup model (Open ZigBee Backup v1 compatible)."""

    metadata: NetworkMetadata
    coordinator_ieee: str
    pan_id: str
    extended_pan_id: str
    channel: int
    network_key: NetworkKey
    tc_link_key: TrustCenterLinkKey | None = None
    devices_network_table: list[PivotNetworkNode] = field(default_factory=list)
    nwk_update_id: int = 0
    security_level: int = 5

    def __post_init__(self) -> None:
        self.coordinator_ieee = normalize_ieee(self.coordinator_ieee)
        self.pan_id = normalize_pan_id(self.pan_id)
        self.extended_pan_id = normalize_ieee(self.extended_pan_id)
        if not 11 <= self.channel <= 26:
            raise ValueError(f"Zigbee channel must be 11..26, got {self.channel}")

    def bump_frame_counters(self, margin: int = FRAME_COUNTER_SAFETY_MARGIN) -> PivotNetwork:
        """Return a new PivotNetwork with frame_counter bumped by `margin`."""
        new_tc = None
        if self.tc_link_key is not None:
            new_tc = TrustCenterLinkKey(
                key=self.tc_link_key.key,
                partner_ieee=self.tc_link_key.partner_ieee,
                tx_counter=self.tc_link_key.tx_counter + margin,
                rx_counter=self.tc_link_key.rx_counter,
            )
        return PivotNetwork(
            metadata=self.metadata,
            coordinator_ieee=self.coordinator_ieee,
            pan_id=self.pan_id,
            extended_pan_id=self.extended_pan_id,
            channel=self.channel,
            network_key=self.network_key.with_safety_margin(margin),
            tc_link_key=new_tc,
            devices_network_table=list(self.devices_network_table),
            nwk_update_id=self.nwk_update_id,
            security_level=self.security_level,
        )

    def to_open_zigbee_backup(self) -> dict[str, Any]:
        """Serialize to official Open ZigBee Coordinator Backup Format v1 JSON."""
        devices_list = []
        for node in self.devices_network_table:
            if node.is_coordinator:
                continue
            entry: dict[str, Any] = {
                "nwk_address": node.nwk_address,
                "ieee_address": node.ieee_address.replace(":", ""),
                "is_child": not node.is_router,
            }
            if node.link_key:
                entry["link_key"] = {
                    "key": node.link_key,
                    "rx_counter": 0,
                    "tx_counter": 0,
                }
            devices_list.append(entry)

        backup: dict[str, Any] = {
            "metadata": {
                "format": self.metadata.format,
                "version": self.metadata.version,
                "source": self.metadata.source_stack,
                "internal": {
                    "creation_time": self.metadata.timestamp,
                    **self.metadata.internal,
                },
            },
            "coordinator_ieee": self.coordinator_ieee.replace(":", ""),
            "pan_id": self.pan_id,
            "extended_pan_id": self.extended_pan_id.replace(":", ""),
            "nwk_update_id": self.nwk_update_id,
            "security_level": self.security_level,
            "channel": self.channel,
            "channel_mask": [self.channel],
            "network_key": self.network_key.to_dict(),
            "devices": devices_list,
        }
        if self.tc_link_key is not None:
            backup["trust_center_link_key"] = {
                "key": self.tc_link_key.key,
                "partner_ieee": self.tc_link_key.partner_ieee.replace(":", ""),
                "tx_counter": self.tc_link_key.tx_counter,
                "rx_counter": self.tc_link_key.rx_counter,
            }
        return backup

    @classmethod
    def from_open_zigbee_backup(
        cls, data: dict[str, Any], source_stack: str = "open_backup"
    ) -> PivotNetwork:
        """Parse Open ZigBee Coordinator Backup v1 OR zigpy NetworkBackup.as_dict()."""
        if "network_info" in data and "node_info" in data:
            net_info = data["network_info"]
            node_info = data["node_info"]
            coord_ieee = normalize_ieee(str(node_info["ieee"]))
            pan_id = normalize_pan_id(net_info["pan_id"])
            ext_pan_id = normalize_ieee(str(net_info["extended_pan_id"]))
            channel = int(net_info["channel"])
            nwk_key = NetworkKey.from_dict(net_info["network_key"])
            nwk_update_id = int(net_info.get("nwk_update_id", 0))
            security_level = int(net_info.get("security_level", 5))

            tc_raw = net_info.get("tc_link_key")
            tc_key = (
                TrustCenterLinkKey(
                    key=normalize_hex_key(
                        bytes(tc_raw["key"]).hex()
                        if isinstance(tc_raw["key"], (bytes, bytearray, list))
                        else str(tc_raw["key"]),
                        16,
                    ),
                    partner_ieee=normalize_ieee(
                        str(tc_raw.get("partner_ieee", coord_ieee))
                    ),
                    tx_counter=int(tc_raw.get("tx_counter", 0)),
                    rx_counter=int(tc_raw.get("rx_counter", 0)),
                )
                if tc_raw
                else None
            )
            nodes: list[PivotNetworkNode] = []
            for entry in net_info.get("key_table", []):
                partner = entry.get("partner_ieee")
                if not partner:
                    continue
                lk_val = entry.get("key")
                lk_hex = (
                    bytes(lk_val).hex()
                    if isinstance(lk_val, (bytes, bytearray, list))
                    else (str(lk_val) if lk_val else None)
                )
                nodes.append(
                    PivotNetworkNode(
                        ieee_address=normalize_ieee(str(partner)),
                        nwk_address="fffe",
                        link_key=normalize_hex_key(lk_hex, 16) if lk_hex else None,
                    )
                )
            metadata = NetworkMetadata(
                source_stack=source_stack,
                timestamp=str(data.get("backup_time", datetime.now(UTC).isoformat())),
            )
            return cls(
                metadata=metadata,
                coordinator_ieee=coord_ieee,
                pan_id=pan_id,
                extended_pan_id=ext_pan_id,
                channel=channel,
                network_key=nwk_key,
                tc_link_key=tc_key,
                devices_network_table=nodes,
                nwk_update_id=nwk_update_id,
                security_level=security_level,
            )

        meta_raw = data.get("metadata", {})
        metadata = NetworkMetadata(
            format=str(meta_raw.get("format", OPEN_ZIGBEE_BACKUP_FORMAT)),
            version=int(meta_raw.get("version", OPEN_ZIGBEE_BACKUP_VERSION)),
            source_stack=str(meta_raw.get("source", source_stack)),
            timestamp=str(
                meta_raw.get("internal", {}).get(
                    "creation_time", datetime.now(UTC).isoformat()
                )
            ),
            internal=dict(meta_raw.get("internal", {})),
        )
        tc_raw = data.get("trust_center_link_key")
        tc_key = (
            TrustCenterLinkKey(
                key=normalize_hex_key(tc_raw["key"], 16),
                partner_ieee=normalize_ieee(
                    tc_raw.get("partner_ieee", data["coordinator_ieee"])
                ),
                tx_counter=int(tc_raw.get("tx_counter", 0)),
                rx_counter=int(tc_raw.get("rx_counter", 0)),
            )
            if tc_raw
            else None
        )
        nodes = []
        for dev in data.get("devices", []):
            lk_raw = dev.get("link_key")
            lk_str = lk_raw.get("key") if isinstance(lk_raw, dict) else lk_raw
            nodes.append(
                PivotNetworkNode(
                    ieee_address=normalize_ieee(str(dev["ieee_address"])),
                    nwk_address=normalize_pan_id(dev.get("nwk_address", "0000")),
                    link_key=normalize_hex_key(lk_str, 16) if lk_str else None,
                    is_router=not bool(dev.get("is_child", True)),
                )
            )
        return cls(
            metadata=metadata,
            coordinator_ieee=normalize_ieee(str(data["coordinator_ieee"])),
            pan_id=normalize_pan_id(data["pan_id"]),
            extended_pan_id=normalize_ieee(str(data["extended_pan_id"])),
            channel=int(data["channel"]),
            network_key=NetworkKey.from_dict(data["network_key"]),
            tc_link_key=tc_key,
            devices_network_table=nodes,
            nwk_update_id=int(data.get("nwk_update_id", 0)),
            security_level=int(data.get("security_level", 5)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "metadata": self.metadata.to_dict(),
            "coordinator_ieee": self.coordinator_ieee,
            "pan_id": self.pan_id,
            "extended_pan_id": self.extended_pan_id,
            "channel": self.channel,
            "nwk_update_id": self.nwk_update_id,
            "security_level": self.security_level,
            "network_key": self.network_key.to_dict(),
            "tc_link_key": self.tc_link_key.to_dict() if self.tc_link_key else None,
            "devices_network_table": [n.to_dict() for n in self.devices_network_table],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PivotNetwork:
        return cls(
            metadata=NetworkMetadata.from_dict(data["metadata"]),
            coordinator_ieee=str(data["coordinator_ieee"]),
            pan_id=str(data["pan_id"]),
            extended_pan_id=str(data["extended_pan_id"]),
            channel=int(data["channel"]),
            nwk_update_id=int(data.get("nwk_update_id", 0)),
            security_level=int(data.get("security_level", 5)),
            network_key=NetworkKey.from_dict(data["network_key"]),
            tc_link_key=(
                TrustCenterLinkKey.from_dict(data["tc_link_key"])
                if data.get("tc_link_key")
                else None
            ),
            devices_network_table=[
                PivotNetworkNode.from_dict(n)
                for n in data.get("devices_network_table", [])
            ],
        )


@dataclass(slots=True)
class DataPointSpec:
    """Specification of a Tuya 0xEF00 DataPoint or cluster attribute mapping."""

    dp_id: int
    dp_type: str  # "bool", "value", "enum", "string", "raw", "bitmap"
    ha_role: str  # e.g. "presence", "illuminance", "battery", "switch", "number", "select"
    attribute_name: str
    domain: str = "sensor"
    device_class: str | None = None
    unit_of_measurement: str | None = None
    scale: float = 1.0
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    enum_values: dict[int, str] = field(default_factory=dict)
    read_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "dp_id": self.dp_id,
            "dp_type": self.dp_type,
            "ha_role": self.ha_role,
            "attribute_name": self.attribute_name,
            "domain": self.domain,
            "device_class": self.device_class,
            "unit_of_measurement": self.unit_of_measurement,
            "scale": self.scale,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "step": self.step,
            "enum_values": {str(k): v for k, v in self.enum_values.items()},
            "read_only": self.read_only,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DataPointSpec:
        return cls(
            dp_id=int(data["dp_id"]),
            dp_type=str(data.get("dp_type", "value")),
            ha_role=str(data.get("ha_role", "sensor")),
            attribute_name=str(data["attribute_name"]),
            domain=str(data.get("domain", "sensor")),
            device_class=data.get("device_class"),
            unit_of_measurement=data.get("unit_of_measurement"),
            scale=float(data.get("scale", 1.0)),
            min_value=data.get("min_value"),
            max_value=data.get("max_value"),
            step=data.get("step"),
            enum_values={int(k): str(v) for k, v in data.get("enum_values", {}).items()},
            read_only=bool(data.get("read_only", True)),
        )


@dataclass(slots=True)
class QuirkSpec:
    """Specification for generating a ZHA Quirk v2 or Z2M External Converter."""

    manufacturer: str
    model: str
    ieee_address: str | None = None
    uses_tuya_ef00: bool = False
    endpoints: dict[int, dict[str, list[int]]] = field(default_factory=dict)
    data_points: list[DataPointSpec] = field(default_factory=list)
    exposes: list[dict[str, Any]] = field(default_factory=list)
    source_stack: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "manufacturer": self.manufacturer,
            "model": self.model,
            "ieee_address": self.ieee_address,
            "uses_tuya_ef00": self.uses_tuya_ef00,
            "endpoints": {str(k): v for k, v in self.endpoints.items()},
            "data_points": [dp.to_dict() for dp in self.data_points],
            "exposes": self.exposes,
            "source_stack": self.source_stack,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuirkSpec:
        return cls(
            manufacturer=str(data["manufacturer"]),
            model=str(data["model"]),
            ieee_address=data.get("ieee_address"),
            uses_tuya_ef00=bool(data.get("uses_tuya_ef00", False)),
            endpoints={int(k): v for k, v in data.get("endpoints", {}).items()},
            data_points=[
                DataPointSpec.from_dict(dp) for dp in data.get("data_points", [])
            ],
            exposes=list(data.get("exposes", [])),
            source_stack=str(data.get("source_stack", "unknown")),
        )


@dataclass(slots=True)
class PivotEntity:
    """Universal entity representation for Home Assistant registry remapping."""

    old_entity_id: str
    unique_id: str
    domain: str
    device_class: str | None = None
    unit_of_measurement: str | None = None
    entity_category: str | None = None
    disabled_by: str | None = None
    custom_name: str | None = None
    icon: str | None = None
    original_name: str | None = None
    platform: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_entity_id": self.old_entity_id,
            "unique_id": self.unique_id,
            "domain": self.domain,
            "device_class": self.device_class,
            "unit_of_measurement": self.unit_of_measurement,
            "entity_category": self.entity_category,
            "disabled_by": self.disabled_by,
            "custom_name": self.custom_name,
            "icon": self.icon,
            "original_name": self.original_name,
            "platform": self.platform,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PivotEntity:
        return cls(
            old_entity_id=str(data["old_entity_id"]),
            unique_id=str(data["unique_id"]),
            domain=str(data["domain"]),
            device_class=data.get("device_class"),
            unit_of_measurement=data.get("unit_of_measurement"),
            entity_category=data.get("entity_category"),
            disabled_by=data.get("disabled_by"),
            custom_name=data.get("custom_name"),
            icon=data.get("icon"),
            original_name=data.get("original_name"),
            platform=data.get("platform"),
        )


@dataclass(slots=True)
class PivotDevice:
    """Universal device representation bridging radio and HA registries."""

    internal_id: str
    manufacturer: str
    model: str
    ieee_address: str | None = None
    sw_version: str | None = None
    original_name: str | None = None
    custom_name: str | None = None
    area_name: str | None = None
    source_domain: str | None = None
    entities: list[PivotEntity] = field(default_factory=list)
    quirk_spec: QuirkSpec | None = None
    extra_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.ieee_address:
            self.ieee_address = normalize_ieee(self.ieee_address)

    def to_dict(self) -> dict[str, Any]:
        return {
            "internal_id": self.internal_id,
            "ieee_address": self.ieee_address,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "sw_version": self.sw_version,
            "original_name": self.original_name,
            "custom_name": self.custom_name,
            "area_name": self.area_name,
            "source_domain": self.source_domain,
            "entities": [e.to_dict() for e in self.entities],
            "quirk_spec": self.quirk_spec.to_dict() if self.quirk_spec else None,
            "extra_metadata": self.extra_metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PivotDevice:
        return cls(
            internal_id=str(data["internal_id"]),
            ieee_address=data.get("ieee_address"),
            manufacturer=str(data.get("manufacturer", "Unknown")),
            model=str(data.get("model", "Unknown")),
            sw_version=data.get("sw_version"),
            original_name=data.get("original_name"),
            custom_name=data.get("custom_name"),
            area_name=data.get("area_name"),
            source_domain=data.get("source_domain"),
            entities=[PivotEntity.from_dict(e) for e in data.get("entities", [])],
            quirk_spec=(
                QuirkSpec.from_dict(data["quirk_spec"])
                if data.get("quirk_spec")
                else None
            ),
            extra_metadata=dict(data.get("extra_metadata", {})),
        )


@dataclass(slots=True)
class MigrationBundle:
    """Complete encrypted/exportable migration package."""

    network: PivotNetwork | None = None
    devices: list[PivotDevice] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source_host: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "network": self.network.to_dict() if self.network else None,
            "devices": [d.to_dict() for d in self.devices],
            "created_at": self.created_at,
            "source_host": self.source_host,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MigrationBundle:
        return cls(
            network=(
                PivotNetwork.from_dict(data["network"]) if data.get("network") else None
            ),
            devices=[PivotDevice.from_dict(d) for d in data.get("devices", [])],
            created_at=str(data.get("created_at", datetime.now(UTC).isoformat())),
            source_host=str(data.get("source_host", "")),
            notes=str(data.get("notes", "")),
        )


@dataclass(slots=True)
class MigrationReport:
    """Post-migration audit report."""

    success: bool
    source_stack: str
    target_stack: str
    migrated_entities: list[dict[str, str]] = field(default_factory=list)
    orphaned_entities: list[dict[str, str]] = field(default_factory=list)
    impacted_automations: list[dict[str, Any]] = field(default_factory=list)
    generated_quirks: list[str] = field(default_factory=list)
    backup_path: str | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "source_stack": self.source_stack,
            "target_stack": self.target_stack,
            "migrated_entities": self.migrated_entities,
            "orphaned_entities": self.orphaned_entities,
            "impacted_automations": self.impacted_automations,
            "generated_quirks": self.generated_quirks,
            "backup_path": self.backup_path,
            "warnings": self.warnings,
            "errors": self.errors,
            "timestamp": self.timestamp,
        }
