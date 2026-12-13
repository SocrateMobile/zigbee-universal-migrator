"""Proprietary hub & manufacturer bridge extractors.

Extracts devices, rooms/areas, custom names, entity IDs, and hub-specific
metadata from active Home Assistant integrations (Hue, Aqara/Xiaomi, Tuya,
LocalTuya, IKEA Trådfri/Dirigera, SonoffLAN, Legrand Netatmo, Hubitat,
SmartThings) as well as external JSON exports (Homey, Hubitat Maker API).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..const import PROPRIETARY_HUB_DOMAINS
from ..models import PivotDevice, PivotEntity, normalize_ieee
from .base import BaseHubConnector, ConnectorError

_LOGGER = logging.getLogger(__name__)


class ProprietaryHubConnector(BaseHubConnector):
    """Extracts pre-migration device & entity metadata from proprietary hubs."""

    stack_id = "proprietary_hubs"

    def __init__(
        self,
        hass: Any,
        domains: list[str] | None = None,
        config_dir: Path | None = None,
    ) -> None:
        super().__init__(hass, config_dir)
        self._domains = set(domains) if domains else set(PROPRIETARY_HUB_DOMAINS)

    async def extract_devices(self) -> list[PivotDevice]:
        """Scan HA device/entity/area registries for all matching proprietary hub integrations."""
        if self._hass is None:
            raise ConnectorError("Home Assistant instance is required for registry scan")

        from homeassistant.helpers import (
            area_registry as ar,
            device_registry as dr,
            entity_registry as er,
        )

        dev_reg = dr.async_get(self._hass)
        ent_reg = er.async_get(self._hass)
        area_reg = ar.async_get(self._hass)

        # Map config_entry_id -> domain
        entry_domains: dict[str, str] = {}
        for entry in self._hass.config_entries.async_entries():
            entry_domains[entry.entry_id] = entry.domain

        devices: list[PivotDevice] = []
        dev_iter = (
            dev_reg.devices.values()
            if isinstance(dev_reg.devices, dict)
            else dev_reg.devices
        )
        for dev in dev_iter:
            matched_domain = self._match_device_domain(dev, entry_domains)
            if not matched_domain:
                continue

            area_name = None
            if dev.area_id:
                area = area_reg.async_get_area(dev.area_id)
                if area:
                    area_name = area.name

            entities: list[PivotEntity] = []
            for ent in er.async_entries_for_device(
                ent_reg, dev.id, include_disabled_entities=True
            ):
                entities.append(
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

            ieee_addr, extra_meta = _extract_hub_specific_metadata(
                matched_domain, dev, entities, self._hass
            )

            devices.append(
                PivotDevice(
                    internal_id=dev.id,
                    ieee_address=ieee_addr,
                    manufacturer=str(dev.manufacturer or matched_domain.title()),
                    model=str(dev.model or "Unknown"),
                    sw_version=dev.sw_version,
                    original_name=dev.name,
                    custom_name=dev.name_by_user,
                    area_name=area_name,
                    source_domain=matched_domain,
                    entities=entities,
                    extra_metadata=extra_meta,
                )
            )

        _LOGGER.info(
            "Extracted %d devices from proprietary hub domains %s",
            len(devices),
            sorted(self._domains),
        )
        return devices

    def _match_device_domain(
        self, dev: Any, entry_domains: dict[str, str]
    ) -> str | None:
        primary_entry_id = getattr(dev, "config_entry_id", None)
        if primary_entry_id is not None:
            domain = entry_domains.get(primary_entry_id)
            if domain in self._domains:
                return domain
        else:
            for entry_id in getattr(dev, "config_entries", ()):
                domain = entry_domains.get(entry_id)
                if domain in self._domains:
                    return domain
        for ident_tuple in dev.identifiers:
            if not ident_tuple:
                continue
            domain = ident_tuple[0]
            if domain in self._domains:
                return domain
        return None

    async def import_external_hub_json(
        self, json_path: Path, hub_type: str = "hubitat"
    ) -> list[PivotDevice]:
        """Import devices from Homey or Hubitat Maker API JSON export."""
        if not await self._run_io(json_path.exists):
            raise ConnectorError(f"External hub JSON not found: {json_path}")

        data = await self._read_json(json_path)
        if hub_type == "hubitat":
            return _parse_hubitat_maker_json(data)
        if hub_type == "homey":
            return _parse_homey_json(data)
        raise ConnectorError(f"Unsupported external hub JSON format: {hub_type}")


def _extract_hub_specific_metadata(
    domain: str,
    dev: Any,
    entities: list[PivotEntity],
    hass: Any,
) -> tuple[str | None, dict[str, Any]]:
    """Extract IEEE/serial/DP metadata specific to Hue, Tuya, Aqara, etc."""
    ieee_addr: str | None = None
    extra: dict[str, Any] = {
        "serial_number": getattr(dev, "serial_number", None),
        "connections": [list(c) for c in getattr(dev, "connections", set())],
        "identifiers": [list(i) for i in getattr(dev, "identifiers", set())],
    }

    # Try MAC / Zigbee IEEE from connections or identifiers
    for conn_tuple in getattr(dev, "connections", set()):
        if len(conn_tuple) < 2:
            continue
        conn_type, conn_val = conn_tuple[0], conn_tuple[1]
        if conn_type in ("mac", "zigbee"):
            try:
                ieee_addr = normalize_ieee(str(conn_val))
                break
            except ValueError:
                pass

    if domain == "hue":
        # Hue unique_id or identifier often contains the 8-byte Zigbee MAC (00:17:88:01:...)
        for ident_tuple in dev.identifiers:
            if len(ident_tuple) < 2:
                continue
            candidate = str(ident_tuple[-1]).split("-")[0]
            try:
                ieee_addr = normalize_ieee(candidate)
                break
            except ValueError:
                continue
        extra["hue_serial"] = getattr(dev, "serial_number", None)

    elif domain in ("tuya", "localtuya", "tuya_local"):
        # Extract Tuya DP IDs / categories from config entries or entity unique_ids
        dps: list[str] = []
        for ent in entities:
            if "_" in ent.unique_id:
                dps.append(ent.unique_id.rsplit("_", 1)[-1])
        extra["tuya_dps_detected"] = sorted(set(dps))
        if hass is not None:
            primary_id = getattr(dev, "config_entry_id", None)
            entry_ids = (primary_id,) if primary_id is not None else getattr(dev, "config_entries", ())
            for entry_id in entry_ids:
                entry = hass.config_entries.async_get_entry(entry_id)
                if entry and entry.data:
                    if "dps_strings" in entry.data:
                        extra["dps_strings"] = entry.data["dps_strings"]
                    if "entities" in entry.data:
                        extra["localtuya_entities"] = entry.data["entities"]

    return (ieee_addr, extra)


def _parse_hubitat_maker_json(data: Any) -> list[PivotDevice]:
    """Parse Hubitat Maker API `/devices/all` JSON response."""
    items = data if isinstance(data, list) else data.get("devices", [])
    devices: list[PivotDevice] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        zigbee_id = item.get("zigbeeId") or item.get("deviceNetworkId")
        ieee_addr = None
        if zigbee_id and len(str(zigbee_id)) >= 16:
            try:
                ieee_addr = normalize_ieee(str(zigbee_id))
            except ValueError:
                pass

        caps = [str(c).lower() for c in (item.get("capabilities") or [])]
        entities: list[PivotEntity] = []
        dev_name = str(item.get("label") or item.get("name") or f"hubitat_{item.get('id')}")
        slug = dev_name.lower().replace(" ", "_")

        if "switch" in caps:
            entities.append(
                PivotEntity(
                    old_entity_id=f"switch.{slug}",
                    unique_id=f"hubitat_{item.get('id')}_switch",
                    domain="switch",
                )
            )
        if "switchlevel" in caps or "colorcontrol" in caps:
            entities.append(
                PivotEntity(
                    old_entity_id=f"light.{slug}",
                    unique_id=f"hubitat_{item.get('id')}_light",
                    domain="light",
                )
            )
        if "motionsensor" in caps:
            entities.append(
                PivotEntity(
                    old_entity_id=f"binary_sensor.{slug}_motion",
                    unique_id=f"hubitat_{item.get('id')}_motion",
                    domain="binary_sensor",
                    device_class="motion",
                )
            )
        if "contactsensor" in caps:
            entities.append(
                PivotEntity(
                    old_entity_id=f"binary_sensor.{slug}_contact",
                    unique_id=f"hubitat_{item.get('id')}_contact",
                    domain="binary_sensor",
                    device_class="door",
                )
            )
        if "temperaturemeasurement" in caps:
            entities.append(
                PivotEntity(
                    old_entity_id=f"sensor.{slug}_temperature",
                    unique_id=f"hubitat_{item.get('id')}_temp",
                    domain="sensor",
                    device_class="temperature",
                    unit_of_measurement="°C",
                )
            )

        devices.append(
            PivotDevice(
                internal_id=str(item.get("id", slug)),
                ieee_address=ieee_addr,
                manufacturer=str(item.get("manufacturer") or "Hubitat"),
                model=str(item.get("model") or item.get("type") or "Unknown"),
                original_name=item.get("name"),
                custom_name=item.get("label") or item.get("name"),
                area_name=item.get("room"),
                source_domain="hubitat",
                entities=entities,
                extra_metadata={"capabilities": caps},
            )
        )
    return devices


def _parse_homey_json(data: Any) -> list[PivotDevice]:
    """Parse Homey devices JSON export."""
    raw_devs = data.values() if isinstance(data, dict) else data
    devices: list[PivotDevice] = []
    for item in raw_devs:
        if not isinstance(item, dict):
            continue
        settings = item.get("settings") or {}
        ieee_raw = settings.get("zb_ieee_address") or item.get("ieee")
        ieee_addr = None
        if ieee_raw:
            try:
                ieee_addr = normalize_ieee(str(ieee_raw))
            except ValueError:
                pass

        name = str(item.get("name") or item.get("id") or "Homey Device")
        slug = name.lower().replace(" ", "_")
        caps = list((item.get("capabilitiesObj") or item.get("capabilities") or {}).keys())
        entities: list[PivotEntity] = []
        for cap in caps:
            domain = "sensor"
            dev_class = None
            if cap in ("onoff",):
                domain = "light" if item.get("class") == "light" else "switch"
            elif cap == "alarm_motion":
                domain, dev_class = "binary_sensor", "motion"
            elif cap == "alarm_contact":
                domain, dev_class = "binary_sensor", "door"
            elif cap == "measure_temperature":
                domain, dev_class = "sensor", "temperature"
            elif cap == "measure_humidity":
                domain, dev_class = "sensor", "humidity"
            elif cap == "measure_battery":
                domain, dev_class = "sensor", "battery"
            entities.append(
                PivotEntity(
                    old_entity_id=f"{domain}.{slug}_{cap}",
                    unique_id=f"homey_{item.get('id')}_{cap}",
                    domain=domain,
                    device_class=dev_class,
                )
            )

        devices.append(
            PivotDevice(
                internal_id=str(item.get("id", slug)),
                ieee_address=ieee_addr,
                manufacturer=str(
                    settings.get("zb_manufacturer_name")
                    or item.get("driverId")
                    or "Homey"
                ),
                model=str(settings.get("zb_product_id") or item.get("class") or "Unknown"),
                original_name=name,
                custom_name=name,
                area_name=item.get("zoneName"),
                source_domain="homey",
                entities=entities,
            )
        )
    return devices
