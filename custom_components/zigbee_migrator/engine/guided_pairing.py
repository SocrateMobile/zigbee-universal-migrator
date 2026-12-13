"""Real-time guided re-pairing engine for proprietary hubs (Hue, Aqara, Tuya, etc.)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import json
import logging
from typing import Any

from ..const import (
    DEFAULT_LEGACY_SUFFIX,
    EVENT_MIGRATION_PROGRESS,
    EVENT_PAIRING_MATCH,
    STACK_Z2M,
    STACK_ZHA,
)
from ..models import PivotDevice, normalize_ieee
from .registry_mapper import RegistryMapper

_LOGGER = logging.getLogger(__name__)

_MANUF_ALIASES: dict[str, str] = {
    "signify": "philips",
    "philips": "philips",
    "philips hue": "philips",
    "lumi": "aqara",
    "aqara": "aqara",
    "xiaomi": "aqara",
    "ikea of sweden": "ikea",
    "ikea": "ikea",
    "tuya": "tuya",
    "smart life": "tuya",
    "lidl": "tuya",
    "silvercrest": "tuya",
    "ewelink": "sonoff",
    "sonoff": "sonoff",
    "itead": "sonoff",
    "legrand": "legrand",
    "netatmo": "legrand",
}


def normalize_manufacturer(name: str) -> str:
    """Normalize manufacturer string for cross-hub matching."""
    low = name.strip().lower()
    for key, canonical in _MANUF_ALIASES.items():
        if key in low:
            return canonical
    return low


def compute_match_confidence(
    source_dev: PivotDevice,
    candidate_manuf: str,
    candidate_model: str,
    candidate_ieee: str | None = None,
    candidate_domains: set[str] | None = None,
) -> float:
    """Compute a 0.0..1.0 confidence score between a legacy PivotDevice and a newly paired device."""
    if source_dev.ieee_address and candidate_ieee:
        try:
            if normalize_ieee(source_dev.ieee_address) == normalize_ieee(candidate_ieee):
                return 1.0
        except ValueError:
            pass

    score = 0.0
    src_manuf = normalize_manufacturer(source_dev.manufacturer)
    cand_manuf = normalize_manufacturer(candidate_manuf)
    if src_manuf and cand_manuf and (src_manuf == cand_manuf or src_manuf in cand_manuf):
        score += 0.35

    src_model = source_dev.model.strip().lower()
    cand_model = candidate_model.strip().lower()
    if src_model and cand_model:
        if src_model == cand_model:
            score += 0.35
        elif src_model in cand_model or cand_model in src_model:
            score += 0.20

    if candidate_domains and source_dev.entities:
        src_domains = {e.domain for e in source_dev.entities}
        overlap = src_domains & candidate_domains
        if overlap:
            score += 0.30 * (len(overlap) / max(len(src_domains), 1))

    return round(min(score, 1.0), 2)


@dataclass(slots=True)
class PairingSessionState:
    """Tracks progress of a live guided re-pairing session."""

    target_stack: str
    pending_devices: dict[str, PivotDevice] = field(default_factory=dict)
    migrated_ids: set[str] = field(default_factory=set)
    total_count: int = 0
    active: bool = False
    recent_candidates: list[dict[str, Any]] = field(default_factory=list)

    def progress_payload(self) -> dict[str, Any]:
        migrated = len(self.migrated_ids)
        return {
            "active": self.active,
            "target_stack": self.target_stack,
            "migrated_count": migrated,
            "total_count": self.total_count,
            "label": f"{migrated} / {self.total_count} appareils migrés",
            "pending_count": len(self.pending_devices),
        }


class GuidedPairingEngine:
    """Listens for live ZHA/Z2M joins and guides atomic entity remapping."""

    def __init__(self, hass: Any, mapper: RegistryMapper | None = None) -> None:
        self._hass = hass
        self._mapper = mapper or RegistryMapper(hass)
        self._state: PairingSessionState | None = None
        self._unsubs: list[Callable[[], None]] = []

    @property
    def state(self) -> PairingSessionState | None:
        return self._state

    async def async_start_session(
        self,
        source_devices: list[PivotDevice],
        target_stack: str = STACK_ZHA,
    ) -> dict[str, Any]:
        """Start listening for newly paired devices on ZHA or Zigbee2MQTT."""
        await self.async_stop_session()

        self._state = PairingSessionState(
            target_stack=target_stack,
            pending_devices={d.internal_id: d for d in source_devices},
            total_count=len(source_devices),
            active=True,
        )

        if self._hass is not None:
            # Listen to HA device_registry_updated (works for both ZHA and MQTT/Z2M)
            unsub_dr = self._hass.bus.async_listen(
                "device_registry_updated", self._handle_device_registry_event
            )
            self._unsubs.append(unsub_dr)

            if target_stack == STACK_ZHA:
                unsub_zha = self._hass.bus.async_listen(
                    "zha_event", self._handle_zha_event
                )
                self._unsubs.append(unsub_zha)
            elif target_stack == STACK_Z2M:
                await self._subscribe_z2m_mqtt()

            self._hass.bus.async_fire(
                EVENT_MIGRATION_PROGRESS, self._state.progress_payload()
            )

        return self._state.progress_payload()

    async def async_stop_session(self) -> None:
        """Stop all active listeners."""
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:
                pass
        self._unsubs.clear()
        if self._state is not None:
            self._state.active = False

    async def _subscribe_z2m_mqtt(self) -> None:
        """Subscribe to `zigbee2mqtt/bridge/event` if MQTT component is available."""
        try:
            from homeassistant.components import mqtt

            unsub = await mqtt.async_subscribe(
                self._hass,
                "zigbee2mqtt/bridge/event",
                self._handle_z2m_mqtt_message,
            )
            self._unsubs.append(unsub)
        except Exception as err:
            _LOGGER.debug("MQTT subscription for Z2M bridge events unavailable: %s", err)

    def _handle_zha_event(self, event: Any) -> None:
        data = event.data or {}
        if data.get("command") == "device_joined" and self._state:
            _LOGGER.debug("ZHA device joined event received: %s", data)

    def _handle_z2m_mqtt_message(self, msg: Any) -> None:
        if not self._state or not self._state.active:
            return
        try:
            payload = json.loads(msg.payload)
        except Exception:
            return
        ev_type = payload.get("type")
        if ev_type not in ("device_joined", "device_interview"):
            return
        ev_data = payload.get("data") or {}
        if ev_type == "device_interview" and ev_data.get("status") != "successful":
            return

        ieee = ev_data.get("ieee_address")
        definition = ev_data.get("definition") or {}
        manuf = str(definition.get("vendor") or ev_data.get("manufacturer") or "")
        model = str(definition.get("model") or ev_data.get("model_id") or "")
        self._rank_and_emit_candidate(
            target_device_id="",
            ieee=ieee,
            manufacturer=manuf,
            model=model,
            domains=set(),
        )

    def _handle_device_registry_event(self, event: Any) -> None:
        if not self._state or not self._state.active:
            return
        data = event.data or {}
        if data.get("action") != "create":
            return
        device_id = data.get("device_id")
        if not device_id or self._hass is None:
            return

        from homeassistant.helpers import device_registry as dr, entity_registry as er

        dev_reg = dr.async_get(self._hass)
        ent_reg = er.async_get(self._hass)
        dev = dev_reg.async_get(device_id)
        if dev is None:
            return

        ieee: str | None = None
        for ident_tuple in dev.identifiers:
            if len(ident_tuple) < 2:
                continue
            domain, ident = ident_tuple[0], ident_tuple[1]
            if self._state.target_stack == STACK_ZHA and domain == "zha":
                ieee = str(ident)
                break
            if self._state.target_stack == STACK_Z2M and domain == "mqtt" and "zigbee2mqtt_" in str(ident):
                ieee = str(ident).split("zigbee2mqtt_", 1)[1]
                break

        if not ieee:
            return

        domains = {
            e.domain
            for e in er.async_entries_for_device(ent_reg, dev.id, include_disabled_entities=True)
        }
        self._rank_and_emit_candidate(
            target_device_id=dev.id,
            ieee=ieee,
            manufacturer=str(dev.manufacturer or ""),
            model=str(dev.model or ""),
            domains=domains,
        )

    def _rank_and_emit_candidate(
        self,
        target_device_id: str,
        ieee: str | None,
        manufacturer: str,
        model: str,
        domains: set[str],
    ) -> None:
        if not self._state:
            return
        matches: list[dict[str, Any]] = []
        for src_id, src_dev in self._state.pending_devices.items():
            conf = compute_match_confidence(
                src_dev,
                candidate_manuf=manufacturer,
                candidate_model=model,
                candidate_ieee=ieee,
                candidate_domains=domains,
            )
            if conf >= 0.2:
                matches.append(
                    {
                        "source_internal_id": src_id,
                        "source_name": src_dev.custom_name or src_dev.original_name or src_dev.model,
                        "source_area": src_dev.area_name,
                        "confidence": conf,
                    }
                )
        matches.sort(key=lambda m: m["confidence"], reverse=True)
        candidate_info = {
            "target_device_id": target_device_id,
            "ieee_address": ieee,
            "manufacturer": manufacturer,
            "model": model,
            "suggested_matches": matches[:5],
        }
        self._state.recent_candidates.insert(0, candidate_info)
        self._state.recent_candidates = self._state.recent_candidates[:20]

        if self._hass is not None:
            self._hass.bus.async_fire(EVENT_PAIRING_MATCH, candidate_info)

    async def async_confirm_match(
        self,
        source_internal_id: str,
        target_device_id: str,
        keep_legacy: bool = True,
        legacy_suffix: str = DEFAULT_LEGACY_SUFFIX,
    ) -> dict[str, Any]:
        """Confirm pairing match and atomically remap entities & disable legacy."""
        if not self._state or source_internal_id not in self._state.pending_devices:
            raise ValueError(f"Unknown or already migrated source_internal_id: {source_internal_id}")

        src_dev = self._state.pending_devices.pop(source_internal_id)
        migrated = await self._mapper.async_remap_single_device(
            src_dev=src_dev,
            target_device_id=target_device_id,
            keep_legacy=keep_legacy,
            legacy_suffix=legacy_suffix,
        )
        self._state.migrated_ids.add(source_internal_id)
        progress = self._state.progress_payload()

        if self._hass is not None:
            self._hass.bus.async_fire(EVENT_MIGRATION_PROGRESS, progress)

        return {
            "migrated_entities": migrated,
            "progress": progress,
        }
