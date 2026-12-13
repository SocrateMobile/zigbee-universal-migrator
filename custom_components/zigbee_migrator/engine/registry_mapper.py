"""Atomic Home Assistant registry remapper and impact analyzer.

Uses exclusively official Home Assistant registry APIs:
- `homeassistant.helpers.entity_registry.async_get(hass)`
- `homeassistant.helpers.device_registry.async_get(hass)`
- `homeassistant.helpers.area_registry.async_get(hass)`
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from ..const import DEFAULT_LEGACY_SUFFIX
from ..models import MigrationReport, PivotDevice, PivotEntity, normalize_ieee

_LOGGER = logging.getLogger(__name__)


class RegistryMapper:
    """Performs atomic entity/device/area remapping and post-migration audits."""

    def __init__(self, hass: Any, config_dir: Path | None = None) -> None:
        self._hass = hass
        if config_dir is not None:
            self._config_dir = config_dir
        elif hass is not None and hasattr(hass, "config"):
            self._config_dir = Path(hass.config.config_dir)
        else:
            self._config_dir = Path("/config")

    async def async_remap_devices(
        self,
        source_devices: list[PivotDevice],
        target_stack: str,
        source_stack: str = "unknown",
        keep_legacy: bool = True,
        legacy_suffix: str = DEFAULT_LEGACY_SUFFIX,
        backup_path: str | None = None,
    ) -> MigrationReport:
        """Remap HA device names, areas, and entity_ids from `source_devices` onto target devices."""
        from homeassistant.helpers import (
            area_registry as ar,
            device_registry as dr,
            entity_registry as er,
        )

        dev_reg = dr.async_get(self._hass)
        ent_reg = er.async_get(self._hass)
        area_reg = ar.async_get(self._hass)

        report = MigrationReport(
            success=True,
            source_stack=source_stack,
            target_stack=target_stack,
            backup_path=backup_path,
        )

        target_devices_by_ieee = self._index_target_devices(dev_reg, target_stack)

        for src_dev in source_devices:
            if not src_dev.ieee_address:
                for ent in src_dev.entities:
                    report.orphaned_entities.append(
                        {
                            "old_entity_id": ent.old_entity_id,
                            "reason": "missing_ieee_address",
                            "device": src_dev.custom_name or src_dev.original_name or src_dev.model,
                        }
                    )
                continue

            target_dev = target_devices_by_ieee.get(src_dev.ieee_address)
            if target_dev is None:
                for ent in src_dev.entities:
                    report.orphaned_entities.append(
                        {
                            "old_entity_id": ent.old_entity_id,
                            "reason": "target_device_not_found",
                            "ieee": src_dev.ieee_address,
                        }
                    )
                continue

            await self.async_remap_single_device(
                src_dev=src_dev,
                target_device_id=target_dev.id,
                dev_reg=dev_reg,
                ent_reg=ent_reg,
                area_reg=area_reg,
                er_module=er,
                keep_legacy=keep_legacy,
                legacy_suffix=legacy_suffix,
                report=report,
            )

        # Scan automations & dashboards for any orphaned entities
        if report.orphaned_entities:
            orphan_ids = [o["old_entity_id"] for o in report.orphaned_entities]
            report.impacted_automations = await self.async_scan_impacted_configs(
                orphan_ids
            )

        return report

    async def async_remap_single_device(
        self,
        src_dev: PivotDevice,
        target_device_id: str,
        dev_reg: Any | None = None,
        ent_reg: Any | None = None,
        area_reg: Any | None = None,
        er_module: Any | None = None,
        keep_legacy: bool = True,
        legacy_suffix: str = DEFAULT_LEGACY_SUFFIX,
        report: MigrationReport | None = None,
    ) -> list[dict[str, str]]:
        """Atomically remap one source PivotDevice onto an existing HA target device."""
        if dev_reg is None or ent_reg is None or area_reg is None or er_module is None:
            from homeassistant.helpers import (
                area_registry as ar,
                device_registry as dr,
                entity_registry as er,
            )

            dev_reg = dr.async_get(self._hass)
            ent_reg = er.async_get(self._hass)
            area_reg = ar.async_get(self._hass)
            er_module = er

        # 1. Resolve or create target area
        area_id: str | None = None
        if src_dev.area_name:
            area = area_reg.async_get_area_by_name(src_dev.area_name)
            if area is None:
                area = area_reg.async_create(src_dev.area_name)
            area_id = area.id

        # 2. Update target device name & area
        dev_updates: dict[str, Any] = {}
        if src_dev.custom_name:
            dev_updates["name_by_user"] = src_dev.custom_name
        elif src_dev.original_name:
            dev_updates["name_by_user"] = src_dev.original_name
        if area_id is not None:
            dev_updates["area_id"] = area_id
        if dev_updates:
            dev_reg.async_update_device(target_device_id, **dev_updates)

        # 3. Match & remap entities
        target_entities = er_module.async_entries_for_device(
            ent_reg, target_device_id, include_disabled_entities=True
        )
        matched_target_ids: set[str] = set()
        migrated_pairs: list[dict[str, str]] = []

        for old_ent in src_dev.entities:
            cand = _match_target_entity(old_ent, target_entities, matched_target_ids)
            if cand is None:
                if report is not None:
                    report.orphaned_entities.append(
                        {
                            "old_entity_id": old_ent.old_entity_id,
                            "reason": "no_matching_target_entity",
                            "domain": old_ent.domain,
                        }
                    )
                continue

            matched_target_ids.add(cand.entity_id)
            desired_id = old_ent.old_entity_id

            # Free collision if desired_id is currently held by another entity
            existing = ent_reg.async_get(desired_id)
            if existing is not None and existing.entity_id != cand.entity_id:
                if keep_legacy:
                    legacy_id = _next_free_entity_id(
                        ent_reg, f"{desired_id}{legacy_suffix}"
                    )
                    ent_reg.async_update_entity(
                        existing.entity_id,
                        new_entity_id=legacy_id,
                        disabled_by=er_module.RegistryEntryDisabler.USER,
                    )
                else:
                    ent_reg.async_remove(existing.entity_id)

            update_kwargs: dict[str, Any] = {}
            if cand.entity_id != desired_id:
                update_kwargs["new_entity_id"] = desired_id
            if old_ent.custom_name is not None:
                update_kwargs["name"] = old_ent.custom_name
            if old_ent.icon is not None:
                update_kwargs["icon"] = old_ent.icon
            if area_id is not None:
                update_kwargs["area_id"] = area_id

            if update_kwargs:
                ent_reg.async_update_entity(cand.entity_id, **update_kwargs)

            pair = {
                "old_entity_id": desired_id,
                "new_entity_id": desired_id,
                "previous_target_entity_id": cand.entity_id,
            }
            migrated_pairs.append(pair)
            if report is not None:
                report.migrated_entities.append(pair)

        return migrated_pairs

    def _index_target_devices(self, dev_reg: Any, target_stack: str) -> dict[str, Any]:
        """Index HA devices belonging to `target_stack` by normalized IEEE."""
        indexed: dict[str, Any] = {}
        dev_iter = (
            dev_reg.devices.values()
            if isinstance(dev_reg.devices, dict)
            else dev_reg.devices
        )
        for dev in dev_iter:
            for ident_tuple in dev.identifiers:
                if len(ident_tuple) < 2:
                    continue
                domain, ident_str = ident_tuple[0], str(ident_tuple[1])
                candidate: str | None = None
                if target_stack == "zha" and domain == "zha":
                    candidate = ident_str
                elif target_stack == "zigbee2mqtt" and domain == "mqtt":
                    if "zigbee2mqtt_" in ident_str:
                        candidate = ident_str.split("zigbee2mqtt_", 1)[1]
                elif target_stack == "deconz" and domain == "deconz":
                    candidate = ident_str.split("-")[0]

                if candidate:
                    try:
                        indexed[normalize_ieee(candidate)] = dev
                    except ValueError:
                        continue
        return indexed

    async def async_scan_impacted_configs(
        self, entity_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Scan automations.yaml, scripts.yaml, and .storage/lovelace* for references."""
        if not entity_ids:
            return []

        def _scan() -> list[dict[str, Any]]:
            impacted: list[dict[str, Any]] = []
            files_to_scan: list[Path] = [
                self._config_dir / "automations.yaml",
                self._config_dir / "scripts.yaml",
            ]
            storage_dir = self._config_dir / ".storage"
            if storage_dir.exists():
                files_to_scan.extend(storage_dir.glob("lovelace*"))

            for path in files_to_scan:
                if not path.exists() or not path.is_file():
                    continue
                try:
                    content = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                matched = [eid for eid in entity_ids if eid in content]
                if matched:
                    impacted.append(
                        {
                            "file": str(path),
                            "referenced_entities": matched,
                        }
                    )
            return impacted

        if self._hass is not None:
            return await self._hass.async_add_executor_job(_scan)
        return await asyncio.to_thread(_scan)


