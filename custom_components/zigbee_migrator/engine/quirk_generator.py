"""Universal ZHA Quirk v2 & Z2M External Converter generator + Tuya 0xEF00 DP Sniffer."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import re
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
import yaml

from ..const import (
    CUSTOM_ZHA_QUIRKS_DIR,
    EVENT_DP_SNIFFED,
    TUYA_DP_TYPE_NAMES,
    Z2M_DIR_NAME,
    Z2M_EXTERNAL_CONVERTERS_DIR,
)
from ..models import DataPointSpec, QuirkSpec, normalize_ieee

_LOGGER = logging.getLogger(__name__)

_SAFE_IDENT_RE = re.compile(r"[^a-z0-9_]+")

# Mapping from HA role -> (domain, device_class, unit_of_measurement)
ROLE_DEFAULTS: dict[str, tuple[str, str | None, str | None]] = {
    "presence": ("binary_sensor", "occupancy", None),
    "motion": ("binary_sensor", "motion", None),
    "contact": ("binary_sensor", "door", None),
    "illuminance": ("sensor", "illuminance", "lx"),
    "temperature": ("sensor", "temperature", "°C"),
    "humidity": ("sensor", "humidity", "%"),
    "battery": ("sensor", "battery", "%"),
    "power": ("sensor", "power", "W"),
    "energy": ("sensor", "energy", "kWh"),
    "voltage": ("sensor", "voltage", "V"),
    "current": ("sensor", "current", "A"),
    "target_distance": ("sensor", "distance", "m"),
    "sensitivity": ("number", None, None),
    "switch": ("switch", None, None),
    "state": ("switch", None, None),
    "mode": ("select", None, None),
}

# Standard ZCL Cluster ID -> Z2M modernExtend expression
_CLUSTER_TO_MODERN_EXTEND: dict[int, str] = {
    0x0006: "m.onOff()",
    0x0008: "m.light()",
    0x0300: "m.light({colorTemp: {range: [153, 500]}, color: true})",
    0x0402: "m.temperature()",
    0x0405: "m.humidity()",
    0x0400: "m.illuminance()",
    0x0406: "m.occupancy()",
    0x0001: "m.battery()",
    0x0B04: "m.electricityMeter()",
    0x0702: "m.electricityMeter()",
    0x0102: "m.windowCovering({controls: ['lift']})",
}


def _slugify(value: str) -> str:
    return _SAFE_IDENT_RE.sub("_", value.strip().lower()).strip("_") or "unknown"


@dataclass(slots=True)
class SniffedDataPoint:
    """Observed Tuya 0xEF00 DataPoint statistics during live sniffing."""

    dp_id: int
    dp_type: str
    last_value: Any
    min_value: float | None = None
    max_value: float | None = None
    sample_count: int = 0
    last_updated: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def record(self, value: Any) -> None:
        self.last_value = value
        self.sample_count += 1
        self.last_updated = datetime.now(UTC).isoformat()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            fval = float(value)
            self.min_value = fval if self.min_value is None else min(self.min_value, fval)
            self.max_value = fval if self.max_value is None else max(self.max_value, fval)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dp_id": self.dp_id,
            "dp_type": self.dp_type,
            "last_value": self.last_value,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "sample_count": self.sample_count,
            "last_updated": self.last_updated,
        }


class QuirkGenerator:
    """Generates ZHA v2 Quirks, Z2M External Converters, and sniffs Tuya 0xEF00 DPs."""

    def __init__(self, hass: Any, config_dir: Path | None = None) -> None:
        self._hass = hass
        if config_dir is not None:
            self._config_dir = config_dir
        elif hass is not None and hasattr(hass, "config"):
            self._config_dir = Path(hass.config.config_dir)
        else:
            self._config_dir = Path("/config")

        template_dir = Path(__file__).resolve().parent.parent / "templates"
        self._jinja = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=select_autoescape(enabled_extensions=()),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._sniffed_dps: dict[str, dict[int, SniffedDataPoint]] = {}

    async def _run_io(self, func: Any, *args: Any) -> Any:
        if self._hass is not None:
            return await self._hass.async_add_executor_job(func, *args)
        return await asyncio.to_thread(func, *args)

    def _render_template(self, template_name: str, **ctx: Any) -> str:
        return self._jinja.get_template(template_name).render(**ctx)

    async def async_generate_zha_quirk(self, spec: QuirkSpec) -> Path:
        """Compile a ZHA Quirk v2 Python file into `/config/custom_zha_quirks/`."""
        manuf_slug = _slugify(spec.manufacturer)
        model_slug = _slugify(spec.model)
        out_dir = self._config_dir / CUSTOM_ZHA_QUIRKS_DIR
        out_path = out_dir / f"migrated_{manuf_slug}_{model_slug}.py"

        rendered = self._render_template("zha_quirk_v2.py.j2", spec=spec)

        def _write() -> None:
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(".py.tmp")
            tmp.write_text(rendered, encoding="utf-8")
            os.replace(tmp, out_path)

        await self._run_io(_write)
        await self.async_ensure_zha_custom_quirks_config()
        _LOGGER.info("Generated ZHA v2 Quirk at %s", out_path)
        return out_path

    async def async_ensure_zha_custom_quirks_config(self) -> bool:
        """Ensure `zha.custom_quirks_path` is configured in `/config/configuration.yaml`."""
        cfg_path = self._config_dir / "configuration.yaml"
        quirks_path_str = str(self._config_dir / CUSTOM_ZHA_QUIRKS_DIR)

        def _update() -> bool:
            if not cfg_path.exists():
                return False
            raw_text = cfg_path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw_text) or {}
            if not isinstance(data, dict):
                return False
            zha_cfg = data.get("zha")
            if isinstance(zha_cfg, dict) and zha_cfg.get("custom_quirks_path"):
                return False
            # Append clean zha block if absent, or update existing zha section
            if "zha:" not in raw_text:
                addition = f"\nzha:\n  custom_quirks_path: {quirks_path_str}\n"
                cfg_path.write_text(raw_text + addition, encoding="utf-8")
                return True
            if isinstance(zha_cfg, dict):
                zha_cfg["custom_quirks_path"] = quirks_path_str
                data["zha"] = zha_cfg
                cfg_path.write_text(
                    yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                    encoding="utf-8",
                )
                return True
            return False

        return await self._run_io(_update)

    async def async_generate_z2m_converter(self, spec: QuirkSpec) -> Path:
        """Compile a Zigbee2MQTT modernExtend external converter JS file."""
        manuf_slug = _slugify(spec.manufacturer)
        model_slug = _slugify(spec.model)
        out_dir = self._config_dir / Z2M_DIR_NAME / Z2M_EXTERNAL_CONVERTERS_DIR
        out_path = out_dir / f"migrated_{manuf_slug}_{model_slug}.js"

        modern_extends: list[str] = []
        seen: set[str] = set()
        for ep in spec.endpoints.values():
            for cid in ep.get("in_clusters", []):
                ext = _CLUSTER_TO_MODERN_EXTEND.get(int(cid))
                if ext and ext not in seen:
                    seen.add(ext)
                    modern_extends.append(ext)
        if not modern_extends:
            modern_extends.append("m.deviceEndpoints({endpoints: {'1': 1}})")

        rendered = self._render_template(
            "z2m_converter.js.j2", spec=spec, modern_extends=modern_extends
        )

        def _write() -> None:
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(".js.tmp")
            tmp.write_text(rendered, encoding="utf-8")
            os.replace(tmp, out_path)

        await self._run_io(_write)
        _LOGGER.info("Generated Z2M External Converter at %s", out_path)
        return out_path

    def build_spec_from_z2m_exposes(
        self,
        manufacturer: str,
        model: str,
        exposes: list[dict[str, Any]],
        ieee_address: str | None = None,
    ) -> QuirkSpec:
        """Translate Z2M `bridge/devices` exposes JSON into a QuirkSpec."""
        data_points: list[DataPointSpec] = []
        dp_counter = 1

        def _walk(items: list[dict[str, Any]]) -> None:
            nonlocal dp_counter
            for item in items:
                if "features" in item and isinstance(item["features"], list):
                    _walk(item["features"])
                    continue
                prop = str(item.get("property") or item.get("name") or f"dp_{dp_counter}")
                exp_type = str(item.get("type") or "numeric")
                domain, dev_class, unit = ROLE_DEFAULTS.get(
                    prop, ("sensor", None, item.get("unit"))
                )
                if exp_type == "binary":
                    domain = "switch" if item.get("access", 0) & 2 else "binary_sensor"
                    dp_type = "bool"
                elif exp_type == "enum":
                    domain = "select"
                    dp_type = "enum"
                elif exp_type == "numeric":
                    domain = "number" if item.get("access", 0) & 2 else "sensor"
                    dp_type = "value"
                else:
                    dp_type = "string"

                enum_vals = {
                    idx: str(v) for idx, v in enumerate(item.get("values") or [])
                }
                data_points.append(
                    DataPointSpec(
                        dp_id=int(item.get("dp", dp_counter)),
                        dp_type=dp_type,
                        ha_role=prop,
                        attribute_name=_slugify(prop),
                        domain=domain,
                        device_class=dev_class,
                        unit_of_measurement=item.get("unit") or unit,
                        min_value=item.get("value_min"),
                        max_value=item.get("value_max"),
                        step=item.get("value_step"),
                        enum_values=enum_vals,
                        read_only=not bool(item.get("access", 1) & 2),
                    )
                )
                dp_counter += 1

        _walk(exposes)
        return QuirkSpec(
            manufacturer=manufacturer,
            model=model,
            ieee_address=ieee_address,
            uses_tuya_ef00=bool(data_points),
            data_points=data_points,
            exposes=exposes,
            source_stack="zigbee2mqtt",
        )

    def build_spec_from_sniffed_dps(
        self,
        ieee_address: str,
        manufacturer: str,
        model: str,
        role_assignments: dict[int, str],
    ) -> QuirkSpec:
        """Build a QuirkSpec from sniffed 0xEF00 DPs + user-assigned HA roles."""
        ieee_norm = normalize_ieee(ieee_address)
        observed = self._sniffed_dps.get(ieee_norm, {})
        dps: list[DataPointSpec] = []

        for dp_id, role in sorted(role_assignments.items()):
            obs = observed.get(dp_id)
            dp_type = obs.dp_type if obs else "value"
            domain, dev_class, unit = ROLE_DEFAULTS.get(
                role, ("sensor", None, None)
            )
            if dp_type == "bool" and domain == "sensor":
                domain = "binary_sensor"
            dps.append(
                DataPointSpec(
                    dp_id=dp_id,
                    dp_type=dp_type,
                    ha_role=role,
                    attribute_name=_slugify(role),
                    domain=domain,
                    device_class=dev_class,
                    unit_of_measurement=unit,
                    min_value=obs.min_value if obs else None,
                    max_value=obs.max_value if obs else None,
                    read_only=(domain in ("sensor", "binary_sensor")),
                )
            )

        return QuirkSpec(
            manufacturer=manufacturer,
            model=model,
            ieee_address=ieee_norm,
            uses_tuya_ef00=True,
            data_points=dps,
            source_stack="dp_sniffer",
        )

    async def async_start_dp_sniffer(
        self, ieee_address: str, duration_seconds: int = 30
    ) -> dict[str, Any]:
        """Listen for raw Tuya `0xEF00` DataPoints for `duration_seconds`."""
        ieee_norm = normalize_ieee(ieee_address)
        bucket = self._sniffed_dps.setdefault(ieee_norm, {})

        unsubs: list[Any] = []

        def _record_dp(dp_id: int, dp_type_raw: Any, value: Any) -> None:
            dp_type = (
                TUYA_DP_TYPE_NAMES.get(dp_type_raw, "raw")
                if isinstance(dp_type_raw, int)
                else str(dp_type_raw)
            )
            entry = bucket.get(dp_id)
            if entry is None:
                entry = SniffedDataPoint(dp_id=dp_id, dp_type=dp_type, last_value=value)
                bucket[dp_id] = entry
            entry.record(value)
            if self._hass is not None:
                self._hass.bus.async_fire(
                    EVENT_DP_SNIFFED,
                    {"ieee_address": ieee_norm, "dp": entry.to_dict()},
                )

        if self._hass is not None:
            def _on_zha_event(event: Any) -> None:
                data = event.data or {}
                dev_ieee = data.get("device_ieee")
                if not dev_ieee:
                    return
                try:
                    if normalize_ieee(str(dev_ieee)) != ieee_norm:
                        return
                except ValueError:
                    return
                args = data.get("args") or {}
                if "dp" in args:
                    _record_dp(int(args["dp"]), args.get("dp_type", 2), args.get("value"))
                elif isinstance(args, dict) and "data" in args:
                    # Raw Tuya cluster frame
                    dp_data = args["data"]
                    if isinstance(dp_data, dict) and "dp" in dp_data:
                        _record_dp(
                            int(dp_data["dp"]),
                            dp_data.get("datatype", 2),
                            dp_data.get("data"),
                        )

            unsubs.append(self._hass.bus.async_listen("zha_event", _on_zha_event))

            try:
                from homeassistant.components import mqtt

                def _on_mqtt(msg: Any) -> None:
                    try:
                        payload = json.loads(msg.payload)
                    except Exception:
                        return
                    if isinstance(payload, dict):
                        for k, v in payload.items():
                            if k.startswith("dp_") and k[3:].isdigit():
                                _record_dp(int(k[3:]), "value", v)

                unsubs.append(
                    await mqtt.async_subscribe(self._hass, "zigbee2mqtt/#", _on_mqtt)
                )
            except Exception:
                pass

        try:
            await asyncio.sleep(max(1, min(duration_seconds, 300)))
        finally:
            for unsub in unsubs:
                try:
                    unsub()
                except Exception:
                    pass

        return {
            "ieee_address": ieee_norm,
            "duration_seconds": duration_seconds,
            "data_points": [dp.to_dict() for dp in sorted(bucket.values(), key=lambda x: x.dp_id)],
        }

    def get_sniffed_dps(self, ieee_address: str) -> list[dict[str, Any]]:
        """Return currently observed DPs for an IEEE address."""
        ieee_norm = normalize_ieee(ieee_address)
        bucket = self._sniffed_dps.get(ieee_norm, {})
        return [dp.to_dict() for dp in sorted(bucket.values(), key=lambda x: x.dp_id)]