def _match_target_entity(
    old_ent: PivotEntity,
    target_entities: list[Any],
    already_matched: set[str],
) -> Any | None:
    """Find best matching target entity by domain + device_class + name similarity."""
    candidates = [
        e
        for e in target_entities
        if e.domain == old_ent.domain and e.entity_id not in already_matched
    ]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    # Prefer exact device_class match
    if old_ent.device_class:
        dc_matches = [
            e
            for e in candidates
            if (e.device_class or e.original_device_class) == old_ent.device_class
        ]
        if len(dc_matches) == 1:
            return dc_matches[0]
        if dc_matches:
            candidates = dc_matches

    # Prefer name similarity
    old_slug = old_ent.old_entity_id.split(".", 1)[-1]
    for cand in candidates:
        cand_slug = cand.entity_id.split(".", 1)[-1]
        if old_slug in cand_slug or cand_slug in old_slug:
            return cand

    return candidates[0]


def _next_free_entity_id(ent_reg: Any, base_id: str) -> str:
    """Return a non-colliding entity_id with numeric suffix if needed."""
    if ent_reg.async_get(base_id) is None:
        return base_id
    idx = 2
    while ent_reg.async_get(f"{base_id}_{idx}") is not None:
        idx += 1
    return f"{base_id}_{idx}"
